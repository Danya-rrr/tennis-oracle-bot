"""Команди Core Engine: card, core (відбір по розкладу)."""
import argparse, csv, datetime, os, re, sys, time
from collections import defaultdict
from dataclasses import dataclass, field

from .config import CORE_LINES, CORE_LOG, CORE_MIN_SCORE, CORE_RUNS, FAV_MIN_N, HERE, PRIO_DAYS, STALE_START_S
from .core.match import (
    _conf_txt, _core_ctx_or_exit, _core_index, _db_warn, _is_sel, core_ctx, core_match,
    core_print, core_resolve_any, core_resolve_fs, item_stage, translit_hint,
)
from .core.scoring import _ftxt
from .core.state import NoCore, _dstr, _me
from .integrations.oddspapi import (
    _op_report, _op_usage, _op_watch_item, _op_watch_save, oddspapi_prepare, oddspapi_quotes, _start_ts,
)
from . import matchgate as _gate
from .integrations.telegram import _tg_messages, full_short, tg_send_many
from . import junior as _junior
from . import multis as _multis
from . import name_links as _links
from . import pick as _pick
from .journals.core_log import core_log
from .journals import predictions as _pred
from . import calibration as _cal
from .journals.positions import DAY_CAP_PCT
from .util import _item_when, _name_parts, _surf_norm, _toks, _truthy, load_items, parse_start_ts, redact, same_player
from . import books as _books


def _utc_start(txt: object) -> float | None:
    """Час ISO 8601 зі зміщенням або UTC за замовчуванням. Дата без часу не задає старту."""
    return parse_start_ts(txt)


def _match_info(names, tournament, stage_flag=False, stage_texts=(), match_id=None, ts=None):
    """Опис матчу для строгого зіставлення з OddsPapi (matchgate): імена (повне ім'я з бази першим), турнір, етап, ключ черги ручної перевірки."""
    return {"names": names, "tournament": tournament, "stage_flag": stage_flag, "stage_texts": list(stage_texts), "key": _gate.schedule_key(match_id, names, ts)}


def _parse_kv(txt: str | None) -> list[tuple[str, float]]:
    """'15.5=2.11 14.5=1.90' -> [('15.5', 2.11), ('14.5', 1.9)]; роздільник між парами: пробіл або ';'."""
    out = []
    for tok in re.split(r"[;\s]+", (txt or "").strip()):
        if not tok:
            continue
        sep = "=" if "=" in tok else "@" if "@" in tok else None
        if sep is None:
            sys.exit(f"Не розумію '{tok}'. Формат: 15.5=2.11 14.5=1.90")
        k, v = tok.split(sep, 1)
        try:
            out.append((k.strip().lstrip("uU<-+−"), _books.odds_value(v)))
        except ValueError:
            sys.exit(f"Не розумію кеф у '{tok}'. Формат: 15.5=2.11")
    return out


def _quoted(lines: str | None, hcp: str | None, s1: str | None) -> list[tuple]:
    q = []
    try:
        q += [("U", _books.positive(k), o) for k, o in _parse_kv(lines)]
        q += [("H", _books.positive(k), o) for k, o in _parse_kv(hcp)]
    except ValueError:
        sys.exit("Лінія має бути числом: --lines \"15.5=2.11\", --hcp \"8.5=2.11\"")
    q += [("S", k.replace(":", "-"), o) for k, o in _parse_kv(s1)]
    return q


def quotes_or_exit(texts):
    try:
        return _books.parse_quotes(texts)
    except _books.QuoteError as e:
        sys.exit(f"--quote: {e}")


