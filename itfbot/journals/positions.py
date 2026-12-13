"""Журнал реальних позицій (positions.csv): pos, pos-result, pos-review."""
import csv, datetime, math, os, re, sys
from collections import defaultdict

from ..betting import eff_odds
from ..config import DAY_CAP_PCT, DEFAULT_TAX, HERE, MAX_STAKE_PCT, WIN_TAX_FROM
from ..core.distributions import _mkt_name
from ..core.match import _conf_txt, _core_ctx_or_exit, _core_index, _is_sel, core_match, core_resolve_any
from ..core.scoring import _ftxt
from ..core.state import _date_shift, _me
from ..data import load_matches, result_index
from ..model import merged_names
from . import resmatch as _resmatch
from ..util import _ll, _surf_norm, atomic_write, journal_locked


# =====================================================================================
# ЖУРНАЛ ПОЗИЦІЙ (v0.6): реальні ставки на будь-який ринок Core Engine (тотал, фора, 1-й сет).
# Один матч і кілька позицій на нього рахуються окремо: позиції одного матчу залежні, це один ризик.
# Прогноз моделі фіксується в момент запису і більше не змінюється; факт дописується окремо.
# Бот ставок не робить: це лише облік того, що ти поставив сам.
# =====================================================================================
POS_FILE = os.path.join(HERE, "positions.csv")
# З цього дня (рішення власника 09.12.2026) СТАВКА, edge і поріг «від» на «менше» .5 рахуються за P з поправкою
# calibration, до того — за сирою P. Формат журналів той самий, тож підсумки до й після рахуються окремо.
CAL_BET_FROM = "2026-12-09"
POS_COLS = ["id", "ts", "match_day", "tournament", "qual", "surface", "p1", "p2", "fav", "dog", "kind", "key", "odds", "stake", "tax", "book",
            "status", "verdict", "score", "conf", "share", "model_p", "model_pl", "need_odds", "edge", "close_odds",
            "outcome", "payout", "profit", "total_games", "fav_margin", "set1", "note", "result_id"]


