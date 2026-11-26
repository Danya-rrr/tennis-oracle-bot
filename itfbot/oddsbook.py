"""Книга кефів: накопичення реальних спостережень (initial / at prediction / closing), перевірка руху кефів, CLV.

Історичних кефів ITF у відкритому доступі немає, тому правдивий ряд можна лише накопичувати з моменту запуску. Нічого не підставляється й не
синтезується: якщо закриття не спостерігалось, CLV для позиції не рахується (а не береться з відкриття чи моделі).
Файл `odds_book.jsonl` має той самий хеш-ланцюг, що й журнал змагання (прогнози й кефи не можна підправити заднім числом).

Одне спостереження: match_key (імена нормалізовано + день), букмекер, ринок (ML / U / H / S), лінія, сторона, кеф, час спостереження (epoch UTC),
необов'язково час старту матчу, джерело. «Відкриття» = перше спостереження ряду, «закриття» = останнє до старту (без часу старту це лише
наближення, у звіті воно позначається як «закриття-наближення»). «Кеф у момент прогнозу» береться з журналу змагання.
"""
import calendar, csv, datetime, math, os, sys, time
from collections import defaultdict

from . import clv as _clv
from .competition import append_record, build_view, get_rules, make_match_key, read_ledger, verify_ledger
from .config import FAIR_PRICE_BOOK, HERE
from .util import norm_name

ODDS_BOOK = os.path.join(HERE, "odds_book.jsonl")
OP_CSV = os.path.join(HERE, "odds_oddspapi.csv")
POS_CSV = os.path.join(HERE, "positions.csv")
JUMP = 0.35                       # зміна кефа між сусідніми спостереженнями більш ніж на 35 % за <10 хв = підозра на помилку даних
JUMP_WINDOW_S = 600
norm_line = _clv.norm_line


def _key(d):
    """Ключ ряду: матч, КОНТОРА, ринок, лінія (канонічна: «17» = «17.0»), вихід. Для ML вихід = нормалізоване ім'я гравчині, на яку кеф
    (а не «p1/p2» за порядком аргументів: match_key відсортований, і порядок у різних джерелах різний)."""
    sel = d["sel"]
    if d["market"] == "ML" and sel in ("p1", "p2") and d.get("p1") and d.get("p2"):
        sel = norm_name(d["p1"] if sel == "p1" else d["p2"])
    return (d["match_key"], d["book"], d["market"], norm_line(d["line"]), sel)


def read_obs(path=None):
    """Спостереження з книги; rec_ts = час запису в журнал (відрізняється від obs_ts, часу самого кефа)."""
    return [dict(r["data"], seq=r["seq"], rec_ts=r["ts"]) for r in read_ledger(path or ODDS_BOOK) if r["type"] == "odds"]


def add_obs(p1, p2, day, book, market, line, sel, odds, obs_ts=None, start_ts=None, source="manual", path=None, now=None, existing=None, draw=None,
            fixture_id=None, valid_until=None):
    """Додає одне спостереження. Кидає ValueError для неправдоподібних значень. -> запис або None, якщо точно таке вже є
    (однакові ряд, час і кеф: перевіряється завжди, а не лише при масовому імпорті)."""
    path = path or ODDS_BOOK
    now = time.time() if now is None else now
    if not isinstance(odds, (int, float)) or not math.isfinite(odds) or odds <= 1.0 or odds > 1000:
        raise ValueError(f"кеф має бути в (1, 1000]: {odds!r}")
    obs_ts = now if obs_ts is None else obs_ts
    if obs_ts > now + 120:
        raise ValueError("час спостереження з майбутнього")
    if market not in ("ML", "U", "H", "S"):
        raise ValueError("ринок: ML, U, H або S")
    if not day:
        raise ValueError("потрібен день матчу")
    d = {"match_key": make_match_key(p1, p2, day), "p1": p1, "p2": p2, "day": day, "book": book, "market": market, "line": norm_line(line), "sel": sel,
         "odds": float(odds), "obs_ts": float(obs_ts), "start_ts": start_ts, "source": source}
    if draw:
        d["draw"] = draw
    if fixture_id:
        d["fixture_id"] = str(fixture_id)
    if valid_until is not None:
        d["valid_until"] = float(valid_until)
    if existing is None:
        existing = {(_key(o), o["obs_ts"], o["odds"]) for o in read_obs(path)}
    sig = (_key(d), d["obs_ts"], d["odds"])
    if sig in existing:
        return None
    existing.add(sig)
    return append_record("odds", d, path, now)