def card_cmd(a: argparse.Namespace) -> None:
    """Картка одного матчу: профілі, оцінка, тотали з мінімальними кефами; з кефами - вердикт і ставка.
    --quote (кілька контор): та сама оцінка для кефів кожної контори з її податком і порівняння (itfbot/books.py)."""
    quotes = quotes_or_exit(getattr(a, "quote", None))
    ctx = _core_ctx_or_exit()
    C = ctx["C"]
    _core_index(ctx)
    ts_d = _utc_start(a.date)
    if a.date:
        try:
            day = datetime.date(int(a.date[:4]), int(a.date[5:7]), int(a.date[8:10])).toordinal()
        except ValueError:
            sys.exit("Дата у форматі РРРР-ММ-ДД, напр. 2026-11-13")
        if len(a.date) > 10 and ts_d is None:
            sys.exit("Некоректний час старту в --date")
        if ts_d is not None:                           # час у --date — UTC; день матчу — за місцевим часом, як у розкладі (T-008)
            day = datetime.datetime.fromtimestamp(ts_d).date().toordinal()
    else:
        day = datetime.date.today().toordinal()
    if ts_d is None or ts_d <= time.time():
        print("⚠ Час старту невідомий або минув. Перевір, чи матч ще не почався.")
    surf = _surf_norm(a.surface)
    got, manual = [], False
    for q, res in ((a.p1, a.results1), (a.p2, a.results2)):
        nm, st, cands = core_resolve_any(q, ctx)
        if st == "amb":
            sys.exit(f"'{q}': у базі кілька таких гравчинь, уточни ім'я: " + "; ".join(f"{c} (матчів: {ctx['elo'].n.get(c, 0)})" for c in cands))
        if res:
            k = C.pseudo(nm, res, day, surf)
            manual = manual or k > 0
            st = "ok" if k else st
            print(f"Додано вручну для {nm}, матчів: {k}")
        elif st == "none":
            print(f"⚠ '{q}' немає в базі. Модель вважатиме її дебютанткою. Якщо на Flashscore в неї є матчі, додай: --results{len(got) + 1} \"1-6 2-6 / 0-6 3-6\"")
            hint = name_hint(q, ctx)
            if hint:
                print("   " + hint)
        elif st == "heur":
            print(f"⚠ '{q}': узято {nm} як найімовірнішу з кількох тезок. Перевір.")
        got.append((nm, st))
    if got[0][0] == got[1][0]:
        sys.exit(f"Обидва імені дали ту саму гравчиню в базі: {got[0][0]}. Уточни імена.")
    o12, qd = ((a.odds1, a.odds2) if (a.odds1 or a.odds2) else None), _quoted(a.lines, a.hcp, a.s1)
    if getattr(a, "oddspapi", False) and not any(k == "U" for k, _k, _o in qd):
        ts_c = _utc_start(a.date)                      # час старту (UTC) передається в --date: 2026-11-14T09:00:00 (лише дата теж працює, але без OddsPapi)
        op = oddspapi_prepare(day, day, a) if ts_c is not None else None     # без часу матч не зіставити: платний запит марний
        if ts_c is None:
            print("OddsPapi: без часу старту матч не можна однозначно зіставити; кефи не взято. Дай --date 2026-11-14T09:00:00 (UTC) і --tournament.")
        g = (oddspapi_quotes(op, day, ts_c,
                             match=_match_info([(got[0][0], got[1][0]), (a.p1, a.p2)], a.tournament, bool(a.qual), ts=ts_c)) if op and ts_c is not None else None)
        if g and g.get("skip"):
            print(f"OddsPapi: денний бюджет запитів вичерпано ({_op_usage(day=True)} сьогодні). Кефи введи вручну або завтра.")
        elif g and (g["quoted"] or g["odds12"]):
            qd, o12 = qd + g["quoted"], o12 or g["odds12"]
            print(f"Кефи {g['book']} (OddsPapi): " + (", ".join(f"менше {L:g} @{o:.2f}" for _k, L, o in g["quoted"]) or "ліній 13.5–18.5 немає")
                  + (f" | усі лінії тоталу: {', '.join(f'{L:g}' for L in sorted(g['all']))}" if g["all"] else ""))
        elif op:
            print("OddsPapi: " + (op["err"] or ("матчу немає у списку ITF Women на цей день" if g is None else "вибрані контори не дають кефів на цей матч")))
    ev = core_match(ctx, got[0][0], got[1][0], surf, day, a.qual, got[0][1], got[1][1],
                    o12, qd, a.tax, a.bankroll,
                    a.min_share, a.min_score, {"t": a.tournament or ""}, manual)
    _db_warn(ctx, day)
    if day < ctx["day"] - 6:
        print(f"⚠ Дата матчу раніша за кінець бази ({_dstr(ctx['day'])}): у профілях уже є пізніші матчі, можливо й сам цей. "
              "Це не чесна перевірка заднім числом; для неї є backtest-core.")
    core_print(ev, C)
    print("\nПРОГНОЗ З ПОПРАВКОЮ (itfbot/calibration.py):")
    real = [(L, o, q["tax"]) for q in quotes for kind, L, o in q["quoted"] if kind == "U"]   # фактичні кефи --quote
    for ln in _cal.brief(dict(ev, real=real), a.tax):
        print("   " + ln)
    if quotes:
        per = [(q, core_match(ctx, got[0][0], got[1][0], surf, day, a.qual, got[0][1], got[1][1], o12, q["quoted"], q["tax"], a.bankroll,
                              a.min_share, a.min_score, {"t": a.tournament or "", "src": q["book"]}, manual)) for q in quotes]
        print(_books.render(_books.compare(per)))
    if not a.no_log:
        try:
            core_log([ev])
            print(f"\nЗаписано в журнал {os.path.basename(CORE_LOG)}. Після матчів: {_me()} core-review")
        except OSError as e:                              # файл відкритий в Excel: картка вже надрукована
            print(f"\n⚠ {os.path.basename(CORE_LOG)} не записано: {redact(e)}. Закрий файл і повтори card.")
    print("Нагадування: частоти взято з минулих матчів. Травм, погоди й мотивації модель не знає; очікуваний результат є оцінкою моделі, а не доведеною перевагою.")


