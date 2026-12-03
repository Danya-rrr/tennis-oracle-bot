"""Команди Core Engine: card, core (відбір по розкладу)."""
import csv, datetime, os, re, sys, time
from collections import defaultdict

from .config import CORE_LINES, CORE_LOG, CORE_MIN_SCORE, CORE_RUNS, HERE, PRIO_DAYS, STALE_START_S
from .core.match import (
    _conf_txt, _core_ctx_or_exit, _core_index, _db_warn, _is_sel, core_ctx, core_match,
    core_print, core_resolve_any, core_resolve_fs,
)
from .core.scoring import _ftxt
from .core.state import NoCore, _dstr, _me
from .integrations.oddspapi import (
    _op_report, _op_usage, _op_watch_item, _op_watch_save, oddspapi_prepare, oddspapi_quotes, _start_ts,
)
from . import matchgate as _gate
from .integrations.telegram import _mark, _tg_messages, full_short, tg_send, tg_send_many
from . import multis as _multis
from .journals.core_log import core_log
from .journals import predictions as _pred
from . import calibration as _cal
from .journals.positions import DAY_CAP_PCT
from .util import LockTimeout, _fnum, _item_when, _surf_norm, _tokset, _truthy, load_items
from . import books as _books


def _utc_start(txt):
    """'2026-11-14T09:00:00' або '2026-11-14T09:00' (UTC) -> секунди; лише дата або сміття -> None."""
    t = str(txt or "").strip()
    for fmt, n in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%dT%H:%M", 16)):
        try:
            return datetime.datetime.strptime(t[:n], fmt).replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def _match_info(names, tournament, stage_flag=False, stage_texts=(), match_id=None, ts=None):
    """Опис матчу для строгого зіставлення з OddsPapi (matchgate): імена (повне ім'я з бази першим), турнір, етап, ключ черги ручної перевірки."""
    return {"names": names, "tournament": tournament, "stage_flag": stage_flag, "stage_texts": list(stage_texts), "key": _gate.schedule_key(match_id, names, ts)}


def _parse_kv(txt):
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
            out.append((k.strip().lstrip("uU<-+−"), float(v.replace(",", "."))))
        except ValueError:
            sys.exit(f"Не розумію кеф у '{tok}'. Формат: 15.5=2.11")
    return out


def _quoted(lines, hcp, s1):
    q = []
    try:
        q += [("U", float(k.replace(",", ".")), o) for k, o in _parse_kv(lines)]
        q += [("H", float(k.replace(",", ".")), o) for k, o in _parse_kv(hcp)]
    except ValueError:
        sys.exit("Лінія має бути числом: --lines \"15.5=2.11\", --hcp \"8.5=2.11\"")
    q += [("S", k.replace(":", "-"), o) for k, o in _parse_kv(s1)]
    return q


def quotes_or_exit(texts):
    try:
        return _books.parse_quotes(texts)
    except _books.QuoteError as e:
        sys.exit(f"--quote: {e}")


