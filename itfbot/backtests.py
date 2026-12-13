"""Старі walk-forward тести і симуляція ставок: backtest, backtest-totals, simulate, tune.
Стан для прогнозу — лише з результатів, відомих до можливого початку матчу (known.walk)."""
import math, sys, zlib
from collections import defaultdict

from .config import DEFAULT_TAX, TENDENCY_K
from .data import load_training
from .known import walk
from .ratings import Totals
from .util import _days, _ll


def _has_day(ymd: int) -> bool:
    try:
        _days(ymd)
    except ValueError:
        return False
    return True


def load_history(wo_out: list | None = None) -> list[dict]:
    """load_training без рядків, дати яких немає в календарі (20240231): невідомо, які результати відомі до такого матчу.
    Їх кількість друкується, як у build --until (cutoff: undated)."""
    wo = [] if wo_out is None else wo_out
    rows = load_training(wo_out=wo)
    matches = [m for m in rows if _has_day(m["date"])]
    played = [x for x in wo if _has_day(x[0])]
    undated = len(rows) - len(matches) + len(wo) - len(played)
    wo[:] = played
    if undated:
        print(f"Пропущено рядків бази з нерозбірливою датою: {undated}")
    return matches


def backtest(test_fraction):
    matches = load_history()
    if len(matches) < 200:
        sys.exit("Замало матчів для бектесту")
    split = int(len(matches) * (1 - test_fraction))
    st = {"ll": 0.0, "br": 0.0, "hit": 0, "n": 0, "llr": 0.0, "nr": 0}
    bins = defaultdict(lambda: [0, 0.0, 0])
    tested = {id(m) for m in matches[split:]}               # known.walk іде за днем початку, а не за порядком рядків

    def hook(m, elo, tot, p_fav):
        if id(m) not in tested or elo.n[m["w"]] < 5 or elo.n[m["l"]] < 5:
            return
        flip = (zlib.crc32(f'{m["w"]}|{m["l"]}|{m["date"]}'.encode()) & 1) == 1
        a, b, y = (m["l"], m["w"], 0) if flip else (m["w"], m["l"], 1)
        p = min(max(elo.prob(a, b, m["surface"]), 1e-4), 1 - 1e-4)
        st["ll"] += _ll(p, y); st["br"] += (p - y) ** 2
        st["hit"] += 1 if (p > 0.5) == bool(y) else 0; st["n"] += 1
        k = min(int(p * 10), 9)
        bins[k][0] += 1; bins[k][1] += p; bins[k][2] += y
        if m["wr"] and m["lr"]:
            ra, rb = (m["lr"], m["wr"]) if flip else (m["wr"], m["lr"])
            pr = 0.5 + 0.4 * math.tanh((math.log(rb) - math.log(ra)) * 0.6)
            st["llr"] += _ll(pr, y); st["nr"] += 1

    walk(matches, hook)
    n = st["n"]
    print(f"[Elo] Тест на {n} матчах (walk-forward)")
    print(f"  log loss {st['ll'] / n:.4f} (50/50 = 0.6931) | Brier {st['br'] / n:.4f} (50/50 = 0.2500) | точність {st['hit'] / n:.1%}")
    if st["nr"]:
        print(f"  база 'за рейтингом': log loss {st['llr'] / st['nr']:.4f}")
    print("  калібровка (передбачена -> реальна):")
    for k in sorted(bins):
        c, sp, sy = bins[k]
        if c >= 20:
            print(f"    {k * 10:>2}-{k * 10 + 10:<3}% : {sp / c:.1%} -> {sy / c:.1%}  (n={c})")


