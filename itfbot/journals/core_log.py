"""Журнал відбору Core Engine (core_log.csv) і core-review."""
import csv, datetime, os, re, sys

from ..config import CORE_LINES, CORE_LOG, CORE_RUNS, DAY_UA, ODDS_HI, ODDS_LO, PRIO_DAYS
from ..core.distributions import _mkt_name
from ..core.match import _is_sel
from ..core.state import _date_shift, _dord, _me
from ..data import load_matches, result_index
from ..model import merged_names
from . import resmatch as _resmatch
from .positions import CAL_BET_FROM, _read_pos, _with_extra_cols
from ..util import atomic_write, journal_locked


# ---------- журнал і перевірка після матчів ----------
CORE_COLS = (["run_ts", "match_day", "start", "wd", "prio", "tournament", "qual", "surface", "p1", "p2", "fav", "dog", "verdict", "score"]
             + [f"c{i}" for i in range(1, 11)]
             + ["share", "share_lo", "conf", "psr_fav", "psr_dog", "n_fav", "n_dog", "p_win", "odds_fav", "odds_dog", "odds_ts",
                "p_book", "p_diff", "odds_fav_open", "odds_move"]
             + [f"p{L:g}" for L in CORE_LINES] + [f"o{L:g}" for L in CORE_LINES]
             + ["quotes", "best", "best_kind", "best_key", "best_odds", "edge", "edge_lo", "stake", "pos", "neg", "data", "excl",
                "total_games", "fav_margin", "set1", "result"]
             + ["junior_n", "result_id"])                 # сума юніорських матчів пари в оцінці (рішення власника 08.12.2026); порожньо — немає


def _read_core_log():
    if not os.path.exists(CORE_LOG):
        return []
    with open(CORE_LOG, newline="", encoding="utf-8-sig") as f:      # читає файл і з позначкою BOM, і без неї
        return list(csv.DictReader(f))