def card_cmd(a):
    """Картка одного матчу: профілі, оцінка, тотали з мінімальними кефами; з кефами - вердикт і ставка.
    --quote (кілька контор): та сама оцінка для кефів кожної контори з її податком і порівняння (itfbot/books.py)."""
    quotes = quotes_or_exit(getattr(a, "quote", None))
    ctx = _core_ctx_or_exit()
    C = ctx["C"]
    _core_index(ctx)
    if a.date:
        try:
            day = datetime.date(int(a.date[:4]), int(a.date[5:7]), int(a.date[8:10])).toordinal()
        except ValueError:
            sys.exit("Дата у форматі РРРР-ММ-ДД, напр. 2026-11-13")
        ts_d = _utc_start(a.date)
        if ts_d is not None:                           # час у --date — UTC; день матчу — за місцевим часом, як у розкладі (T-008)
            day = datetime.datetime.fromtimestamp(ts_d).date().toordinal()
    else:
        day = datetime.date.today().toordinal()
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
        g = (oddspapi_quotes(op, _tokset(a.p1) | _tokset(got[0][0]), _tokset(a.p2) | _tokset(got[1][0]), day, ts_c,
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
    for ln in _cal.brief(ev, a.tax):
        print("   " + ln)
    if quotes:
        per = [(q, core_match(ctx, got[0][0], got[1][0], surf, day, a.qual, got[0][1], got[1][1], o12, q["quoted"], q["tax"], a.bankroll,
                              a.min_share, a.min_score, {"t": a.tournament or "", "src": q["book"]}, manual)) for q in quotes]
        print(_books.render(_books.compare(per)))
    if not a.no_log:
        core_log([ev])
        print(f"\nЗаписано в журнал {os.path.basename(CORE_LOG)}. Після матчів: {_me()} core-review")
    print("Нагадування: частоти взято з минулих матчів. Травм, погоди й мотивації модель не знає; очікуваний результат є оцінкою моделі, а не доведеною перевагою.")


def _odds_for(rows, t1, t2):
    """Рядок кефів з файлу для пари (за прізвищами). Повертає (рядок, чи гравчині в зворотному порядку)."""
    for r in rows:
        a_, b_ = _tokset(r.get("p1", "")), _tokset(r.get("p2", ""))
        if not a_ or not b_:
            continue
        if a_ <= t1 and b_ <= t2:
            return r, False
        if a_ <= t2 and b_ <= t1:
            return r, True
    return None, False


def _resolve_sched(name, ctx):
    """Ім'я з розкладу -> (ім'я в базі, статус). Flashscore дає «Прізвище І.»; розклад OddsPapi — повне ім'я («Lisa Zaar»),
    тож коли формат Flashscore нічого не знайшов, а крапки в імені немає, шукаємо як введене руками."""
    nm, st = core_resolve_fs(name, ctx)
    if st == "none" and "." not in name:
        full, st2, _c = core_resolve_any(name, ctx)
        if st2 in ("ok", "heur"):
            return full, st2
    return nm, st


def core_scan_cmd(a):
    """Щоденний відбір: розклад -> усі матчі оцінені за методологією, кандидати з мінімальними кефами, все в журнал."""
    ctx = core_ctx()
    C = ctx["C"]
    items = getattr(a, "items", None)
    if items is None:
        path = getattr(a, "file", None) or os.path.join(HERE, "schedule.json")
        if not os.path.exists(path):
            sys.exit(f"Немає файлу розкладу {path}. Його створює команда auto; або дай свій JSON: {_me()} core файл.json")
        items = load_items(path)
    orows = []
    if getattr(a, "odds", None):
        if not os.path.exists(a.odds):
            sys.exit(f"Файлу кефів {a.odds} немає")
        with open(a.odds, newline="", encoding="utf-8") as f:
            orows = list(csv.DictReader(f))
    _core_index(ctx)
    tax, bankroll = a.tax, getattr(a, "bankroll", None)
    min_share, min_score = a.min_share, getattr(a, "min_score", CORE_MIN_SCORE)
    st, evs = defaultdict(int), []
    op, watch_new = None, []
    if getattr(a, "oddspapi", False):
        days = [d for d in (_item_when(it)[1] for it in items) if d]
        op = oddspapi_prepare(min(days), max(days), a) if days else None
    for it in items:
        st["усього"] += 1
        if _truthy(it.get("isDoubles")):
            st["парні"] += 1
            continue
        if str(it.get("status", "")).lower() not in ("scheduled", "live", ""):
            st["не майбутні"] += 1
            continue
        ts_ = _start_ts(it)
        if str(it.get("status", "")).lower() == "live" or (ts_ is not None and ts_ < time.time() - STALE_START_S):
            st["вже стартували або розклад застарів"] += 1           # відбір лише прематч; 12 год запасу, бо час старту на ITF оцінковий
            continue
        tour_s = (str(it.get("tour", "")) + " " + str(it.get("tournamentCategory", ""))).lower()
        if not ("women" in tour_s or re.match(r"^\s*w\d", str(it.get("tournament", "")).lower())):
            st["не жіночі"] += 1
            continue
        h, w_ = str(it.get("homePlayer", "")).strip(), str(it.get("awayPlayer", "")).strip()
        if not h or not w_:
            continue
        n1, s1 = _resolve_sched(h, ctx)
        n2, s2 = _resolve_sched(w_, ctx)
        if n1 == n2:                         # два різні імені з розкладу зійшлись на одній гравчині бази: зіставлення хибне
            n1, n2, s1, s2 = h, w_, "amb", "amb"
        q = _truthy(it.get("isQualification")) or "qualif" in str(it.get("tournamentStage", "")).lower()
        when, day, _wd = _item_when(it)
        odds12, quoted = None, []
        if orows:
            r, swap = _odds_for(orows, _tokset(h) | _tokset(n1), _tokset(w_) | _tokset(n2))
            if r:
                o1, o2 = _fnum(r.get("odds1")), _fnum(r.get("odds2"))
                odds12 = (o2, o1) if swap else (o1, o2)
                for L in CORE_LINES:
                    o = _fnum(r.get(f"u{L:g}"))
                    if o:
                        quoted.append(("U", L, o))
        src, g = "", None
        if op and not quoted:            # кефи з OddsPapi беремо лише для матчів, які вже пройшли відбір: так ощадимо запити
            ev0 = core_match(ctx, n1, n2, _surf_norm(it.get("surface")), day, q, s1, s2, None, [], tax, bankroll, min_share, min_score)
            if _is_sel(ev0["verdict"]):
                g = oddspapi_quotes(op, _tokset(h) | _tokset(n1), _tokset(w_) | _tokset(n2), day, _start_ts(it),
                                    match=_match_info([(n1, n2), (h, w_)], str(it.get("tournament", "")), _truthy(it.get("isQualification")),
                                                      (str(it.get("tournamentStage", "")), str(it.get("tournamentCategory", ""))), it.get("matchId"), _start_ts(it)))
                if g and g.get("skip"):
                    src = "budget"
                elif g and (g["quoted"] or g["odds12"]):
                    quoted, odds12, src = g["quoted"], odds12 or g["odds12"], g["book"]
                elif g:
                    src = "?"
        ev = core_match(ctx, n1, n2, _surf_norm(it.get("surface")), day, q, s1, s2, odds12, quoted, tax, bankroll,
                        min_share, min_score, {"when": when, "t": str(it.get("tournament", "")), "src": src, "ts": ts_})
        if g and _is_sel(ev["verdict"]):
            watch_new.append(_op_watch_item(g, it, h, w_, n1, n2, s1, s2, q, day, when, ev))
        evs.append(ev)
        st[ev["verdict"]] += 1
    today = datetime.date.today().toordinal()
    print(f"Core Engine: розклад {dict(st)}")
    _op_report(op)
    for r_ in (op or {}).get("review", [])[:10]:
        print("  ⚠ потребує ручної перевірки (кефів не взято, сигналу не буде): " + r_)
    if watch_new:
        _op_watch_save(watch_new)
    _db_warn(ctx, today, scan=True)
    order = lambda e: (0 if e["wd"] in PRIO_DAYS else 1, -e["score"])
    top = sorted([e for e in evs if _is_sel(e["verdict"])], key=order)
    weak = sorted([e for e in evs if e["verdict"] in ("СЛАБКИЙ", "НЕ ПРОЙШОВ")], key=lambda e: -e["score"])
    out = [e for e in evs if e["verdict"] == "ВИКЛЮЧЕНО"]
    print(f"\n=== ПРОГНОЗИ: {len(top)} матчів «сильна проти слабкої» (★ = день пріоритету Нд–Ср) ===")
    print("    «16.5: меньше 61% от 1.92» — вероятность тотала меньше 16.5 (с поправкой по результатам 2026) и минимальный кэф конторы")
    print(f"    (налог {tax:.0%} учтён); ★ = кэф 1.43–2.00; «больше» на истории не проверено; «ЛАЙВ» — «меньше» по счёту 1-го сета")
    for i, e in enumerate(top, 1):
        m = e["meta"]
        star = "★" if e["wd"] in PRIO_DAYS else " "
        print(f"{i:>2}. {star} {e['score']:>3.0f} | {m['when']} | {str(m['t'])[:24]}{' [КВАЛ]' if e['qual'] else ''} | {e['fav']} — {e['dog']}")
        note = " | ⚠ суперниці немає в базі, перевір її на Flashscore" if e["D"]["n"] == 0 else ""
        print(f"        ≈{e['share']:.0%} геймів у фаворитки, виграє ≈{min(e['mk']['pw'], 0.99):.0%}, у середньому {e['mk']['mean']:.1f} геймів"
              f" | {_conf_txt(e['conf'])}{note}")
        for ln in _cal.brief(e, tax) + full_short(e, tax):
            print("        " + ln)
        if m.get("src") == "?":
            print("        кефи: у вибраних контор на цей матч немає ні тоталів геймів, ні кефа на перемогу")
        elif m.get("src") == "budget":
            print("        кефи: зараз не запитано (денний бюджет), recheck перевірить ближче до старту")
    if not top:
        print("  (немає: сьогодні пар «сильна проти слабкої» з потрібним розривом база не бачить)")
    ds = _multis.doubles(top, tax, ok=lambda e: _mark(e, tax) != "⚪")
    if ds:
        print(f"\n=== ЕКСПРЕСИ: {len(ds)} (2 матчі; ноги лише з порад вище, мітка не ⚪) ===")
        for ln in _multis.text(ds, tax, lambda e: f"{e['meta']['when']} {e['fav']} — {e['dog']}"):
            print("  " + ln)
    if bankroll:
        byday = defaultdict(float)
        for e in top:
            if e["stake"]:
                byday[e["day"]] += e["stake"]
        for d_, s_ in sorted(byday.items()):
            if s_ > DAY_CAP_PCT * bankroll:
                print(f"  ⚠ Порад на {_dstr(d_)[:5]} набралось на {s_:.0f} zł ({s_ / bankroll:.1%} банку). Денна стеля {DAY_CAP_PCT:.0%} = {DAY_CAP_PCT * bankroll:.0f} zł: "
                      f"бери найкращі або зменш кожну ставку в {s_ / (DAY_CAP_PCT * bankroll):.1f} раза.")
    k = getattr(a, "cards", 3)
    for e in top[:k]:
        core_print(e, C)
    if top:
        e = top[0]
        print("\nЯк перевірити кеф: відкрий матч у букмекера і введи те, що бачиш, наприклад:")
        print(f"  {_me()} card \"{e['n1']}\" \"{e['n2']}\"" + (f" --surface {e['surf']}" if e["surf"] else "") + (" --qual" if e["qual"] else "") +
              " --odds1 1.55 --odds2 2.40 --lines \"15.5=2.11 14.5=1.90\" --bankroll 4500")
    if weak:
        print(f"\n=== НЕ ПРОЙШЛИ ВІДБІР: {len(weak)} (усі збережено в журналі, щоб потім перевірити, чи фільтри не відсікають цінне) ===")
        for e in weak[:getattr(a, "show_unknown", 10)]:
            why = f"оцінка {e['score']:.0f} < {min_score:.0f}" if e["verdict"] == "СЛАБКИЙ" else f"розрив малий: ≈{e['share']:.0%} геймів"
            print(f"  {e['score']:>3.0f} | {e['meta']['when']} | {e['fav']} — {e['dog']} | {why}")
    if out:
        print(f"\n=== ВИКЛЮЧЕНІ: {len(out)} ===")
        for e in out[:getattr(a, "show_unknown", 10)]:
            print(f"  {e['meta']['when']} | {e['n1']} — {e['n2']} | " + "; ".join(_ftxt(fl) for fl in e["excl"]))
    if not getattr(a, "no_log", False) and evs:
        try:
            core_log(evs)
        except LockTimeout as e:                   # журнал довго тримає інша команда: прогнози все одно мають дійти в Telegram
            print(f"⚠ {os.path.basename(CORE_LOG)} не записано: {e}")
        new = not os.path.exists(CORE_RUNS)
        with open(CORE_RUNS, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["run_ts", "found", "analyzed", "selected"])
            w.writerow([datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), st["усього"], len(evs), sum(1 for e in evs if _is_sel(e["verdict"]))])
        try:
            n_new, n_upd = _pred.record(evs)
        except LockTimeout as e:
            n_new = n_upd = 0
            print(f"⚠ {os.path.basename(_pred.PRED_LOG)} не записано: {e}")
        print(f"\nУ журнал {os.path.basename(CORE_LOG)} записано {len(evs)} матчів (відібрані й відхилені); прогнози в "
              f"{os.path.basename(_pred.PRED_LOG)}: нових {n_new}, оновлено {n_upd}. Після матчів: {_me()} pred-review")
    print("Оцінка 0–100 показує відповідність гіпотезі, а не ймовірність. Ставка має сенс, лише коли кеф контори після податку вищий за чесний.")
    if getattr(a, "telegram", False):
        ok, msg = tg_send_many(_tg_messages(st, top, len(weak), len(out), ctx, tax, today))
        print(("✔ " if ok else "✘ ") + msg)


def core_cmd(a):
    try:
        core_scan_cmd(a)
    except NoCore:
        sys.exit(f"У model.json ще немає Core Engine (модель зібрана старою версією). Запусти один раз: {_me()} build")