def _parse_ts(txt):
    """Час спостереження з CSV: ISO UTC '2026-11-14T16:12:03Z' (новий формат) або старий локальний '2026-11-14 16:12' (хвилина, без зони, DST-неоднозначний)."""
    t = (txt or "").strip()
    if "T" in t:
        return float(calendar.timegm(time.strptime(t.replace("Z", "")[:19], "%Y-%m-%dT%H:%M:%S")))
    return time.mktime(time.strptime(t, "%Y-%m-%d %H:%M"))


def _parse_start(txt):
    t = (txt or "").strip()
    if not t:
        return None
    try:
        return float(calendar.timegm(time.strptime(t.replace("Z", "")[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


LAST_IMPORT = {}                  # причини пропуску останнього імпорту: {причина: кількість}


def import_oddspapi(csv_path=None, path=None):
    """Переносить спостереження з odds_oddspapi.csv у книгу. Ідемпотентно.
    -> (додано, пропущено дублів, пропущено інше). «Інше» = рядок без дня + рядок з нерозбірливим часом + кеф, відхилений перевіркою;
    розбивка за причинами лишається в LAST_IMPORT і друкується командою odds-import. Жоден рядок не зникає без лічильника."""
    csv_path = csv_path or OP_CSV
    path = path or ODDS_BOOK
    LAST_IMPORT.clear()
    if not os.path.exists(csv_path):
        return 0, 0, 0
    have = {(_key(o), o["obs_ts"], o["odds"]) for o in read_obs(path)}
    added = dup = skipped = 0

    def skip(why):
        nonlocal skipped
        skipped += 1
        LAST_IMPORT[why] = LAST_IMPORT.get(why, 0) + 1

    with open(csv_path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r.get("day"):
                skip("рядок без дня")
                continue
            try:
                ts = _parse_ts(r["ts"])
            except (ValueError, KeyError, TypeError):
                skip("нерозбірливий час")
                continue
            start = _parse_start(r.get("start_utc"))
            draw = (r.get("draw") or "").strip() or None
            fid = (r.get("fixture") or "").strip() or None
            items = []
            for sel, k in (("p1", "odds1"), ("p2", "odds2")):
                if r.get(k):
                    items.append(("ML", "", sel, r[k]))
            for col, sel in (("under_lines", "under"), ("over_lines", "over")):
                for tok in (r.get(col) or "").split():
                    try:
                        L, o = tok.split("@")
                        items.append(("U", L, sel, o))
                    except ValueError:
                        skip("нерозбірливий токен лінії")
            for market, line, sel, o in items:
                try:
                    rec = add_obs(r["p1"], r["p2"], r["day"], r["book"], market, line, sel, float(o), ts, start, "oddspapi", path, existing=have, draw=draw, fixture_id=fid)
                except ValueError as e:
                    skip("відхилено перевіркою: " + str(e)[:40])
                    continue
                if rec is None:
                    dup += 1
                else:
                    added += 1
    return added, dup, skipped


# ---------- ряди, перевірки, CLV ----------
def series(obs):
    g = defaultdict(list)
    for o in obs:
        g[_key(o)].append(o)
    return {k: sorted(v, key=lambda x: (x["obs_ts"], x["seq"])) for k, v in g.items()}


def check_series(ser):
    """-> словник лічильників проблем + приклади."""
    c = defaultdict(int)
    ex = defaultdict(list)
    for k, v in ser.items():
        if len(v) < 2:
            c["ряд з одним спостереженням (немає руху й закриття)"] += 1
        for a, b in zip(v, v[1:]):
            if b["obs_ts"] - a["obs_ts"] < 0:
                c["час не зростає"] += 1
            ch = b["odds"] / a["odds"] - 1
            if abs(ch) > JUMP and b["obs_ts"] - a["obs_ts"] < JUMP_WINDOW_S:
                c["стрибок кефа >35 % за <10 хв"] += 1
                if len(ex["jump"]) < 5:
                    ex["jump"].append(f"{k[0]} {k[1]} {k[2]}{k[3]}: {a['odds']}→{b['odds']}")
            if b["obs_ts"] == a["obs_ts"] and b["odds"] != a["odds"]:
                c["різні кефи в той самий момент"] += 1
        for o in v:
            st = o.get("start_ts")
            if st and o["obs_ts"] > st:
                c["спостереження після старту матчу"] += 1
    return dict(c), dict(ex)


def open_close(v):
    """-> (відкриття, закриття, чи закриття достовірне: є час старту і спостереження до нього)."""
    st = v[0].get("start_ts")
    before = [o for o in v if not st or o["obs_ts"] <= st]
    if not before:
        return None
    return before[0], before[-1], bool(st)


def pin_close(ser, p, ln, max_gap_s=None):
    """CLV за справедливою ціною Pinnacle (B1): кеф, узятий у книзі рішення, проти безмаржевої ймовірності «менше» Pinnacle на закритті тієї самої лінії.
    clv_pin = кеф_узятий · p_чесна_закриття − 1 (clv.clv, степеневий де-віг). Потрібні закриття ОБОХ боків Pinnacle зі статусом CONFIRMED за тими самими правилами
    (передматчеве, записане до старту, не далі за поріг). Це не заміна сирому CLV за книгою рішення, а окрема метрика. -> (статус, p_закриття, clv_pin)."""
    try:
        if float(ln) == int(float(ln)):
            return "PUSH_LINE", None, None
    except ValueError:
        return "NO_PIN", None, None
    sides, taken = {}, p.get("odds_ts") or p["rec_ts"]
    for sel in ("under", "over"):
        v = list(ser.get((p["match_key"], FAIR_PRICE_BOOK, "U", ln, sel), []))
        if not v:
            return "NO_PIN", None, None
        d = _clv.closing_detail(v, p["start_ts"], taken, max_gap_s)
        if d["status"] != _clv.CONFIRMED:
            return d["status"], None, None
        sides[sel] = d["obs"]["odds"]
    c = _clv.clv(p["odds"], (sides["under"], sides["over"]), 0, "power")
    return _clv.CONFIRMED, c["p_close_fair"], c["fair"]


AMBIGUOUS_FIXTURE = "AMBIGUOUS_FIXTURE"        # одна пара імен і доба збігається з кількома матчами джерела (тезки): закриття однозначно не належить прогнозу


def clv_detail(preds, obs, max_gap_s=None):
    """По кожному прогнозу «менше» з ненульовою ставкою: статус закриття й відстань до планового старту. -> [dict] (аудиторська історія: рядки
    з виключеними статусами НЕ зникають, лише не дають CLV).
    Статуси: CONFIRMED | LAST_PREMATCH_UNCONFIRMED | NO_OBS | NO_BOOK | BOOK_EXCLUDED | LATE_RECORDED | VOID (матч скасовано) |
    RESCHEDULED (джерело змістило старт більш ніж на годину) | AMBIGUOUS_FIXTURE. Лише CONFIRMED дає CLV.
    Матч, перенесений на іншу добу, впізнається за fixture_id джерела, а не за парою імен і добою."""
    ser = series(obs)
    books, fids, fstart = defaultdict(set), defaultdict(set), {}
    for o in obs:
        books[o["match_key"]].add(o["book"])
        f = o.get("fixture_id")
        if f:
            fids[o["match_key"]].add(f)
            if o.get("start_ts") and (f not in fstart or o["obs_ts"] >= fstart[f][0]):
                fstart[f] = (o["obs_ts"], o["start_ts"])
    by_tail = defaultdict(list)
    for k in ser:
        by_tail[k[1:]].append(k)
    out = []
    for p in preds:
        if p["stake"] <= 0 or p["kind"] != "U":
            continue
        row = {"seq": p.get("seq"), "match": f"{p['p1']} — {p['p2']} U{p['key']}", "book": p["book"], "odds": p["odds"], "close": None, "clv": None,
               "gap_s": None, "last_prematch_ts": None, "start_ts": p["start_ts"], "n_after_start": 0, "fixture_id": None, "new_start_ts": None,
               "pin_status": None, "pin_p_close": None, "clv_pin": None}
        out.append(row)
        if p.get("outcome") == "V":
            row["status"] = _clv.VOID
            continue
        if _clv.book_role(p["book"]) == "excluded":
            row["status"] = _clv.BOOK_EXCLUDED
            continue
        tail = (p["book"], "U", norm_line(p["key"]), "under")
        pf = set(fids.get(p["match_key"], ())) | ({str(p["fixture_id"])} if p.get("fixture_id") else set())
        if len(pf) > 1:
            row["status"] = AMBIGUOUS_FIXTURE
            continue
        v = list(ser.get((p["match_key"],) + tail, []))
        if pf:
            row["fixture_id"] = next(iter(pf))
            for k in by_tail.get(tail, []):                                  # той самий матч під іншою добою (перенесений)
                if k[0] != p["match_key"] and fids.get(k[0]) and (fids[k[0]] & pf):
                    v += ser[k]
            v.sort(key=lambda o: (o["obs_ts"], o["seq"]))
            st = fstart.get(row["fixture_id"])
            if st and abs(st[1] - p["start_ts"]) > _clv.RESCHEDULE_TOL_S:
                row.update(status=_clv.RESCHEDULED, new_start_ts=st[1])
                continue
        if not v:
            row["status"] = _clv.NO_BOOK if books.get(p["match_key"]) else _clv.NO_OBS
            continue
        d = _clv.closing_detail(v, p["start_ts"], p.get("odds_ts") or p["rec_ts"], max_gap_s)
        row.update(status=d["status"], gap_s=d["gap_s"], last_prematch_ts=d["last_prematch_ts"], n_after_start=d["n_after_start"])
        if d["status"] == _clv.CONFIRMED:
            row["close"] = d["obs"]["odds"]
            row["clv"] = p["odds"] / row["close"] - 1
        row["pin_status"], row["pin_p_close"], row["clv_pin"] = pin_close(ser, p, norm_line(p["key"]), max_gap_s)
    return out


def decision_odds(obs, match_key, book, line, now, start_ts=None, max_age_s=None):
    """Кеф рішення з книги кефів. Береться ЛИШЕ при однозначному збігу матчу, контори, ринку (тотал «менше»), лінії й часу; інакше (None, код),
    і сумнівне значення не підставляється. Коди: OK | NO_OBS | NOT_MACHINE_SOURCE (є лише ручні записи) | AMBIGUOUS_FIXTURE | AMBIGUOUS_ODDS |
    STALE (старше за ліміт ризик-контролю) | START_MISMATCH (час старту джерела не збігається зі вказаним).
    Спостереження мають бути зроблені й ЗАПИСАНІ в журнал не пізніше моменту рішення; записи з історії провайдера (постфактум) не годяться."""
    from . import risk
    max_age_s = risk.MAX_ODDS_AGE_S if max_age_s is None else max_age_s
    ln = norm_line(line)
    cand = [o for o in obs if o["match_key"] == match_key and o["book"] == book and o["market"] == "U" and norm_line(o["line"]) == ln and o["sel"] == "under"
            and o["obs_ts"] <= now and o.get("rec_ts") is not None and o["rec_ts"] <= now]
    if not cand:
        return None, "NO_OBS"
    machine = [o for o in cand if str(o.get("source") or "").startswith("oddspapi") and not str(o.get("source")).startswith(_clv.PROVIDER_HISTORY)]
    if not machine:
        return None, "NOT_MACHINE_SOURCE"
    if len({o["fixture_id"] for o in obs if o["match_key"] == match_key and o.get("fixture_id")}) > 1:
        return None, AMBIGUOUS_FIXTURE
    t = max(o["obs_ts"] for o in machine)
    top = [o for o in machine if o["obs_ts"] == t]
    if len({o["odds"] for o in top}) > 1:
        return None, "AMBIGUOUS_ODDS"
    last = max(top, key=lambda o: o["seq"])
    if now - last["obs_ts"] > max_age_s:
        return None, "STALE"
    if start_ts and last.get("start_ts") and abs(last["start_ts"] - start_ts) > _clv.RESCHEDULE_TOL_S:
        return None, "START_MISMATCH"
    return last, "OK"


def link_diagnostics(preds, obs, max_gap_s=None):
    """Для кожного прогнозу «менше» з ненульовою ставкою: чому закриття підтверджено чи ні. -> {статус: кількість}.
    NO_BOOK: спостереження цього матчу є, але не тієї контори, що в змаганні (напр. PZBuk проти superbet.pl). BOOK_EXCLUDED: контора виключена з CLV."""
    out = {}
    for r in clv_detail(preds, obs, max_gap_s):
        out[r["status"]] = out.get(r["status"], 0) + 1
    return out


def clv_pairs(preds, obs, positions=(), max_gap_s=None):
    """Сирий CLV = кеф_прогнозу / кеф_закриття − 1 (без де-віга: див. clv.py) ТІЛЬКИ за підтвердженим закриттям
    (останнє передматчеве спостереження тієї ж контори, записане до старту й не далі від нього за порогом clv.close_max_gap_s).
    Позиції з positions.csv: close_odds, введений вручну. -> [(джерело, опис, odds, close, clv)]"""
    out = [("змагання", r["match"], r["odds"], r["close"], r["clv"]) for r in clv_detail(preds, obs, max_gap_s) if r["status"] == _clv.CONFIRMED]
    for r in positions:
        try:
            o, c = float(r["odds"]), float(r.get("close_odds") or 0)
        except (ValueError, KeyError):
            continue
        if c > 1 and r.get("outcome") in ("W", "L", ""):          # скасовані (V) з CLV виключено, у positions.csv лишаються
            out.append(("позиції", f"{r.get('p1')} — {r.get('p2')} {r.get('kind')}{r.get('key')}", o, c, o / c - 1))
    return out


def clv_stats(pairs):
    n = len(pairs)
    if n == 0:
        return None
    v = [p[4] for p in pairs]
    m = sum(v) / n
    se = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1) / n) if n > 1 else None
    return {"n": n, "mean": m, "se": se, "ci": (m - 1.96 * se, m + 1.96 * se) if se is not None else None, "share_positive": sum(1 for x in v if x > 0) / n}


def render_odds_report(obs, preds=(), positions=(), ledger_ok=True, ledger_msg=""):
    ser = series(obs)
    L = [f"КНИГА КЕФІВ: спостережень {len(obs)}, рядів {len(ser)}, матчів {len({o['match_key'] for o in obs})}, контор {len({o['book'] for o in obs})}; журнал: "
         f"{'цілий' if ledger_ok else 'ПОРУШЕНО'} ({ledger_msg})"]
    if not obs:
        L.append("Спостережень немає. Накопичення: `odds-import` після кожного `auto --oddspapi` / `recheck` (cron), або `odds-log` вручну. Синтетичні кефи не підставляються.")
    else:
        multi = [v for v in ser.values() if len(v) >= 2]
        L.append(f"Ряди з ≥2 спостереженнями (є рух): {len(multi)} з {len(ser)}")
        mv = []
        for v in multi:
            oc = open_close(v)
            if oc:
                mv.append(oc[1]["odds"] / oc[0]["odds"] - 1)
        if mv:
            mv.sort()
            L.append(f"Рух відкриття→закриття(-наближення): середній {sum(mv) / len(mv):+.1%}, медіана {mv[len(mv) // 2]:+.1%}, мін {mv[0]:+.1%}, макс {mv[-1]:+.1%}")
        with_start = sum(1 for v in ser.values() if v[0].get("start_ts"))
        L.append(f"Рядів із відомим часом старту (достовірне закриття): {with_start}; без нього закриття лише наближення (останнє спостереження)")
        probs, ex = check_series(ser)
        L.append("Перевірка коректності: " + ("; ".join(f"{k}: {v}" for k, v in probs.items()) if probs else "порушень не знайдено"))
        for k, v in ex.items():
            L.append("   приклади: " + " | ".join(v))
    det = clv_detail(preds, obs)
    if det:
        cnt = defaultdict(int)
        for r in det:
            cnt[r["status"]] += 1
        L.append("Зв'язок ставок із закриттям (поріг підтвердження " + f"{_clv.close_max_gap_s() / 60:.0f} хв, ПРОВІЗОРНИЙ, змінюється ITF_CLOSE_GAP_S): "
                 + ", ".join(f"{k}: {v}" for k, v in sorted(cnt.items())))
        for st_, why in ((_clv.VOID, "матч скасовано"), (_clv.RESCHEDULED, "джерело перенесло матч"), (AMBIGUOUS_FIXTURE, "тезки, матч неоднозначний"),
                         (_clv.BOOK_EXCLUDED, "контора виключена")):
            rows = [r for r in det if r["status"] == st_]
            if rows:
                L.append(f"   {st_} ({why}): виключено з CLV, лишається в аудиті: " + "; ".join(f"#{r['seq']} {r['match']}" for r in rows[:5]) + (" …" if len(rows) > 5 else ""))
        if cnt.get(_clv.NO_BOOK):
            L.append("   NO_BOOK = кефи цього матчу є, але в іншої контори, ніж у змаганні: звір comp-start --book зі слагом джерела (основна: " + _clv.MAIN_BOOK + ")")
        gaps = sorted(r["gap_s"] / 60 for r in det if r["gap_s"] is not None)
        if gaps:
            L.append(f"   відстань останнього передматчевого спостереження до планового старту, хв: мін {gaps[0]:.0f}, медіана {gaps[len(gaps) // 2]:.0f}, макс {gaps[-1]:.0f} (n={len(gaps)}; за цим розподілом поріг можна переглянути)")
    if det:
        pin = [r["clv_pin"] for r in det if r.get("clv_pin") is not None]
        pc = defaultdict(int)
        for r in det:
            pc[r.get("pin_status") or "—"] += 1
        L.append(f"CLV за справедливою ціною {FAIR_PRICE_BOOK} (кеф книги рішення · p_чесна_закриття − 1): " + (f"n={len(pin)}, середній {sum(pin) / len(pin):+.2%}; " if pin else "жодного підтвердженого закриття; ")
                 + "статуси закриття Pinnacle: " + ", ".join(f"{k}: {v}" for k, v in sorted(pc.items())))
    roles = defaultdict(int)
    for o in obs:
        roles[_clv.book_role(o["book"])] += 1
    if obs:
        L.append("Спостережень за роллю контори: " + ", ".join(f"{k}: {v}" for k, v in sorted(roles.items())) + " (excluded не використовується для CLV; reference = Pinnacle окремо)")
    pairs = clv_pairs(preds, obs, positions)
    st = clv_stats(pairs)
    if st:
        ci = f", 95 % CI [{st['ci'][0]:+.1%}, {st['ci'][1]:+.1%}]" if st["ci"] else ""
        L.append(f"CLV: n={st['n']}, середній {st['mean']:+.2%}{ci}, частка додатних {st['share_positive']:.0%}. "
                 + ("Висновок про перевагу над ринком потрібен від ~200 незалежних позицій." if st["n"] < 200 else ""))
    else:
        L.append("CLV: немає жодної позиції з реальним кефом закриття (потрібні: ставка/прогноз + пізніше спостереження до старту). Не оцінюється й не замінюється.")
    return "\n".join(L)


# ---------- команди ----------
def _parse_start_arg(txt):
    if not txt:
        return None
    try:
        return datetime.datetime.strptime(txt[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        sys.exit("--start у форматі 2026-11-14T09:00:00 (UTC)")


def odds_log_cmd(a):
    """Ручне спостереження кефа: --market ML (--sel p1|p2), u16.5 (під), h8.5, s6-0."""
    from .journals.positions import _parse_market
    start = _parse_start_arg(a.start)
    day = a.day or (datetime.datetime.fromtimestamp(start, datetime.timezone.utc).strftime("%Y-%m-%d") if start else "")
    if a.market.upper() == "ML":
        market, line, sel = "ML", "", a.sel
        if sel not in ("p1", "p2"):
            sys.exit("Для ML потрібна --sel p1 або p2")
    else:
        market, line = _parse_market(a.market)
        sel = "under" if market == "U" else "fav"
    try:
        r = add_obs(a.p1, a.p2, day, a.book, market, line, sel, a.odds, None if not a.age_min else time.time() - 60 * a.age_min, start, "manual")
    except ValueError as e:
        sys.exit(str(e))
    print(f"Записано #{r['seq']}: {a.p1} — {a.p2} | {a.book} | {a.market} {sel} @{a.odds:g}")


def odds_import_cmd(a):
    added, dup, skipped = import_oddspapi(a.file or None)
    print(f"Імпорт з {a.file or OP_CSV}: додано {added}, вже були {dup}, пропущено {skipped}")
    for why, n in sorted(LAST_IMPORT.items()):
        print(f"   пропущено: {why}: {n}")


def odds_report_cmd(a):
    recs = read_ledger(ODDS_BOOK)
    ok, msg = verify_ledger(recs)
    obs = [dict(r["data"], seq=r["seq"]) for r in recs if r["type"] == "odds"]
    preds = []
    comp = read_ledger()
    if get_rules(comp):
        preds = build_view(comp)[1]
    pos = []
    if os.path.exists(POS_CSV):
        with open(POS_CSV, newline="", encoding="utf-8-sig") as f:
            pos = list(csv.DictReader(f))
    print(render_odds_report(obs, preds, pos, ok, msg))