def _write_core_log(rows: list[dict], mode: str = "w") -> None:
    """mode 'w' = переписати весь журнал, 'a' = дописати. BOM на початку файлу потрібен, щоб Excel показував кирилицю.
    Чужі колонки (яких немає в CORE_COLS) не стираються: вони лишаються в кінці."""
    cols = _with_extra_cols(CORE_COLS, rows)
    if mode == "a" and os.path.exists(CORE_LOG) and os.path.getsize(CORE_LOG) > 0:
        with open(CORE_LOG, newline="", encoding="utf-8-sig") as f:
            head = next(csv.reader(f), [])
        if head[:len(CORE_COLS)] == CORE_COLS and set(cols) <= set(head):
            cols = head                           # шапка вміщує всі колонки: дописуємо в її порядку
        else:                                     # журнал від іншої версії бота: переписуємо з теперішніми колонками
            rows, mode = _read_core_log() + list(rows), "w"
            cols = _with_extra_cols(CORE_COLS, rows)
    new = mode == "w" or not os.path.exists(CORE_LOG) or os.path.getsize(CORE_LOG) == 0
    with (atomic_write if mode == "w" else open)(CORE_LOG, mode, newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


@journal_locked("CORE_LOG")
def core_log(evs):
    """Дописує всі оцінені матчі в журнал. Якщо матч уже був у журналі з іншим кефом, рахує рух кефа від першого запису."""
    old = _read_core_log()
    first = {}
    for r in old:
        k = (r.get("match_day"), r.get("fav"), r.get("dog"))
        if r.get("odds_fav") and k not in first:
            first[k] = r["odds_fav"]
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    out = []
    for ev in evs:
        m, mk = ev["meta"], ev["mk"]
        md = datetime.date.fromordinal(ev["day"]).isoformat()
        r = {"run_ts": ts, "match_day": md, "start": m.get("when", ""), "wd": DAY_UA[ev["wd"]], "prio": int(ev["wd"] in PRIO_DAYS),
             "tournament": m.get("t", ""), "qual": int(bool(ev["qual"])), "surface": ev["surf"], "p1": ev["n1"], "p2": ev["n2"],
             "fav": ev["fav"], "dog": ev["dog"], "verdict": ev["verdict"], "score": f"{ev['score']:.1f}",
             "share": f"{ev['share']:.3f}", "share_lo": f"{ev['share_lo']:.3f}", "conf": ev["conf"],
             "psr_fav": f"{ev['psr_f']:.0f}", "psr_dog": f"{ev['psr_d']:.0f}", "n_fav": ev["F"]["n"], "n_dog": ev["D"]["n"],
             "p_win": f"{mk['pw']:.3f}",
             "pos": " ".join(c for c, _ in ev["pos"]), "neg": " ".join(c for c, _ in ev["neg"]),
             "data": " ".join(c for c, _ in ev["data"]), "excl": " ".join(c for c, _ in ev["excl"]), "total_games": "", "result": "",
             "junior_n": str(sum(ev["junior"].values())) if ev.get("junior") else ""}
        for i, s in enumerate(ev["subs"], 1):
            r[f"c{i}"] = "" if s is None else f"{s:.2f}"
        if ev["of"]:
            k = (md, ev["fav"], ev["dog"])
            op = first.get(k) or f"{ev['of']:g}"
            r.update({"odds_fav": f"{ev['of']:g}", "odds_dog": f"{ev['od']:g}" if ev["od"] else "", "odds_ts": ts,
                      "p_book": f"{ev['pb']:.3f}" if ev["pb"] is not None else "",
                      "p_diff": f"{mk['pw'] - ev['pb']:+.3f}" if ev["pb"] is not None else "",
                      "odds_fav_open": op, "odds_move": f"{ev['of'] - float(op):+.2f}"})
            first.setdefault(k, op)
        for L, p, pl, need in ev["lines"]:
            r[f"p{L:g}"] = f"{p:.3f}"
        for b in ev["bets"]:
            if b["kind"] == "U" and b["key"] in CORE_LINES:
                r[f"o{b['key']:g}"] = f"{b['odds']:g}"
        r["quotes"] = " ".join(f"{b['kind']}{b['key']}@{b['odds']:g}" for b in ev["bets"])
        b = ev["best"]
        if b:                      # edge/edge_lo з 09.12.2026 — з поправкою calibration (рішення власника)
            r.update({"best": _mkt_name(b["kind"], b["key"]), "best_kind": b["kind"], "best_key": str(b["key"]),
                      "best_odds": f"{b['odds']:g}", "edge": f"{b['e']:.3f}",
                      "edge_lo": f"{b['el']:.3f}", "stake": f"{ev['stake']:.0f}" if ev["stake"] is not None else ""})
        out.append(r)
    _write_core_log(out, "a")


def _bet_won(r):
    """Чи зайшла порада бота з рядка журналу: True / False / None (розрахувати неможливо)."""
    kind, key = r.get("best_kind") or "", r.get("best_key") or ""
    try:
        if kind == "U":
            return None if float(r["total_games"]) == float(key) else float(r["total_games"]) < float(key)     # рівно на цілій лінії: повернення
        if kind == "H":
            return None if float(r["fav_margin"]) == float(key) else float(r["fav_margin"]) > float(key)
        if kind == "S":
            return r["set1"] == key if r.get("set1") else None
    except (KeyError, TypeError, ValueError):
        pass
    return None


def _print_bet_group(rows: list[dict], tax: float, label: str) -> None:
    """Підсумок порад «СТАВКА» однієї групи: влучання, потрібна частка, ROI після податку tax."""
    pr, need_p, pr_in, pr_out = [], 0.0, [], []
    for r in rows:
        won = _bet_won(r)
        if won is None:
            continue
        o = float(r["best_odds"])
        pr.append(o * (1.0 - tax) - 1.0 if won else -1.0)
        (pr_in if ODDS_LO <= o <= ODDS_HI else pr_out).append(pr[-1])
        need_p += 1.0 / (o * (1.0 - tax))
    if not pr:
        return
    n = len(pr)
    print(f"Ставки за порадою бота ({label}): {n} | влучань {sum(1 for x in pr if x > 0) / n:.0%} "
          f"(для нуля треба було {need_p / n:.0%}) | ROI на одиницю ставки після податку {tax:.0%}: {sum(pr) / n:+.1%}")
    for title, sub in (("з кефом 1.43–2.00", pr_in), ("з іншим кефом", pr_out)):
        if sub and len(sub) < n:
            print(f"   {title}: {len(sub)} | влучань {sum(1 for x in sub if x > 0) / len(sub):.0%} | "
                  f"ROI {sum(sub) / len(sub):+.1%}")


def _print_bot_bets(done: list[dict], tax: float) -> None:
    """Поради «СТАВКА» окремо до і з CAL_BET_FROM (за run_ts): до — правило за сирою P, з 09.12.2026 — за P з поправкою
    calibration (рішення власника). Різні правила в одному ROI не складаються. Запуски 09.12.2026 до оновлення коду
    потрапляють у другу групу."""
    bets = [r for r in done if r["verdict"] == "СТАВКА" and r.get("best_odds")]
    new = lambda r: (r.get("run_ts") or "")[:10] >= CAL_BET_FROM
    _print_bet_group([r for r in bets if not new(r)], tax, "до 09.12.2026, правило за сирою P")
    _print_bet_group([r for r in bets if new(r)], tax, "з 09.12.2026, правило за P з поправкою")


def _review_positions(last):
    """Лічильники етапів і зв'язок журналу відбору з журналом реальних ставок (pos / pos-result)."""
    found = None
    if os.path.exists(CORE_RUNS):
        with open(CORE_RUNS, newline="", encoding="utf-8") as f:
            found = sum(int(r["found"]) for r in csv.DictReader(f) if (r.get("found") or "").isdigit())
    rows = list(last.values())
    print("Етапи: " + (f"знайдено в розкладах {found} (з повторами між запусками) | " if found else "")
          + f"проаналізовано {len(rows)} | відібрано {sum(1 for r in rows if _is_sel(r['verdict']))} | "
          f"з порадою ставки {sum(1 for r in rows if r['verdict'] == 'СТАВКА')}")
    bets = [dict(r, ts=(r["match_day"] or r["ts"])) for r in _read_pos()]                    # журнал позицій (pos)
    if not bets:
        print(f"Твої реальні ставки: журнал порожній. Записуй їх через {_me()} pos ... і {_me()} pos-result ..., тоді тут буде порівняння з відбором бота.")
        return
    to_base = _resmatch.base_namer()
    tk = lambda t: {x for x in re.sub(r"[^\w\s]", " ", to_base(t).lower()).split() if len(x) > 2}
    idx = [(_dord(int(r["match_day"].replace("-", ""))), tk(r["p1"]), tk(r["p2"]), r) for r in rows]
    G = {"відібрані ботом": [], "відхилені або виключені ботом": [], "поза журналом бота": []}
    for b in bets:
        a1, a2 = tk(b.get("p1") or ""), tk(b.get("p2") or "")
        hit = None
        if a1 and a2:
            try:
                d = datetime.date.fromisoformat(b["ts"][:10]).toordinal()
            except ValueError:
                d = None
            for day, t1, t2, r in idx:
                if d is not None and abs(day - d) <= 3 and ((a1 <= t1 and a2 <= t2) or (a1 <= t2 and a2 <= t1)):
                    hit = r
        G["поза журналом бота" if hit is None else "відібрані ботом" if _is_sel(hit["verdict"]) else "відхилені або виключені ботом"].append(b)
    print(f"Твої реальні ставки: {len(bets)} | розраховано {sum(1 for b in bets if b.get('outcome') in ('W', 'L'))}")
    for title, sub in G.items():
        st_ = [b for b in sub if b.get("outcome") in ("W", "L")]
        if not sub:
            continue
        stake = sum(float(b["stake"] or 0) for b in st_)
        prof = sum(float(b["profit"] or 0) for b in st_)
        print(f"   на матчі, {title}: {len(sub)}" + (f" | розраховано {len(st_)}, виграло {sum(1 for b in st_ if b['outcome'] == 'W')}, "
              f"результат {prof:+.2f} zł на {stake:.0f} zł ставок ({prof / stake:+.1%})" if st_ and stake else ""))


@journal_locked("CORE_LOG")
def core_review_cmd(a):
    """Після матчів: сам знаходить результати в базі, дописує їх у журнал і порівнює прогноз із фактом
    окремо для відібраних і відхилених матчів."""
    rows = _read_core_log()
    if not rows:
        sys.exit(f"Журнал {os.path.basename(CORE_LOG)} порожній. Спершу: auto, core або card")
    need = [r for r in rows if not (r.get("total_games") or "").strip()]
    if need:
        dmin = min(r["match_day"] for r in need).replace("-", "")
        res = result_index(load_matches(), _date_shift(int(dmin), -4 * _resmatch.WINDOW_DAYS), merged_names())
        settled = _resmatch.settled_near(rows, need, lambda r: bool((r.get("total_games") or "").strip()))
        found = _resmatch.assign_by_names(need, res, settled=settled)      # матч бази — одній парі й дню
        filled = 0
        for i, m in found.items():
            r = need[i]
            r["result_id"] = _resmatch.result_id(m)
            if m["total"] is None or m["ret"]:
                r["total_games"], r["result"] = "RET", "не дограно"
            else:
                fav_w = m["w"] == r["fav"]
                r["total_games"] = str(m["total"])
                if m["gw"] is not None:
                    r["fav_margin"] = str(m["gw"] - m["gl"] if fav_w else m["gl"] - m["gw"])
                if m["sets"]:
                    x, y = m["sets"][0]
                    r["set1"] = f"{x}-{y}" if fav_w else f"{y}-{x}"
                r["result"] = ("фаворитка виграла " if fav_w else "фаворитка програла ") + (
                    " ".join(f"{x}-{y}" for x, y in m["sets"]) if m["sets"] else f"{m['gw']}-{m['gl']}")
            filled += 1
        if filled:
            _write_core_log(rows, "w")
        print(f"Результатів знайдено в базі й дописано: {filled}. Без результату лишилось: {len(need) - filled} "
              f"(результати потрапляють у базу через auto або import-flashscore).")
    last, key = {}, _resmatch.pair_key(_resmatch.base_namer())      # один матч до і після name-link — останній рядок
    for r in rows:
        last[(r["match_day"], key(r))] = r
    done = [r for r in last.values() if (r.get("total_games") or "").strip().isdigit()]
    print(f"Матчів у журналі: {len(last)} | з результатом: {len(done)}")
    _review_positions(last)
    if not done:
        return

    def grp(title, sub):
        if not sub:
            return
        n = len(sub)
        parts = []
        for L in (15.5, 16.5):
            ps = [float(r[f"p{L:g}"]) for r in sub if r.get(f"p{L:g}")]
            ys = [1 if float(r["total_games"]) < L else 0 for r in sub if r.get(f"p{L:g}")]
            if ps:
                parts.append(f"менше {L:g}: модель {sum(ps) / len(ps):.0%} → факт {sum(ys) / len(ys):.0%}")
        mean = sum(float(r["total_games"]) for r in sub) / n
        print(f"  {title:<26} {n:>4} | " + " | ".join(parts) + f" | у середньому {mean:.1f} геймів")

    print("Прогноз проти факту за групами (чи не відсікають фільтри цінні матчі):")
    for v in ("СТАВКА", "КАНДИДАТ БЕЗ ЦІНИ", "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ", "КАНДИДАТ", "СЛАБКИЙ", "НЕ ПРОЙШОВ", "ВИКЛЮЧЕНО"):
        grp(v, [r for r in done if r["verdict"] == v])
    sel = [r for r in done if _is_sel(r["verdict"])]
    if sel:
        print("Відібрані матчі в розрізах гіпотези:")
        grp("дні Нд–Ср", [r for r in sel if r["prio"] == "1"])
        grp("інші дні", [r for r in sel if r["prio"] != "1"])
        uq = lambda r: [float(q.split("@")[1]) for q in (r.get("quotes") or "").split() if q[:1] == "U" and "@" in q]
        grp("є тотал з кефом 1.43–2.00", [r for r in sel if any(ODDS_LO <= o <= ODDS_HI for o in uq(r))])
        grp("кефи на тотали інші", [r for r in sel if uq(r) and not any(ODDS_LO <= o <= ODDS_HI for o in uq(r))])
    _print_bot_bets(done, a.tax)
    n = len(done)
    print(f"Висновок: {n} матчів {'ще замало' if n < 200 else 'вже можна оцінювати'} (для висновку потрібно 200–300+). "
          "Якщо «факт» стабільно нижчий за «модель», модель переоцінює і пороги треба піднімати.")