def backtest_totals(test_fraction):
    matches = load_history()
    if sum(1 for m in matches if m["total"] is not None) < 300:
        sys.exit("Замало матчів із повним рахунком для бектесту тоталів")
    split = int(len(matches) * (1 - test_fraction))
    tested = {id(m) for m in matches[split:]}
    S = {"n": 0, "ll": 0.0, "llb": 0.0}
    bins = defaultdict(lambda: [0, 0.0, 0])

    def hook(m, elo, tot, p_fav):
        if id(m) not in tested or m["total"] is None or m["ret"] or elo.n[m["w"]] < 5 or elo.n[m["l"]] < 5:
            return
        b = Totals.pbin(p_fav)
        key = tot.key(m["tour"], m["surface"], b, m["bo"])
        mu = tot.mean(key)
        if mu is None or tot.n[key] < 30:
            return
        line = math.floor(mu) + 0.5               # лінія навколо очікуваного (як би поставив букмекер)
        p = tot.p_under(m["tour"], m["bo"], m["surface"], b, line, m["w"], m["l"])
        pb = tot.p_under_base(m["tour"], m["bo"], line)
        if p is None or pb is None:
            return
        y = 1 if m["total"] < line else 0
        S["n"] += 1; S["ll"] += _ll(p, y); S["llb"] += _ll(pb, y)
        k = min(int(p * 10), 9)
        bins[k][0] += 1; bins[k][1] += p; bins[k][2] += y

    walk(matches, hook)
    n = S["n"]
    print(f"[Тотали] Тест на {n} матчах, лінія = ближчий .5 до очікуваної кількості геймів")
    print(f"  log loss моделі:        {S['ll'] / n:.4f}")
    print(f"  log loss бази (без Elo/гравців): {S['llb'] / n:.4f}   (модель краща, якщо менше)")
    print("  калібровка P(Under) (передбачена -> реальна):")
    for k in sorted(bins):
        c, sp, sy = bins[k]
        if c >= 20:
            print(f"    {k * 10:>2}-{k * 10 + 10:<3}% : {sp / c:.1%} -> {sy / c:.1%}  (n={c})")
    print("\n  Увага: це тест НА ВЛАСНІЙ 'лінії'. Реальний edge є лише проти справжньої лінії букмекера.")


# ---------- масова симуляція на минулих матчах ----------
def _start_index(matches, eval_from, fraction):
    if eval_from:
        for i, m in enumerate(matches):
            if m["date"] >= eval_from:
                return i
        sys.exit("Немає матчів після дати --eval-from")
    return int(len(matches) * (1 - fraction))


def eval_totals(matches, start_idx, k=TENDENCY_K, margin=0.06, tax=DEFAULT_TAX, thr=0.03,
                offsets=(-1, 0, 1), min_key_n=300, scale=1.0, book="elo"):
    """Walk-forward: модель бачить лише результати, відомі до можливого початку кожного тестового матчу.
    book='base': 'букмекер' = середній розподіл по туру (не знає ні гравців, ні сили фаворита).
    book='elo' : 'букмекер' = розподіл за силою фаворита (Elo), але без знання окремих гравців. СУВОРІШЕ.
    Ставимо на сторону, де модель бачить edge > thr (після податку)."""
    S = {"n": 0, "ll": 0.0, "llb": 0.0, "matches": 0}
    bets = []
    cal = defaultdict(lambda: [0, 0.0, 0])
    tested = {id(m) for m in matches[start_idx:]}

    def hook(m, elo, tot, p_fav):
        if id(m) not in tested or m["total"] is None or m["ret"] or elo.n[m["w"]] < 5 or elo.n[m["l"]] < 5:
            return
        b = Totals.pbin(p_fav)
        key = tot.key(m["tour"], m["surface"], b, m["bo"])
        bkey = (m["tour"], m["bo"], "*", -1)
        if tot.n[key] < min_key_n or tot.n[bkey] < min_key_n:
            return
        if book == "elo":
            pb_fn = lambda L: tot._pu(key, L, 0.0)
            mu = tot.mean(key)
        else:
            pb_fn = lambda L: tot.p_under_base(m["tour"], m["bo"], L)
            mu = tot.mean(bkey)
        L0 = math.floor(mu) + 0.5
        L0 = min((L0 - 1, L0, L0 + 1), key=lambda L: abs((pb_fn(L) or 0.5) - 0.5))
        S["matches"] += 1
        for off in offsets:
            L = L0 + off
            pb = pb_fn(L)
            p = tot.p_under(m["tour"], m["bo"], m["surface"], b, L, m["w"], m["l"])
            if pb is None or p is None:
                continue
            pb = min(max(pb, 0.02), 0.98)
            y = 1 if m["total"] < L else 0
            S["n"] += 1; S["ll"] += _ll(p, y); S["llb"] += _ll(pb, y)
            c = cal[min(int(p * 10), 9)]
            c[0] += 1; c[1] += p; c[2] += y
            ou, oo = 1.0 / (pb + margin / 2), 1.0 / ((1 - pb) + margin / 2)
            eu, eo = p * ou * (1 - tax) - 1, (1 - p) * oo * (1 - tax) - 1
            side, e, o, win = ("Under", eu, ou, y == 1) if eu >= eo else ("Over", eo, oo, y == 0)
            if e > thr:
                bets.append((e, (o * (1 - tax) - 1) if win else -1.0, m["tour"], side, m["date"] // 10000, off))

    walk(matches, hook, k=k, scale=scale)
    return S, bets, cal


def _roi_line(label, rows):
    n = len(rows)
    if n == 0:
        print(f"    {label:<14} ставок 0")
        return
    pr = [r[1] for r in rows]
    mean = sum(pr) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in pr) / max(n - 1, 1))
    se = 1.96 * sd / math.sqrt(n)
    hit = sum(1 for x in pr if x > 0) / n
    print(f"    {label:<14} ставок {n:>6} | влучань {hit:.1%} | ROI {mean:+.1%} ± {se:.1%}")


