#!/usr/bin/env python3
"""Дослідження сегментованої калібровки: чи зменшує зсув поправка «зсув у logit-просторі по сегменту (клас даних × рівень турніру)»,
підібрана на ОДНОМУ відрізку і перевірена на ІНШОМУ, що йде після нього (хронологічно, без підглядання).

Модель навчається лише до --fit-before. Прогнози всіх матчів після цього out-of-sample. Далі:
  tune = [--tune-from, --test-from), test = [--test-from, --test-to). Зсув лише по тюну, оцінка лише по тесту.
Запуск: python3 tools/research_calibration.py --data-dir DIR --fit-before 20230101 --tune-from 20230101 --test-from 20250101
"""
import argparse, math, os, sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from itfbot.core.distributions import _cls, _core_fit, _mkt_p, core_bins_build, core_dist       # noqa: E402
from itfbot.config import NO                                                                      # noqa: E402
from itfbot.data import load_matches                                                              # noqa: E402
from itfbot.ratings import walk                                                                   # noqa: E402
from audit_calibration import MetaCollector                                                       # noqa: E402

LINES = (14.5, 15.5, 16.5, 17.5)


def level_group(lvl):
    s = "".join(ch for ch in str(lvl) if ch.isdigit())
    n = int(s) if s else 0
    return "W15" if n in (10, 15) else "W25" if n in (20, 25) else "W35" if n in (30, 35, 40) else "W50+" if n >= 50 else "?"


def dog_bucket(nd):
    return "d0-2" if nd < 3 else "d3-9" if nd < 10 else "d10-29" if nd < 30 else "d30+"


def logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def sig(x):
    return 1 / (1 + math.exp(-x))


def collect(a):
    import itfbot.data as data_mod
    data_mod.DATA_DIR = a.data_dir
    wo = []
    matches = load_matches(wo_out=wo)
    col = MetaCollector(fit_before=a.fit_before, with_scores=False, wo=wo, itf_only=True)
    walk(matches, col.hook)
    K = col.K
    w = _core_fit(col.XtX, col.Xty, list(range(K)))
    bins = core_bins_build(col, w, hi=a.fit_before)
    cache, rows = {}, []
    for i in range(len(col.D)):
        d = col.D[i]
        if d < a.tune_from:
            continue
        xs = col.X[i * K:(i + 1) * K]
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(w, xs)), 0.03), 0.97)
        o = col.O[i * NO:(i + 1) * NO]
        tot, na, nb = o[0], o[5], o[6]
        fav_w = s >= 0.5
        u = s if fav_w else 1.0 - s
        nf, nd = (na, nb) if fav_w else (nb, na)
        c = _cls(nf, nd)
        key = (int(u * 200 + 0.5), c)
        if key not in cache:
            cache[key] = core_dist(bins, key[0] / 200.0, c)
        dd = cache[key]
        if dd is None:
            continue
        surf, lvl, rd = col.meta[i]
        ps = {L: _mkt_p(dd, "U", L) for L in LINES}
        ys = {L: 1.0 if tot < L else 0.0 for L in LINES}
        rows.append({"d": d, "cls": c, "lv": level_group(lvl), "surf": surf, "nf": nf, "nd": nd, "u": u, "ps": ps, "ys": ys, "rd": rd})
    return rows


def fit_shift(items, lam):
    """items: [(logit_p, y)]. Максимізує логправдоподібність Σ[y·log σ(l+s)+…] − λ/2·s². Метод Ньютона, 1 параметр."""
    s = 0.0
    for _ in range(50):
        g, h = -lam * s, lam
        for l, y in items:
            p = sig(l + s)
            g += y - p
            h += p * (1 - p)
        step = g / h
        s += step
        if abs(step) < 1e-9:
            break
    return s


def metrics(pairs):
    n = len(pairs)
    br = sum((p - y) ** 2 for p, y in pairs) / n
    ll = sum(-(y * math.log(min(max(p, 1e-4), 1 - 1e-4)) + (1 - y) * math.log(1 - min(max(p, 1e-4), 1 - 1e-4))) for p, y in pairs) / n
    return br, ll, sum(p for p, _ in pairs) / n, sum(y for _, y in pairs) / n


def seg_fn(name):
    return {
        "global": lambda r: "all",
        "cls": lambda r: r["cls"],
        "lvl": lambda r: r["lv"],
        "cls×lvl": lambda r: (r["cls"], r["lv"] == "W50+"),
        "dogbucket": lambda r: dog_bucket(r["nd"]),
        "dog×lvl": lambda r: (dog_bucket(r["nd"]), r["lv"] == "W50+"),
        "cls×lvl4": lambda r: (r["cls"], r["lv"]),
    }[name]


def evaluate(rows, tune, test, lam):
    print(f"\nλ={lam:g}   (tune n={len(tune)}, test n={len(test)})")
    print(f"{'сегментація':<10} {'лінія':<6} {'Brier до':>9} {'Brier після':>12} {'LL до':>8} {'LL після':>9} {'bias до':>8} {'bias після':>10}")
    for name in ("global", "cls", "lvl", "cls×lvl", "dogbucket", "dog×lvl"):
        fn = seg_fn(name)
        groups = defaultdict(list)
        for r in tune:
            for L in LINES:
                groups[fn(r)].append((logit(r["ps"][L]), r["ys"][L]))
        shifts = {g: fit_shift(it, lam) for g, it in groups.items()}
        for L in (15.5, 16.5):
            b0 = metrics([(r["ps"][L], r["ys"][L]) for r in test])
            b1 = metrics([(sig(logit(r["ps"][L]) + shifts.get(fn(r), 0.0)), r["ys"][L]) for r in test])
            print(f"{name:<10} {L:<6g} {b0[0]:>9.5f} {b1[0]:>12.5f} {b0[1]:>8.4f} {b1[1]:>9.4f} {b0[2] - b0[3]:>+8.3f} {b1[2] - b1[3]:>+10.3f}")
        if name in ("cls×lvl", "dog×lvl"):
            print("   зсуви:", {str(g): round(v, 3) for g, v in sorted(shifts.items(), key=lambda x: str(x[0]))})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--fit-before", type=int, required=True)
    ap.add_argument("--tune-from", type=int, required=True)
    ap.add_argument("--test-from", type=int, required=True)
    ap.add_argument("--test-to", type=int, default=99999999)
    ap.add_argument("--lam", type=float, nargs="*", default=[20.0])
    a = ap.parse_args()
    rows = collect(a)
    tune = [r for r in rows if a.tune_from <= r["d"] < a.test_from]
    test = [r for r in rows if a.test_from <= r["d"] < a.test_to]
    print(f"Навчання моделі до {a.fit_before}; тюн {a.tune_from}–{a.test_from}; тест {a.test_from}–{a.test_to}")
    for lam in a.lam:
        evaluate(rows, tune, test, lam)
    # діагностика: зсув у тесті за сегментами (до поправки)
    print("\nЗсув у ТЕСТІ без поправки, менше 16.5 (прогноз−факт), за клас×рівень:")
    g = defaultdict(list)
    for r in test:
        g[(r["cls"], r["lv"])].append((r["ps"][16.5], r["ys"][16.5]))
    for k in sorted(g):
        m = metrics(g[k])
        print(f"   {k}: n={len(g[k])} прогноз {m[2]:.3f} факт {m[3]:.3f} Δ={m[2] - m[3]:+.3f}")


if __name__ == "__main__":
    main()
