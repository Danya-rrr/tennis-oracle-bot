#!/usr/bin/env python3
"""Поправка повного розкладу ринків (T-028): зсув очікуваної частки геймів u -> u − δ перед вибором схожих матчів.

Хронологічно, без витоку: модель частки геймів і розподіли — лише з матчів до --train-before, ознаки матчу — лише з
результатів, відомих до його можливого початку (itfbot/known.py). δ підбирається на матчах
[--fit-from, --fit-to) за середнім log loss усіх ринків розкладу (рівна вага ринку), перевіряється на [--fit-to, --test-to).
Лише пари з розривом (u ≥ 0.64, фаворитка відома), як у відборі. Тотали «менше» тут не оцінюються: для них calibration.KNOTS.

Запуск:  python3 tools/markets_calib.py [--train-before 20260101 --fit-from 20260101 --fit-to 20260701 --test-to 20261201]
"""
import argparse, math, os, sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from itfbot.config import NO                                                       # noqa: E402
from itfbot.core import markets as MK                                              # noqa: E402
from itfbot.core.distributions import _cls, _core_fit, core_bins_build, core_dist   # noqa: E402
from itfbot.backtests import load_history                                          # noqa: E402
from itfbot.known import EMBARGO, KnownCollector, train_hi, walk                   # noqa: E402

GRID = tuple(round(0.005 * k, 3) for k in range(13))        # δ = 0 … 0.06
U_MIN = 0.64


def events(fm, f):
    """[(ринок, p, сбулось)] для одного матчу: f — факт з боку фаворитки."""
    out = [("перемога", fm["pw"], f["won"]), ("2:0", fm["sets"]["2-0"], f["won"] and f["ns"] == 2),
           ("3 сети", fm["p3"], f["ns"] == 3), ("1-й сет", fm["set_w"][0], MK._won(f["s1"])), ("2-й сет", fm["set_w"][1], MK._won(f["s2"]))]
    out += [(f"фора −{h:g}", fm["hcp"][h], f["mar"] > h) for h in (3.5, 4.5, 5.5, 6.5, 7.5, 8.5)]
    out += [(f"1-й сет менше {L:g}", fm["s1tot"][L], f["s1g"] < L) for L in (8.5, 9.5)]
    out += [(f"слабка менше {L:g}", fm["gd"][L], f["gd"] < L) for L in (4.5, 5.5, 6.5)]
    s1 = dict(fm["s1"])
    out.append(("рахунок 1-го сету (найімовірніший)", fm["s1"][0][1], f["s1"] == fm["s1"][0][0]))
    out.append(("рахунок 1-го сету (P факту)", s1.get(f["s1"], 0.0), None))      # мультиклас: лише log loss
    return out


def _ll(p, y):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return -math.log(p if y else 1 - p)


def score(rows, get, delta):
    """{ринок: [n, сума p, сума факту, Brier, log loss]} для зсуву delta."""
    G = defaultdict(lambda: [0, 0.0, 0, 0.0, 0.0])
    for u, c, f in rows:
        fm = get(u, c, delta)
        if fm is None:
            continue
        for name, p, y in events(fm, f):
            g = G[name]
            g[0] += 1
            g[1] += p
            if y is None:
                g[4] += -math.log(max(p, 1e-4))
                continue
            g[2] += int(y)
            g[3] += (p - y) ** 2
            g[4] += _ll(p, y)
    return G


def mean_ll(G):
    return sum(g[4] / g[0] for g in G.values()) / len(G)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--train-before", type=int, default=20260101)
    ap.add_argument("--fit-from", type=int, default=20260101)
    ap.add_argument("--fit-to", type=int, default=20260701)
    ap.add_argument("--test-to", type=int, default=20261201)
    a = ap.parse_args()
    if not a.train_before <= a.fit_from < a.fit_to < a.test_to:
        sys.exit("Дати мають іти так: --train-before <= --fit-from < --fit-to < --test-to")
    wo = []
    matches = load_history(wo)
    itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
    col = KnownCollector(fit_before=train_hi(a.train_before), wo=wo, itf_only=itf_only)
    walk(matches, col.hook)
    K = col.K
    w = _core_fit(col.XtX, col.Xty, list(range(K)))
    if w is None or col.nfit < 3000:
        sys.exit("замало матчів до --train-before")
    bins = core_bins_build(col, w, hi=train_hi(a.train_before))
    fit, test = [], []
    fit_hi = train_hi(a.fit_to)                             # результат матчу підбору має бути відомий до перевірки
    for i in range(len(col.D)):
        d = col.D[i]
        if d < a.fit_from or d >= a.test_to or fit_hi <= d < a.fit_to:
            continue
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(w, col.X[i * K:(i + 1) * K])), 0.03), 0.97)
        o = col.O[i * NO:(i + 1) * NO]
        gw, gl, w1, l1, na, nb = o[1], o[2], o[3], o[4], o[5], o[6]
        fw = s >= 0.5
        u = s if fw else 1.0 - s
        c = _cls(na, nb) if fw else _cls(nb, na)
        if u < U_MIN or c == 2:
            continue
        ns, w2, l2 = col.Q[3 * i], col.Q[3 * i + 1], col.Q[3 * i + 2]
        f = {"won": fw, "ns": ns, "s1": f"{w1}-{l1}" if fw else f"{l1}-{w1}", "s2": f"{w2}-{l2}" if fw else f"{l2}-{w2}",
             "mar": (gw - gl) if fw else (gl - gw), "gd": gl if fw else gw, "s1g": w1 + l1}
        (fit if d < a.fit_to else test).append((u, c, f))
    cache = {}

    def get(u, c, delta):
        key = (int(u * 200 + 0.5), c, delta)
        if key not in cache:
            cache[key] = MK.compute(core_dist(bins, max(key[0] / 200.0 - delta, 0.5), c))
        return cache[key]

    print(f"Навчання моделі: дати рядків раніше {train_hi(a.train_before)} ({col.nfit} матчів). Підбір δ: {a.fit_from}–{fit_hi} "
          f"({len(fit)} пар з розривом); перевірка: {a.fit_to}–{a.test_to} ({len(test)}). "
          f"Останні {EMBARGO} днів перед підбором і перевіркою пропущено.")
    res = {dl: (mean_ll(score(fit, get, dl)), mean_ll(score(test, get, dl))) for dl in GRID}
    best = min(GRID, key=lambda dl: res[dl][0])
    print("δ      log loss підбір   log loss перевірка (середнє по ринках, менше = краще)")
    for dl in GRID:
        print(f"{dl:.3f}  {res[dl][0]:.5f}          {res[dl][1]:.5f}{'   ← вибрано на підборі' if dl == best else ''}")
    g0, g1 = score(test, get, 0.0), score(test, get, best)
    print(f"\nПеревірка {a.fit_to}–{a.test_to}: без поправки → з δ = {best:.3f} (прогноз / факт · Brier · log loss)")
    for name in g0:
        n, p0, y, b0, l0 = g0[name]
        _n, p1, _y, b1, l1 = g1[name]
        fact = f"факт {y / n:.1%}" if b0 else "мультиклас"
        print(f"  {name:<36} n={n:>5} | {p0 / n:.1%} → {p1 / n:.1%} | {fact} | Brier {b0 / n:.4f} → {b1 / n:.4f} | ll {l0 / n:.4f} → {l1 / n:.4f}")


if __name__ == "__main__":
    from itfbot.util import utf8_stdio
    utf8_stdio()
    main()