def _resolve_sched(name: str, ctx: dict, slug: str | None = None) -> tuple[str, str]:
    """Ім'я з розкладу -> (ім'я в базі, статус). Flashscore дає «Прізвище І.»; розклад OddsPapi — повне ім'я («Lisa Zaar»),
    тож коли формат Flashscore нічого не знайшов, а крапки в імені немає, шукаємо як введене руками. slug — з розкладу Apify."""
    nm, st = core_resolve_fs(name, ctx, slug)
    if st == "none" and "." not in name:
        full, st2, _c = core_resolve_any(name, ctx)
        if st2 in ("ok", "heur"):
            return full, st2
    return nm, st


@dataclass
class Pair:
    """Матч із розкладу після зіставлення імен з базою."""
    item: dict
    h: str                                                          # імена, як у розкладі
    w: str
    n1: str                                                         # імена в базі
    n2: str
    s1: str                                                         # статус зіставлення
    s2: str
    qual: bool
    when: str
    day: int
    ts: float | None                                                # час старту (UTC), якщо відомий
    stage_known: bool = True                                        # False: джерело не знає, квала це чи основа


@dataclass
class Prices:
    """Кефи матчу: з файлу або OddsPapi. src: '' | 'budget' | '?' | контора."""
    odds12: tuple | None
    quoted: list
    src: str = ""
    api: dict | None = None                                         # відповідь OddsPapi, якщо запитували


@dataclass
class Scan:
    stats: dict[str, int]
    evs: list[dict]
    watch: list
    unknown: list[str] = field(default_factory=list)                # імена розкладу зі статусом none (оцінені матчі)


def core_scan_cmd(a: argparse.Namespace) -> None:
    """Щоденний відбір: розклад -> усі матчі оцінені за методологією, кандидати з мінімальними кефами, все в журнал."""
    ctx = core_ctx()
    items = _load_schedule(a)
    odds_rows = _load_odds_rows(a)
    _core_index(ctx)
    op = None
    if getattr(a, "oddspapi", False):
        days = [d for d in (_item_when(it)[1] for it in items if not _before_from(it, a)) if d]
        op = oddspapi_prepare(min(days), max(days), a) if days else None
    scan = _scan_items(ctx, items, odds_rows, op, a)
    today = datetime.date.today().toordinal()
    _print_scan_head(scan, op)
    named = name_hints(ctx, scan.unknown)
    _print_name_hints(named)
    if scan.watch:
        _op_watch_save(scan.watch)
    _db_warn(ctx, today, scan=True)
    top, weak, excluded = _split_verdicts(scan.evs)
    waiting = _waiting(scan.evs, time.time(), today)
    _print_waiting(waiting)
    _print_predictions(top, a.tax)
    _print_doubles(top, a.tax)
    _print_day_cap(top, getattr(a, "bankroll", None))
    _print_cards(top, ctx["C"], getattr(a, "cards", 3))
    _print_rejected(weak, excluded, getattr(a, "min_score", CORE_MIN_SCORE), getattr(a, "show_unknown", 10))
    warns = _write_journals(scan) if not getattr(a, "no_log", False) and scan.evs else []
    print("Оцінка 0–100 показує відповідність гіпотезі, а не ймовірність. "
          "Ставка має сенс, лише коли кеф контори після податку вищий за чесний.")
    if getattr(a, "telegram", False):
        selected = []
        msgs = _tg_messages(scan.stats, top, len(weak), len(excluded), ctx, a.tax, today, names=named,
                            selected=selected, waiting=[(e, few_matches(e)) for e in waiting])
        if warns:                                     # в первое сообщение, а не отдельным: чат не засоряется
            msgs[0] += ("\n⚠ Журналы не записаны: " + "; ".join(warns) + ". Закрой файл и повтори запуск до начала матчей, "
                        "чтобы прогноз попал в журнал.")
        def report(i: int, status: str) -> None:
            if i == 0:  # зведення, а не картка
                return
            try:
                if not _pred.log_delivery(selected[i - 1], msgs[i], status):
                    print(f"⚠ Доставку картки {i} не записано: немає відкритого прогнозу")
            except (OSError, ValueError) as exc:
                print(f"⚠ Доставку картки {i} не записано: {redact(exc)}")

        ok, msg = tg_send_many(msgs, None if getattr(a, "no_log", False) else report)
        print(("✔ " if ok else "✘ ") + msg)


def _load_schedule(a: argparse.Namespace) -> list[dict]:
    """Матчі з a.items (auto) або з JSON-файлу розкладу."""
    items = getattr(a, "items", None)
    if items is not None:
        return items
    path = getattr(a, "file", None) or os.path.join(HERE, "schedule.json")
    if not os.path.exists(path):
        sys.exit(f"Немає файлу розкладу {path}. Його створює команда auto; або дай свій JSON: {_me()} core файл.json")
    return load_items(path)