def _read_pos():
    if not os.path.exists(POS_FILE):
        return []
    with open(POS_FILE, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _with_extra_cols(base: list[str], rows: list[dict]) -> list[str]:
    """base плюс колонки, яких у base немає, але вони є в рядках (журнал іншої версії бота, колонка, додана руками):
    у кінці, в порядку появи. Інакше перезапис мовчки стер би їх. Спільне для positions.csv і core_log.csv."""
    known, extra = set(base), {}
    for r in rows:
        for k in r:
            if k is not None and k not in known:
                extra.setdefault(k, None)
    return base + list(extra)


def _write_pos(rows: list[dict]) -> None:
    with atomic_write(POS_FILE, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=_with_extra_cols(POS_COLS, rows), extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _parse_market(txt):
    """'u15.5' / '<15.5' -> ('U', 15.5); 'h8.5' / '-8.5' -> ('H', 8.5); 's6-0' / '6:0' -> ('S', '6-0')."""
    t = (txt or "").strip().lower().replace(",", ".").replace("−", "-")
    m = re.match(r"^(?:u|<|under|менше)\s*(\d+(?:\.\d+)?)$", t)
    if m:
        return "U", float(m.group(1))
    m = re.match(r"^(?:h|-|фора)\s*-?(\d+(?:\.\d+)?)$", t)
    if m:
        return "H", float(m.group(1))
    m = re.match(r"^s?\s*(\d)\s*[-:]\s*(\d)$", t)
    if m:
        return "S", f"{m.group(1)}-{m.group(2)}"
    sys.exit(f"Не розумію ринок '{txt}'. Приклади: u15.5 (тотал менше 15.5), h8.5 (фора фаворитки −8.5), s6-0 (1-й сет 6:0)")


def _pos_day(txt):
    """'' -> сьогодні; '?' -> дата невідома (None); 'РРРР-ММ-ДД' -> день."""
    t = (txt or "").strip()
    if t in ("?", "unknown", "невідомо"):
        return None
    if not t:
        return datetime.date.today().toordinal()
    try:
        return datetime.date(int(t[:4]), int(t[5:7]), int(t[8:10])).toordinal()
    except ValueError:
        sys.exit("Дата у форматі РРРР-ММ-ДД, напр. 2026-11-13 (або ? якщо дата невідома)")


def _pos_won(kind, key, total=None, margin=None, set1=None):
    """Чи зайшла позиція за фактом матчу: True / False / "push" (ціла лінія, результат рівно на ній: повернення ставки) /
    None (бракує даних)."""
    try:
        if kind == "U":
            if total is None:
                return None
            return "push" if float(total) == float(key) else float(total) < float(key)
        if kind == "H":
            if margin is None:
                return None
            return "push" if float(margin) == float(key) else float(margin) > float(key)
        if kind == "S":
            return None if not set1 else str(set1).replace(":", "-") == str(key)
    except (TypeError, ValueError):
        pass
    return None


def _pos_settle(r, won, payout=None):
    stake, odds, tax = float(r["stake"]), float(r["odds"]), float(r["tax"] or DEFAULT_TAX)
    if won == "push":
        r["outcome"], r["payout"], r["profit"] = "V", r["stake"], "0"
    elif won:
        pay = payout if payout is not None else stake * eff_odds(odds, tax, stake)
        r["outcome"], r["payout"], r["profit"] = "W", f"{pay:.2f}", f"{pay - stake:.2f}"
    else:
        r["outcome"], r["payout"], r["profit"] = "L", "0", f"{-stake:.2f}"


def _pos_name(r):
    k = r["kind"]
    return _mkt_name(k, r["key"] if k == "S" else float(r["key"]))


def _print_model_line(b: dict) -> None:
    """Рядок «Модель» у pos-add: P поруч з e на тій самій основі. З 09.12.2026 (рішення власника) e й поріг «від» на
    «менше» .5 з поправкою рахуються за P з поправкою calibration (сира — у дужках); на інших ринках — за сирою P."""
    gap = f"; мінімально прийнятний кеф {b['need']:.2f}" if b["need"] and b["need"] < 15 else ""
    if b.get("cal") and b.get("pc") is not None:
        prob = f"{b['pc']:.0%} з поправкою (песимістично {b['plc']:.0%}; сира модель {b['p']:.0%})"
    else:
        prob = f"{b['p']:.0%} (песимістично {b['pl']:.0%})"
    print(f"   Модель: {prob}, треба {b['be']:.0%} → очікуваний результат {100 * b['e']:+.0f}% на ставку{gap}")


def _no_bet_why(b: dict) -> str:
    """Чому за цим кефом бот не радив би ставку: ринок без поправки calibration (cal_why) або правило не проходить."""
    if b.get("cal") is False:
        return f"ставкою бота не стає: {b.get('cal_why') or 'поправки calibration немає'}"
    return "за цим кефом правило бота НЕ проходить"


@journal_locked("POS_FILE")
def pos_cmd(a):
    """Записати реальну позицію: прогноз моделі фіксується зараз, результат дописується потім."""
    ctx = _core_ctx_or_exit()
    C = ctx["C"]
    _core_index(ctx)
    day0 = _pos_day(a.date)
    day = day0 if day0 is not None else datetime.date.today().toordinal()
    surf = _surf_norm(a.surface)
    kind, key = _parse_market(a.market)
    if a.odds <= 1.0 or a.stake <= 0:
        sys.exit("Кеф має бути більший за 1, ставка більша за 0")
    got, manual = [], False
    for q, res in ((a.p1, a.results1), (a.p2, a.results2)):
        nm, st, cands = core_resolve_any(q, ctx)
        if st == "amb":
            sys.exit(f"'{q}': у базі кілька таких гравчинь, уточни ім'я: " + "; ".join(f"{c} (матчів: {ctx['elo'].n.get(c, 0)})" for c in cands))
        if res:
            k = C.pseudo(nm, res, day, surf)
            manual = manual or k > 0
            st = "ok" if k else st
        got.append((nm, st))
    if got[0][0] == got[1][0]:
        sys.exit(f"Обидва імені дали ту саму гравчиню в базі: {got[0][0]}. Уточни імена.")
    ev = core_match(ctx, got[0][0], got[1][0], surf, day, a.qual, got[0][1], got[1][1], None, [(kind, key, a.odds)], a.tax, a.bankroll,
                    meta={"t": a.tournament or ""}, manual=manual)
    b = ev["bets"][0]
    rated = not (ev["conf"] == "даних недостатньо" or ev["excl"])
    rows = _read_pos()
    nid = max([int(r["id"]) for r in rows] + [0]) + 1
    md = datetime.date.fromordinal(day0).isoformat() if day0 is not None else ""
    pkey = _resmatch.pair_key(_resmatch.base_namer())              # позиція до рішення name-link — той самий матч
    pair = pkey({"p1": ev["n1"], "p2": ev["n2"]})
    live = [r for r in rows if r.get("outcome") != "V"]
    same_m = [r for r in live if md and r["match_day"] == md and pkey(r) == pair]
    same_d = [r for r in live if md and r["match_day"] == md]
    m_sum = sum(float(r["stake"]) for r in same_m) + a.stake
    d_sum = sum(float(r["stake"]) for r in same_d) + a.stake
    r = {"id": nid, "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "match_day": md, "tournament": a.tournament or "",
         "qual": int(bool(a.qual)), "surface": surf, "p1": ev["n1"], "p2": ev["n2"], "fav": ev["fav"], "dog": ev["dog"],
         "kind": kind, "key": f"{key:g}" if kind != "S" else key, "odds": f"{a.odds:g}", "stake": f"{a.stake:g}", "tax": f"{a.tax:g}",
         "book": a.book or "", "status": "RATED" if rated else "MODEL_NOT_RATED", "verdict": ev["verdict"], "score": f"{ev['score']:.0f}",
         "conf": ev["conf"], "share": f"{ev['share']:.3f}", "model_p": f"{b['p']:.4f}", "model_pl": f"{b['pl']:.4f}",
         "need_odds": f"{b['need']:.2f}" if b["need"] and b["need"] < 99 else "", "edge": f"{b['e']:.4f}", "close_odds": "",
         "outcome": "", "payout": "", "profit": "", "total_games": "", "fav_margin": "", "set1": "", "note": a.note or ""}
    if a.result:
        res = a.result.upper()
        if res == "V":
            r["outcome"], r["payout"], r["profit"] = "V", f"{a.stake:g}", "0"
        else:
            _pos_settle(r, res == "W", a.payout)
    rows.append(r)
    _write_pos(rows)
    print(f"Позиція #{nid}: {ev['n1']} — {ev['n2']} | {_pos_name(r)} @{a.odds:.2f} | ставка {a.stake:g} zł" + (f" | {a.book}" if a.book else "")
          + (f" | результат {r['outcome']} ({float(r['profit']):+.2f} zł)" if r["outcome"] else ""))
    if kind != "U":
        print(f"   {'Фора' if kind == 'H' else 'Рахунок сету'} рахується з боку фаворитки за базою: {ev['fav']}")
    if rated:
        _print_model_line(b)
        print(f"   Вердикт бота для матчу: {ev['verdict']} (оцінка {ev['score']:.0f}/100, {_conf_txt(ev['conf'])})"
              + ("" if b["ok"] else f" | {_no_bet_why(b)}"))
    else:
        why = "; ".join(_ftxt(fl) for fl in ev["excl"]) or "суперниці немає в базі або фаворитка майже невідома"
        print(f"   MODEL_NOT_RATED: модель цей матч не оцінює ({why}). У показники точності моделі позиція не піде, у гроші піде.")
    eff = a.odds * (1.0 - a.tax)
    if a.stake * eff > WIN_TAX_FROM:
        print(f"   ⚠ Виплата {a.stake * eff:.0f} zł перевищує 2 280 zł: з неї знімуть ще 10%. Без цього ставка до {math.floor(WIN_TAX_FROM / eff)} zł.")
    if same_m:
        print(f"   ⚠ На цей матч це вже позиція №{len(same_m) + 1}: разом {m_sum:.0f} zł. Вони виграють і програють разом, це один ризик.")
    if a.bankroll:
        if m_sum > MAX_STAKE_PCT * a.bankroll:
            print(f"   ⚠ На один матч стоїть {m_sum:.0f} zł = {m_sum / a.bankroll:.1%} банку. Стеля бота: {MAX_STAKE_PCT:.0%} ({MAX_STAKE_PCT * a.bankroll:.0f} zł).")
        if md and d_sum > DAY_CAP_PCT * a.bankroll:
            print(f"   ⚠ За день {md} стоїть {d_sum:.0f} zł = {d_sum / a.bankroll:.1%} банку. Денна стеля: {DAY_CAP_PCT:.0%} ({DAY_CAP_PCT * a.bankroll:.0f} zł).")
    if not r["outcome"]:
        print(f"   Після матчу: {_me()} pos-result {nid} --total <геймів> --margin <різниця геймів фаворитки> --set1 6-1   (або --auto, якщо результат уже в базі)")


def _auto_settle(need: list[dict], rows: list[dict]) -> int:
    """Розрахунок відкритих позицій із бази. Матч шукає resmatch.assign (ближчий за датою у вікні ±3 дні, один матч на одну
    пару й день; позиції на сьогоднішні й майбутні матчі не розраховуються: результат у базі міг би належати іншому матчу
    тієї ж пари). Усі позиції одного матчу (різні ринки) беруть той самий результат. -> скільки розраховано."""
    dmin = min(r["match_day"] for r in need).replace("-", "")
    res = result_index(load_matches(), _date_shift(int(dmin), -4 * _resmatch.WINDOW_DAYS), merged_names())
    settled = _resmatch.settled_near(rows, need, lambda r: bool(r["outcome"]))       # розраховані займають свій матч
    found = _resmatch.assign_by_names(need, res, include_today=False, settled=settled)
    done = 0
    for i, m in sorted(found.items()):
        r = need[i]
        if m["total"] is None or m["ret"]:
            print(f"   #{r['id']}: матч не дограно. Розрахуй вручну за правилами букмекера: pos-result {r['id']} --void | --won | --lost")
            continue
        fav_w = m["w"] == r["fav"]
        r["total_games"] = str(m["total"])
        if m["gw"] is not None:
            r["fav_margin"] = str(m["gw"] - m["gl"] if fav_w else m["gl"] - m["gw"])
        if m["sets"]:
            x, y = m["sets"][0]
            r["set1"] = f"{x}-{y}" if fav_w else f"{y}-{x}"
        won = _pos_won(r["kind"], r["key"], m["total"], r["fav_margin"] or None, r["set1"])
        if won is not None:
            r["result_id"] = _resmatch.result_id(m)
            _pos_settle(r, won)
            done += 1
            print(f"   #{r['id']}: {r['p1']} — {r['p2']} | {_pos_name(r)} → {r['outcome']} ({float(r['profit']):+.2f} zł), геймів {m['total']}")
    return done


@journal_locked("POS_FILE")
def pos_result_cmd(a):
    rows = _read_pos()
    if not rows:
        sys.exit(f"Журнал позицій порожній. Спершу: {_me()} pos ...")
    if a.auto:
        need = [r for r in rows if not r["outcome"] and r["match_day"]]
        if not need:
            print("Відкритих позицій з відомою датою немає.")
            return
        done = _auto_settle(need, rows)
        _write_pos(rows)
        print(f"Розраховано з бази: {done}. Лишилось відкритих: {sum(1 for r in rows if not r['outcome'])} (результати потрапляють у базу через auto або import-flashscore).")
        return
    if a.id is None:
        sys.exit("Дай номер позиції або --auto")
    r = next((x for x in rows if x["id"] == str(a.id)), None)
    if r is None:
        sys.exit(f"Позиції #{a.id} немає")
    settle = a.void or a.won or a.lost or a.payout is not None or a.total is not None or a.margin is not None or bool(a.set1)
    if r["outcome"] and settle and not getattr(a, "force", False):     # рішення власника 09.12.2026: без --force не переписуємо
        sys.exit(f"Позицію #{a.id} уже розраховано: {r['outcome']}, результат {float(r['profit'] or 0):+.2f} zł. "
                 f"Щоб переписати, додай --force" + (" (кеф закриття без --force: лише --close)" if a.close else ""))
    if a.close:
        r["close_odds"] = f"{a.close:g}"
    if a.total is not None:
        r["total_games"] = f"{a.total:g}"
    if a.margin is not None:
        r["fav_margin"] = f"{a.margin:g}"
    if a.set1:
        r["set1"] = a.set1.replace(":", "-")
    if a.void:
        r["outcome"], r["payout"], r["profit"] = "V", r["stake"], "0"
    else:
        won = True if a.won else False if a.lost else _pos_won(r["kind"], r["key"], a.total, a.margin, a.set1)
        if won is None:
            if a.close:
                _write_pos(rows)
                print(f"Позиція #{a.id}: записано кеф закриття {a.close:g}")
                return
            need = {"U": "--total <усього геймів>", "H": "--margin <на скільки геймів фаворитка виграла; мінус, якщо програла>", "S": "--set1 6-1 (рахунок 1-го сету з боку фаворитки)"}[r["kind"]]
            sys.exit(f"Для цієї позиції ({_pos_name(r)}) дай {need}, або --won / --lost / --void")
        _pos_settle(r, won, a.payout)
    _write_pos(rows)
    print(f"Позиція #{a.id}: {r['p1']} — {r['p2']} | {_pos_name(r)} @{float(r['odds']):.2f} → {r['outcome']}, результат {float(r['profit']):+.2f} zł")


def _print_mean_edge(rated: list[dict], pf, st) -> None:
    """Середній очікуваний результат (edge) окремо до і з CAL_BET_FROM (за ts запису): до 09.12.2026 — за сирою P, з
    09.12.2026 на «менше» .5 з поправкою — за P з поправкою calibration. Різні основи в одне середнє не складаються."""
    new = lambda r: (r.get("ts") or "")[:10] >= CAL_BET_FROM
    for label, sub in (("до 09.12.2026, за сирою P", [r for r in rated if not new(r)]),
                       ("з 09.12.2026, на «менше» .5 — з поправкою", [r for r in rated if new(r)])):
        if sub:
            ee = sum(float(r["edge"]) for r in sub) / len(sub)
            print(f"   очікуваний результат ({label}): {len(sub)} позицій, у середньому {100 * ee:+.0f}% | "
                  f"фактичний ROI {pf(sub) / st(sub):+.1%}")


def pos_review_cmd(a):
    """Підсумок реальних позицій: гроші, точність моделі, ризик. Матчі й позиції рахуються окремо."""
    rows = _read_pos()
    if not rows:
        sys.exit(f"Журнал позицій порожній. Спершу: {_me()} pos ...")
    done = [r for r in rows if r["outcome"] in ("W", "L")]
    opn = [r for r in rows if not r["outcome"]]
    void = [r for r in rows if r["outcome"] == "V"]
    pkey = _resmatch.pair_key(_resmatch.base_namer())
    mkey = lambda r: (r["match_day"], pkey(r))
    matches = defaultdict(list)
    for r in rows:
        if r["outcome"] != "V":
            matches[mkey(r)].append(r)
    multi = sum(1 for v in matches.values() if len(v) > 1)
    print(f"Позицій: {len(rows)} (розраховано {len(done)}, відкритих {len(opn)}, повернень {len(void)}) | матчів: {len(matches)}, з них з кількома позиціями: {multi}")
    if opn:
        print(f"Відкриті: {len(opn)} позицій на {sum(float(r['stake']) for r in opn):.0f} zł")
    if not done:
        print(f"Розрахованих позицій ще немає. Закривай їх: {_me()} pos-result <номер> ...  або  pos-result --auto")
        return
    st = lambda sub: sum(float(r["stake"]) for r in sub)
    pf = lambda sub: sum(float(r["profit"]) for r in sub)
    n, w_ = len(done), sum(1 for r in done if r["outcome"] == "W")
    need = sum(1.0 / (float(r["odds"]) * (1.0 - float(r["tax"] or DEFAULT_TAX))) for r in done) / n
    cum = peak = dd = 0.0
    for r in sorted(done, key=lambda r: (r["match_day"] or r["ts"][:10], int(r["id"]))):
        cum += float(r["profit"])
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    print(f"ГРОШІ (усі позиції): виграно {w_} з {n} ({w_ / n:.0%}; для нуля треба було {need:.0%}) | поставлено {st(done):.2f} zł | "
          f"результат {pf(done):+.2f} zł | ROI (yield) {pf(done) / st(done):+.1%} | макс. просадка {dd:.2f} zł")
    dm = [v for v in matches.values() if all(r["outcome"] in ("W", "L") for r in v)]
    if dm:
        plus = sum(1 for v in dm if pf(v) > 0)
        print(f"ПО МАТЧАХ (позиції одного матчу складено): {len(dm)} матчів, у плюс {plus}, у мінус {len(dm) - plus}")
    rated = [r for r in done if r["status"] == "RATED"]
    nr = [r for r in done if r["status"] != "RATED"]
    if rated:
        k = len(rated)
        ps = [min(max(float(r["model_p"]), 1e-4), 1 - 1e-4) for r in rated]
        ys = [1 if r["outcome"] == "W" else 0 for r in rated]
        brier = sum((p - y) ** 2 for p, y in zip(ps, ys)) / k
        ll = sum(_ll(p, y) for p, y in zip(ps, ys)) / k
        print(f"МОДЕЛЬ (лише оцінені, {k} позицій; P — сира, model_p): чекала {sum(ps):.1f} виграшів, "
              f"вийшло {sum(ys)} | "
              f"Brier {brier:.3f} (монетка 0.250) | log loss {ll:.3f} (монетка 0.693) | "
              f"фактичний ROI {pf(rated) / st(rated):+.1%}")
        _print_mean_edge(rated, pf, st)
        if multi:
            print("   Позиції одного матчу залежні, тому похибка цих показників більша, ніж здається з кількості позицій.")
    if nr:
        print(f"MODEL_NOT_RATED (окремо, у показники моделі не входять): {len(nr)} позицій, виграно {sum(1 for r in nr if r['outcome'] == 'W')} | "
              f"результат {pf(nr):+.2f} zł на {st(nr):.0f} zł ({pf(nr) / st(nr):+.1%})")

    def grp(title, parts):
        parts = [(nm, sub) for nm, sub in parts if sub]
        if len(parts) < 2 and not (parts and title.startswith("За вердиктом")):
            return
        print(title)
        for nm, sub in parts:
            print(f"   {nm:<28} {len(sub):>3} | виграно {sum(1 for r in sub if r['outcome'] == 'W'):>3} | поставлено {st(sub):>9.0f} | результат {pf(sub):>+10.2f} | ROI {pf(sub) / st(sub):+.1%}")

    new = lambda r: (r.get("ts") or "")[:10] >= CAL_BET_FROM
    adv = [r for r in done if r["verdict"] == "СТАВКА"]
    grp("За вердиктом бота:", [("бот радив ставку до 09.12", [r for r in adv if not new(r)]),
                                ("бот радив ставку з 09.12", [r for r in adv if new(r)]),
                                ("кандидат без ціни", [r for r in done if r["verdict"].startswith("КАНДИДАТ")]),
                                ("бот відхилив або виключив", [r for r in done if not _is_sel(r["verdict"])])])
    grp("За ринком:", [("тотал менше", [r for r in done if r["kind"] == "U"]), ("фора", [r for r in done if r["kind"] == "H"]),
                       ("рахунок 1-го сету", [r for r in done if r["kind"] == "S"])])
    grp("За лінією тоталу:", [(f"менше {k_}", [r for r in done if r["kind"] == "U" and r["key"] == k_])
                              for k_ in sorted({r["key"] for r in done if r["kind"] == "U"}, key=float)])
    ob = lambda r: float(r["odds"])
    grp("За кефом:", [("до 1.60", [r for r in done if ob(r) < 1.60]), ("1.60–1.89", [r for r in done if 1.60 <= ob(r) < 1.90]),
                      ("1.90–2.19", [r for r in done if 1.90 <= ob(r) < 2.20]), ("від 2.20", [r for r in done if ob(r) >= 2.20])])

    def lvl(r):
        m = re.search(r"\bW\s?(15|25|35|40|50|60|75|80|100|125)\b", r.get("tournament") or "", re.I)
        return ("W" + m.group(1)) if m else ("кваліфікація без рівня" if r.get("qual") == "1" else "")
    if any(lvl(r) for r in done):
        grp("За типом турніру:", [(k_ or "не вказано", [r for r in done if lvl(r) == k_]) for k_ in sorted({lvl(r) for r in done})])
    cl = [(float(r["odds"]), float(r["close_odds"])) for r in done if (r.get("close_odds") or "").strip()]
    if cl:
        print(f"CLV (твій кеф проти кефа закриття): {sum(o / c - 1 for o, c in cl) / len(cl):+.1%} на {len(cl)} позиціях (стабільний плюс = реальна перевага)")
    else:
        print(f"CLV: кефів закриття ще немає. Записуй: {_me()} pos-result <номер> --close 1.75")
    top_m = max(matches.values(), key=st)
    line = f"РИЗИК: найбільше на один матч: {st(top_m):.0f} zł ({top_m[0]['p1']} — {top_m[0]['p2']}, позицій: {len(top_m)})"
    days = defaultdict(float)
    for r in rows:
        if r["match_day"] and r["outcome"] != "V":
            days[r["match_day"]] += float(r["stake"])
    if days:
        dmax = max(days, key=days.get)
        line += f" | найбільше за день: {days[dmax]:.0f} zł ({dmax})"
    print(line)
    if a.bankroll:
        over_m = sum(1 for v in matches.values() if st(v) > MAX_STAKE_PCT * a.bankroll)
        over_d = sum(1 for v in days.values() if v > DAY_CAP_PCT * a.bankroll)
        print(f"   при банку {a.bankroll:.0f} zł: стеля на матч {MAX_STAKE_PCT:.0%} = {MAX_STAKE_PCT * a.bankroll:.0f} zł (перевищено в {over_m} з {len(matches)} матчів); "
              f"стеля на день {DAY_CAP_PCT:.0%} = {DAY_CAP_PCT * a.bankroll:.0f} zł (перевищено в {over_d} з {len(days)} днів з датою)")
        if dd > 0.30 * a.bankroll:
            print(f"   ⚠ Просадка {dd:.0f} zł більша за 30% банку: за стоп-правилом тут пауза і перегляд.")
    print(f"Висновок: {n} позицій {'ще замало' if n < 200 else 'вже можна оцінювати'} (для висновку про перевагу потрібно 200–300+ незалежних матчів). "
          "Це облік фактів, а не доказ прибутковості.")