def _offsets(a):
    return tuple(float(x) for x in a.offsets.split(","))


def simulate_cmd(a):
    matches = load_history()
    if sum(1 for m in matches if m["total"] is not None) < 1000:
        sys.exit("Замало матчів. Спершу: download/копіювання даних && build")
    start = _start_index(matches, a.eval_from, a.test_fraction)
    S, bets, cal = eval_totals(matches, start, a.tendency_k, a.margin, a.tax, a.thr,
                               offsets=_offsets(a), scale=a.shift_scale, book=a.book)
    if not S["n"]:
        sys.exit("У тестовому періоді не набралось матчів (потрібно більше даних до нього)")
    d0 = matches[start]["date"]
    bk = {"base": "середній розподіл по туру", "elo": "розподіл за силою фаворита (Elo), без знання гравців"}[a.book]
    print(f"Симуляція: {S['matches']} матчів з {d0}, {S['n']} пар матч×лінія (3 лінії на матч)")
    print(f"  'Букмекер': {bk}; K={a.tendency_k:g}, шкала зсуву {a.shift_scale:g}")
    print(f"  Модель log loss {S['ll'] / S['n']:.4f} | 'букмекер' {S['llb'] / S['n']:.4f} "
          f"(менше = краще; різниця {S['llb'] / S['n'] - S['ll'] / S['n']:+.4f})")
    print("  Калібровка P(Under) (передбачена -> реальна):")
    for k in sorted(cal):
        c, sp, sy = cal[k]
        if c >= 50:
            print(f"    {k * 10:>2}-{k * 10 + 10:<3}% : {sp / c:.1%} -> {sy / c:.1%}  (n={c})")
    print(f"  Симуляція ставок (маржа {a.margin:.0%}, податок {a.tax:.0%}, поріг edge {a.thr:.0%}, ставка 1 одиниця):")
    _roi_line("усі", bets)
    for lo, hi in ((a.thr, 0.06), (0.06, 0.10), (0.10, 9)):
        _roi_line(f"edge {lo:.0%}–{'∞' if hi == 9 else format(hi, '.0%')}", [b for b in bets if lo <= b[0] < hi])
    for t in ("W", "M"):
        _roi_line("жінки" if t == "W" else "чоловіки", [b for b in bets if b[2] == t])
    for s_ in ("Under", "Over"):
        _roi_line(s_, [b for b in bets if b[3] == s_])
    for y in sorted({b[4] for b in bets}):
        _roi_line(f"рік {y}", [b for b in bets if b[4] == y])
    for off in sorted({b[5] for b in bets}):
        _roi_line(f"лінія {off:+g}", [b for b in bets if b[5] == off])
    print("  ⚠ Справжній букмекер знає більше, тож реальний ROI буде нижчим. "
          "± приблизна похибка (3 лінії одного матчу корельовані, тож вона занижена).")


def tune_cmd(a):
    matches = load_history()
    start = _start_index(matches, a.eval_from, a.test_fraction)
    ks = [float(x) for x in a.ks.split(",")]
    scales = [float(x) for x in a.scales.split(",")]
    print(f"Підбір (K = обережність до окремих гравців, шкала = множник зсуву). 'Букмекер': {a.book}")
    print(f"  {'K':>5} {'шкала':>6} | log loss | 'букм.' | краще на | ставок | ROI")
    grid = [(1.0, 0.0)] + [(k, sc) for k in ks for sc in scales]
    for k, sc in grid:
        S, bets, _ = eval_totals(matches, start, k, a.margin, a.tax, a.thr, offsets=_offsets(a), scale=sc, book=a.book)
        if not S["n"]:
            continue
        roi = sum(b[1] for b in bets) / len(bets) if bets else 0.0
        kk = "без" if sc == 0.0 else f"{k:g}"
        print(f"  {kk:>5} {sc:>6g} | {S['ll'] / S['n']:.4f}  | {S['llb'] / S['n']:.4f} | {S['llb'] / S['n'] - S['ll'] / S['n']:+.4f}  | {len(bets):>6} | {roi:+.1%}", flush=True)
    print("  Обери рядок з найбільшим 'краще на', потім: build --tendency-k <K> --shift-scale <шкала>.")