def _load_odds_rows(a: argparse.Namespace) -> list[dict]:
    if not getattr(a, "odds", None):
        return []
    if not os.path.exists(a.odds):
        sys.exit(f"Файлу кефів {a.odds} немає")
    with open(a.odds, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        cols = reader.fieldnames or []
        if not {"p1", "p2"} <= set(cols) or len(cols) != len(set(cols)):
            sys.exit("CSV кефів: потрібні p1, p2 і унікальні назви стовпців")
        rows = list(reader)
    for i, row in enumerate(rows, 2):
        if None in row or not all((row.get(k) or "").strip() for k in ("p1", "p2")):
            sys.exit(f"CSV кефів: помилковий рядок {i}")
        for k in ("odds1", "odds2", *(f"u{line:g}" for line in CORE_LINES)):
            if (row.get(k) or "").strip():
                try:
                    row[k] = _books.odds_value(row[k])
                except ValueError:
                    sys.exit(f"CSV кефів: рядок {i}, {k} — потрібен скінченний кеф понад 1")
    return rows


def _before_from(it: dict, a: argparse.Namespace) -> bool:
    """--from: матч з відомим часом старту раніше межі. Час невідомий — оцінюємо, не ховаємо мовчки."""
    since, ts = getattr(a, "start_from", None), _start_ts(it)
    return since is not None and ts is not None and ts < since


def _skip_reason(it: dict, ts: float | None) -> str | None:
    """Назва лічильника, якщо матч із розкладу не оцінюється; None = оцінювати."""
    status = str(it.get("status", "")).lower()
    if status not in ("scheduled", "live", ""):
        return "не майбутні"
    if status == "live" or (ts is not None and ts < time.time() - STALE_START_S):
        # відбір лише прематч; 12 год запасу, бо час старту на ITF оцінковий
        return "вже стартували або розклад застарів"
    tour = (str(it.get("tour", "")) + " " + str(it.get("tournamentCategory", ""))).lower()
    if not ("women" in tour or re.match(r"^\s*w\d", str(it.get("tournament", "")).lower())):
        return "не жіночі"
    return None


def _pair(ctx: dict, it: dict, ts: float | None) -> Pair | None:
    """Імена з розкладу -> база; None, якщо якогось імені немає."""
    h, w = str(it.get("homePlayer", "")).strip(), str(it.get("awayPlayer", "")).strip()
    if not h or not w:
        return None
    n1, s1 = _resolve_sched(h, ctx, it.get("homePlayerSlug"))
    n2, s2 = _resolve_sched(w, ctx, it.get("awayPlayerSlug"))
    if n1 == n2:                         # два різні імені з розкладу зійшлись на одній гравчині бази: зіставлення хибне
        n1, n2, s1, s2 = h, w, "amb", "amb"
    qual, known = item_stage(it)
    when, day, _wd = _item_when(it)
    return Pair(it, h, w, n1, n2, s1, s2, qual, when, day, ts, known)


def _odds_for(rows: list[dict], t1: set[str], t2: set[str]) -> tuple[dict | None, bool]:
    """Сумісність для пар без ініціалів. Розклад використовує повні імена у _csv_matches."""
    matches = []
    for r in rows:
        a, b = _toks(r.get("p1", "")), _toks(r.get("p2", ""))
        if a[1] or b[1] or not a[0] or not b[0]:
            continue
        if a[0] <= t1 and b[0] <= t2:
            matches.append((r, False))
        if a[0] <= t2 and b[0] <= t1:
            matches.append((r, True))
    return matches[0] if len(matches) == 1 else (None, False)


def _csv_player(name: str, scheduled: str, full: str) -> bool:
    words, initials = _toks(name)
    if not words:
        return False
    if len(words) == 1 and not initials:
        surnames, short = _toks(scheduled)
        if short:
            return surnames == words
        parts = _name_parts(full)
        return bool(parts) and parts[-1] in words
    other = _toks(scheduled)[1]
    if initials and other and initials.isdisjoint(other):
        return False
    if not initials and len(_toks(full)[0]) > 1 and not _toks(full)[1]:
        return _toks(full)[0] == words
    return same_player(name, scheduled) or same_player(name, full)


def _csv_matches(r: dict, p: Pair) -> list[bool]:
    """Допустимі орієнтації. Дату та турнір перевіряємо, якщо їх вказано у файлі."""
    for key in ("date", "match_day"):
        day = (r.get(key) or "").strip()
        if day and day != datetime.date.fromordinal(p.day).isoformat():
            return []
    town = (r.get("tournament") or "").strip()
    if town and town.casefold().split() != str(p.item.get("tournament") or "").casefold().split():
        return []
    return [swap for swap in (False, True)
            if _csv_player(r["p2" if swap else "p1"], p.h, p.n1)
            and _csv_player(r["p1" if swap else "p2"], p.w, p.n2)]


def _csv_prices(pairs: list[Pair], rows: list[dict]) -> dict[int, Prices]:
    """Один рядок на один матч і навпаки. Неоднозначність блокує і платний добір."""
    found: dict[int, list[tuple]] = defaultdict(list)
    for r in rows:
        matches = [(i, s) for i, pair in enumerate(pairs) for s in _csv_matches(r, pair)]
        for i, swap in matches:
            found[i].append((r, swap, len(matches)))
    out = {}
    for i, offers in found.items():
        r, swap, n = offers[0]
        if len(offers) != 1 or n != 1:
            out[i] = Prices(None, [], "amb")
            continue
        a, b = r.get("odds1") or None, r.get("odds2") or None
        quoted = [("U", L, r[f"u{L:g}"]) for L in CORE_LINES if r.get(f"u{L:g}")]
        out[i] = Prices(((b, a) if swap else (a, b)) if a or b else None, quoted)
    return out


def _juniors(ctx: dict) -> dict:
    """Юніорські матчі (junior.load) — один раз на контекст, тобто на запуск (junior.cached)."""
    return _junior.cached(ctx)


def _evaluate(ctx: dict, p: Pair, prices: Prices, a: argparse.Namespace, meta: dict | None = None) -> dict:
    """Оцінка матчу розкладу. Є юніорські матчі гравчинь пари (рішення власника 08.12.2026) — оцінка з ними (вердикт,
    журнали, Telegram), ev["junior"] = {ім'я: скільки матчів}, ev["alt"] = та сама оцінка без них; захисти (виключення,
    «перевір суперницю», половинна стеля, «даних недостатньо») — за дорослими матчами (junior.adult_guards).
    meta["st"] — статуси зіставлення імен (для рейтингу надійності pick.reliability)."""
    surf = _surf_norm(p.item.get("surface"))
    meta = dict(meta or {}, st=(p.s1, p.s2))

    def run(c: dict) -> dict:
        return core_match(c, p.n1, p.n2, surf, p.day, p.qual, p.s1, p.s2, prices.odds12, prices.quoted,
                          a.tax, getattr(a, "bankroll", None), a.min_share, getattr(a, "min_score", CORE_MIN_SCORE),
                          meta, stage_known=p.stage_known)
    return _junior.evaluate(ctx, p.n1, p.n2, p.day, run)


def _api_prices(ctx: dict, p: Pair, prices: Prices, op: dict, a: argparse.Namespace) -> Prices:
    """Кефи з OddsPapi беремо лише для матчів, які вже пройшли відбір без кефів: так ощадимо запити."""
    # рівень турніру той самий, що й у підсумковій оцінці: інакше на межі вердикту матч лишався б без кефів
    meta = {"t": str(p.item.get("tournament", ""))}
    if not _is_sel(_evaluate(ctx, p, Prices(None, []), a, meta)["verdict"]):
        return prices
    it = p.item
    match = _match_info([(p.n1, p.n2), (p.h, p.w)], str(it.get("tournament", "")), _truthy(it.get("isQualification")),
                        (str(it.get("tournamentStage", "")), str(it.get("tournamentCategory", ""))),
                        it.get("matchId"), _start_ts(it))
    g = oddspapi_quotes(op, p.day, _start_ts(it), match=match)
    if g and g.get("skip"):
        return Prices(prices.odds12, prices.quoted, "budget", g)
    if g and (g["quoted"] or g["odds12"]):
        return Prices(prices.odds12 or g["odds12"], g["quoted"], g["book"], g)
    return Prices(prices.odds12, prices.quoted, "?" if g else "", g)


def _scan_items(ctx: dict, items: list[dict], odds_rows: list[dict], op: dict | None, a: argparse.Namespace) -> Scan:
    scan = Scan(defaultdict(int), [], [])
    pairs = []
    for it in items:
        scan.stats["усього"] += 1
        if _truthy(it.get("isDoubles")):
            scan.stats["парні"] += 1
            continue
        ts = _start_ts(it)
        if _before_from(it, a):
            scan.stats["раніше --from"] += 1
            continue
        reason = _skip_reason(it, ts)
        if reason:
            scan.stats[reason] += 1
            continue
        p = _pair(ctx, it, ts)
        if p is None:
            continue
        pairs.append(p)
    offers = _csv_prices(pairs, odds_rows)
    for i, p in enumerate(pairs):
        it, ts = p.item, p.ts
        prices = offers.get(i, Prices(None, []))
        if prices.src == "amb":
            scan.stats["неоднозначні кефи CSV"] += 1
        elif op and not prices.quoted:
            prices = _api_prices(ctx, p, prices, op, a)
        meta = {"when": p.when, "t": str(it.get("tournament", "")), "src": prices.src, "ts": ts}
        meta["model_id"] = ctx.get("model_id")
        ev = _evaluate(ctx, p, prices, a, meta)
        ev["sched"] = {p.n1: p.h, p.n2: p.w}                         # ім'я бази -> як у розкладі (у журнали не йде)
        scan.unknown += [nm for nm, st in ((p.h, p.s1), (p.w, p.s2)) if st == "none"]
        if prices.api and _is_sel(ev["verdict"]):
            scan.watch.append(_op_watch_item(prices.api, it, p.h, p.w, p.n1, p.n2, p.s1, p.s2, p.qual,
                                             p.day, p.when, ev))
        scan.evs.append(ev)
        scan.stats[ev["verdict"]] += 1
    return scan


def name_found(name: str, ctx: dict) -> list[tuple[str, str, int]]:
    """Кандидати в іншій транслітерації для імені без бази: [(ім'я бази, 'A'|'B', матчів)] — core/match.translit_hint
    (рішення власника й індекс кешуються в ctx; битий name_links.csv — попередження й рішень немає, оцінка як була)."""
    return translit_hint(name, ctx)


def name_hint(name: str, ctx: dict) -> str:
    """Рядок для власника з командою name-link або '' (кандидатів немає)."""
    return _links.hint_text(name, name_found(name, ctx))


def name_hints(ctx: dict, names: list[str]) -> dict[str, list[tuple[str, str, int]]]:
    """Імена розкладу без бази, у яких є кандидат в іншій транслітерації: ім'я -> кандидати; кожне раз за запуск."""
    out: dict[str, list[tuple[str, str, int]]] = {}
    for nm in dict.fromkeys(names):
        found = name_found(nm, ctx)
        if found:
            out[nm] = found
    return out


def _print_name_hints(named: dict[str, list[tuple[str, str, int]]]) -> None:
    """Блок «Імена під питанням» до таблиць прогнозів: бот кандидата не підставляє, рішення — за власником."""
    if not named:
        return
    print(f"\n=== ІМЕНА ПІД ПИТАННЯМ: {len(named)} (немає в базі, є схоже написання; модель рахує їх дебютантками) ===")
    for nm, found in named.items():
        print("  " + _links.hint_text(nm, found))
    print(f"  Перевір і запиши рішення ({_me()} name-link …). Прогноз цих матчів нижче — з дебютанткою; "
          "наступного разу вирішуй після auto --prepare, до forecast.")


def few_matches(ev: dict) -> list[tuple[str, int, int]]:
    """Пара підходить, бракує лише матчів: єдина причина виключення — fav_unknown, а частка геймів і оцінка не нижчі за
    пороги (без виключення це був би «КАНДИДАТ», core_match). -> [(гравчиня в базі, дорослих матчів є, потрібно)]: чиї
    матчі треба внести; [] — пара не така. Вердикту не змінює: лише що внести (entry_order, блок прогнозу).
    Зазвичай це сильна. З юніорськими матчами (ev["alt"] — оцінка без них) захист дивиться на дорослі, і без юніорських
    фаворитка може бути іншою: тоді бракувати може її матчів."""
    if [c for c, _a in ev.get("excl") or ()] != ["fav_unknown"]:
        return []
    if ev["share"] < ev["min_share"] or ev["score"] < ev["min_score"]:
        return []
    adult = ev.get("alt") or ev
    have = {adult["fav"]: adult["F"]["n"], adult["dog"]: adult["D"]["n"]}
    return [(nm, have[nm], FAV_MIN_N) for nm in dict.fromkeys((ev["fav"], adult["fav"])) if have[nm] < FAV_MIN_N]


def _waiting(evs: list[dict], now: float, today: int) -> list[dict]:
    """Пари, яким бракує лише матчів (few_matches), ще не розпочаті, за часом початку. Час старту невідомий — пара
    лишається, якщо її день не минув: не ховаємо мовчки (як --from)."""
    def ahead(e: dict) -> bool:
        ts = e["meta"].get("ts")
        return e["day"] >= today if ts is None else ts > now
    return sorted((e for e in evs if few_matches(e) and ahead(e)),
                  key=lambda e: (e["day"], e["meta"].get("ts") or float("inf")))


def _print_waiting(waiting: list[dict]) -> None:
    """Блок до таблиці прогнозів, бо це те, що ще можна зробити до старту. Немає таких пар — нічого."""
    if not waiting:
        return
    print(f"\n=== ПІДХОДЯТЬ, АЛЕ БРАКУЄ МАТЧІВ: {len(waiting)} (виключено лише через це; це не прогноз) ===")
    for e in waiting:
        sched = e.get("sched") or {}
        who = "; ".join(f"{sched.get(nm, nm)}{f' (у базі «{nm}»)' if n and sched.get(nm, nm) != nm else ''} — "
                        f"матчів {n}, потрібно {need}" for nm, n, need in few_matches(e))
        late = "" if e["meta"].get("ts") is not None else " (час невідомий)"
        print(f"  {e['meta']['when']}{late} | {e['fav']} — {e['dog']} | внести: {who}")
    print(f"  Внеси їхні матчі (сторінка ITF: {_me()} research-itf файл.txt) і повтори forecast.")


def _split_verdicts(evs: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """(відібрані: спершу дні пріоритету, далі за оцінкою; не пройшли; виключені)."""
    top = sorted([e for e in evs if _is_sel(e["verdict"])],
                 key=lambda e: (0 if e["wd"] in PRIO_DAYS else 1, -e["score"]))
    weak = sorted([e for e in evs if e["verdict"] in ("СЛАБКИЙ", "НЕ ПРОЙШОВ")], key=lambda e: -e["score"])
    return top, weak, [e for e in evs if e["verdict"] == "ВИКЛЮЧЕНО"]


def _print_scan_head(scan: Scan, op: dict | None) -> None:
    print(f"Core Engine: розклад {dict(scan.stats)}")
    _op_report(op)
    for r in (op or {}).get("review", [])[:10]:
        print("  ⚠ потребує ручної перевірки (кефів не взято, сигналу не буде): " + r)


def _print_predictions(top: list[dict], tax: float) -> None:
    print(f"\n=== ПРОГНОЗИ: {len(top)} матчів «сильна проти слабкої» (★ = день пріоритету Нд–Ср) ===")
    print("    «16.5: меньше 61% от 1.92» — вероятность тотала меньше 16.5 "
          "(с поправкой по результатам 2026) и минимальный кэф конторы")
    print(f"    (налог {tax:.0%} учтён); ★ = кэф 1.43–2.00; «больше» на истории не проверено; "
          "«ЛАЙВ» — «меньше» по счёту 1-го сета")
    for i, e in enumerate(top, 1):
        _print_prediction(i, e, tax)
    if not top:
        print("  (немає: сьогодні пар «сильна проти слабкої» з потрібним розривом база не бачить)")


def _print_prediction(i: int, e: dict, tax: float) -> None:
    m = e["meta"]
    star = "★" if e["wd"] in PRIO_DAYS else " "
    qual = " [КВАЛ]" if e["qual"] else ""
    print(f"{i:>2}. {star} {e['score']:>3.0f} | {m['when']} | {str(m['t'])[:24]}{qual} | {e['fav']} — {e['dog']}")
    if m.get("ts") is None or m["ts"] <= time.time():
        print("        ⚠ Час старту невідомий або минув. Перевір, чи матч ще не почався.")
    note = " | ⚠ суперниці немає в базі, перевір її на Flashscore" if _junior.adult_dog_n(e) == 0 else ""
    print(f"        ≈{e['share']:.0%} геймів у фаворитки, виграє ≈{min(e['mk']['pw'], 0.99):.0%}, "
          f"у середньому {e['mk']['mean']:.1f} геймів"
          f" | {_conf_txt(e['conf'])}{note}")
    for ln in _cal.brief(e, tax) + full_short(e, tax) + _junior_text(e):
        print("        " + ln)
    if m.get("src") == "?":
        print("        кефи: у вибраних контор на цей матч немає ні тоталів геймів, ні кефа на перемогу")
    elif m.get("src") == "budget":
        print("        кефи: зараз не запитано (денний бюджет), recheck перевірить ближче до старту")


def _junior_text(e: dict) -> list[str]:
    """Рядок про юніорські матчі: з ними й без них — «менше 16.5» з поправкою (тотал пари) і частка геймів фаворитки.
    Якщо без юніорських фаворитка інша, це сказано прямо, і частки різних гравчинь не порівнюються."""
    if not e.get("junior"):
        return []
    who = ", ".join(f"{n} ({k})" for n, k in e["junior"].items())
    alt = e.get("alt") or {}

    def u165(x: dict) -> str:
        p = next((p for L, p, _pl, _n in x.get("lines") or () if L == 16.5 and p is not None), None)
        return f"{_cal.under(p):.0%}" if p is not None else "—"
    if not alt:
        tail = ""
    elif alt["fav"] != e["fav"]:
        tail = (f"; без них фаворитка інша — {alt['fav']} (частка її геймів {alt['share']:.0%}), "
                f"менше 16.5 — {u165(alt)} (з ними {u165(e)})")
    else:
        tail = (f"; без них: менше 16.5 — {u165(alt)} (з ними {u165(e)}), частка геймів фаворитки {alt['share']:.0%} "
                f"(з ними {e['share']:.0%})")
    return [f"🎓 з юніорськими матчами: {who}{tail}"]


def _print_doubles(top: list[dict], tax: float) -> None:
    """Експреси лише з ніг 🟢 і 🟡 за надійністю даних (не 🔵 і не 🔴; раніше так само виключалась мітка ⚪)."""
    ds = _multis.doubles(top, tax, ok=lambda e: _pick.reliability(e)[1] in (_pick.GREEN, _pick.YELLOW))
    if ds:
        print(f"\n=== ЕКСПРЕСИ: {len(ds)} (2 матчі; ноги лише з порад вище, рейтинг даних 🟢 або 🟡) ===")
        for ln in _multis.text(ds, tax, lambda e: f"{e['meta']['when']} {e['fav']} — {e['dog']}"):
            print("  " + ln)


def _print_day_cap(top: list[dict], bankroll: float | None) -> None:
    """Попередження, якщо сума порад на день перевищує денну стелю."""
    if not bankroll:
        return
    byday = defaultdict(float)
    for e in top:
        if e["stake"]:
            byday[e["day"]] += e["stake"]
    cap = DAY_CAP_PCT * bankroll
    for day, total in sorted(byday.items()):
        if total > cap:
            print(f"  ⚠ Порад на {_dstr(day)[:5]} набралось на {total:.0f} zł ({total / bankroll:.1%} банку). "
                  f"Денна стеля {DAY_CAP_PCT:.0%} = {cap:.0f} zł: "
                  f"бери найкращі або зменш кожну ставку в {total / cap:.1f} раза.")


def _print_cards(top: list[dict], C: object, count: int) -> None:
    """Повні картки перших count матчів і приклад команди card для перевірки кефа."""
    for e in top[:count]:
        core_print(e, C)
    if not top:
        return
    e = top[0]
    surf = f" --surface {e['surf']}" if e["surf"] else ""
    qual = " --qual" if e["qual"] else ""
    print("\nЯк перевірити кеф: відкрий матч у букмекера і введи те, що бачиш, наприклад:")
    print(f"  {_me()} card \"{e['n1']}\" \"{e['n2']}\"{surf}{qual}"
          " --odds1 1.55 --odds2 2.40 --lines \"15.5=2.11 14.5=1.90\" --bankroll 4500")
    if not e.get("stage_known", True):
        print("  Стадія в розкладі невідома: card без --qual рахує матч як основну сітку (з --qual — як кваліфікацію).")


def _print_rejected(weak: list[dict], excluded: list[dict], min_score: float, limit: int) -> None:
    if weak:
        print(f"\n=== НЕ ПРОЙШЛИ ВІДБІР: {len(weak)} "
              "(усі збережено в журналі, щоб потім перевірити, чи фільтри не відсікають цінне) ===")
        for e in weak[:limit]:
            if e["verdict"] == "СЛАБКИЙ":
                why = f"оцінка {e['score']:.0f} < {min_score:.0f}"
            else:
                why = f"розрив малий: ≈{e['share']:.0%} геймів"
            print(f"  {e['score']:>3.0f} | {e['meta']['when']} | {e['fav']} — {e['dog']} | {why}")
    if excluded:
        print(f"\n=== ВИКЛЮЧЕНІ: {len(excluded)} ===")
        for e in excluded[:limit]:
            print(f"  {e['meta']['when']} | {e['n1']} — {e['n2']} | " + "; ".join(_ftxt(fl) for fl in e["excl"]))


def _write_journals(scan: Scan) -> list[str]:
    """core_log.csv, core_runs.csv і predictions.csv. Збій запису (файл відкритий в Excel — PermissionError, зайняте
    блокування — LockTimeout; обидва OSError) не зупиняє відбір: прогнози все одно мають дійти в Telegram. Журнали пишуться
    незалежно один від одного; core_log дописується щоразу (знімок кожного запуску), predictions оновлюється за ключем
    (день + пара), тож повтор запуску після збою нічого в predictions не дублює. -> попередження (рос.) для Telegram."""
    warns: list[str] = []

    def fail(path: str, e: OSError) -> None:
        print(f"⚠ {os.path.basename(path)} не записано: {redact(e)}")
        warns.append(f"{os.path.basename(path)} не записан ({type(e).__name__}; открыт в Excel?)")
    try:
        core_log(scan.evs)
    except OSError as e:                                  # журнал довго тримає інша команда або він відкритий в Excel
        fail(CORE_LOG, e)
    try:
        _append_run(scan.stats["усього"], scan.evs)
    except OSError as e:
        fail(CORE_RUNS, e)
    try:
        n_new, n_upd = _pred.record(scan.evs)
    except OSError as e:
        n_new = n_upd = 0
        fail(_pred.PRED_LOG, e)
    if warns:                                             # сбой записи уже выведен выше: «записано N» тут было бы неправдой
        print(f"\nЖурнали записані не повністю ({len(warns)}): див. попередження вище. Після матчів: {_me()} pred-review")
        return warns
    print(f"\nУ журнал {os.path.basename(CORE_LOG)} записано {len(scan.evs)} матчів "
          "(відібрані й відхилені); прогнози в "
          f"{os.path.basename(_pred.PRED_LOG)}: нових {n_new}, оновлено {n_upd}. Після матчів: {_me()} pred-review")
    return warns


def _append_run(found: int, evs: list[dict]) -> None:
    """Рядок про запуск у core_runs.csv."""
    new = not os.path.exists(CORE_RUNS)
    with open(CORE_RUNS, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_ts", "found", "analyzed", "selected"])
        selected = sum(1 for e in evs if _is_sel(e["verdict"]))
        w.writerow([datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), found, len(evs), selected])


def core_cmd(a):
    try:
        core_scan_cmd(a)
    except NoCore as e:
        sys.exit(f"{e} Запусти один раз: {_me()} build")
