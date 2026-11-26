#!/usr/bin/env python3
"""Досяжність PASS на СПРАВЖНІХ історичних вікнах (ревізія 5; H4). Результати — фактичні (y з бази), прогнози — покрокові
Core (див. tools/coverage_sim.py --dump). Для кожного ковзного вікна 12/24/36 ISO-тижнів і обсягу (FULL; V300 — цілі турніри
до 300 матчів на тиждень, seed фіксований) рахуються статуси кожного критерію кожним методом за правилами протоколу.

Це не перевірка покриття (істина невідома), а відповідь на питання «що дав би протокол на справжній моделі в минулому».
Вікна перекриваються, тож частки описові, а не незалежні оцінки імовірності.

  python -B tools/power_sim.py --hist /tmp/hist.json --out /tmp/power.json
"""
import argparse, json, os, random, sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coverage_sim_stage1 as C   # noqa: E402  (версія етапу 1, SHA f96d9d0e…; аналіз справжніх вікон ревізії 5)
from coverage_sim_stage1 import Q  # noqa: E402

LEVEL = {12: 0.95, 24: 0.975, 36: 0.975}


def windows(W, L, step):
    return [W[i:i + L] for i in range(0, len(W) - L + 1, step)]


def real_rows(rows_by_week, weeks):
    out = []
    for w, rows in zip(weeks, rows_by_week):
        for r in rows:
            out.append({"wk": w, "tid": r["tid"], "pl": (r["w"], r["l"]), "gap": r["gap"], "p1": r["p"], "p2": r["t2p"],
                        "y1": r["y"], "y2": 1 if r["pw_w"] > 0.5 else 0, "m1": r["p"], "m2": r["t2p"]})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hist", required=True)
    ap.add_argument("--out")
    ap.add_argument("--step", type=int, default=1)
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    R, byw, W, TP = C._cache(os.path.abspath(a.hist))
    res = defaultdict(Counter)
    est = defaultdict(list)
    for vol in ("FULL", "V300"):
        for L in (12, 24, 36):
            for ws in windows(W, L, a.step):
                rng = random.Random(f"{C.SEED}|power|{vol}|{ws[0]}")
                rbw = C.select_weeks(byw, ws, vol, rng)
                data = real_rows(rbw, ws)
                st = {}
                for crit in C.CRITERIA:
                    rows = [r for r in data if r["gap"]] if crit == "B_bias" else data
                    ok_min, mins = C.minimums(rows)
                    fit, _, c, kind = C.crit_fit(crit, rows)
                    if not fit.ok:
                        for m in C.METHODS:
                            st[(crit, m)] = "UNDETERMINED"
                        continue
                    est[(vol, L, crit)].append(fit.beta[-1])
                    iv = C.intervals(fit, c, rows, (LEVEL[L],))[LEVEL[L]]
                    for m in C.METHODS:
                        lo, hi = iv[m]
                        s = Q.decide(lo, hi, *C.TOL[kind], minimums_ok=ok_min)
                        st[(crit, m)] = s
                        res[(vol, L, crit, m)][s] += 1
                        res[(vol, L, crit, m)]["width_sum"] += hi - lo
                for m in C.METHODS:
                    for av in ("T2_slope", "T2_slope0"):
                        A = [st[(c_, m)] for c_ in ("T1_bias", "T1_slope", "T2_bias", av)]
                        aS = "FAIL" if "FAIL" in A else "PASS" if all(x == "PASS" for x in A) else "UNDETERMINED"
                        res[(vol, L, "A[" + av + "]", m)][aS] += 1
                        res[(vol, L, "final[" + av + "]", m)][C._final(aS, st[("B_bias", m)])] += 1
    out = {"|".join(map(str, k)): dict(v) for k, v in res.items()}
    summ = {}
    for (vol, L, crit), xs in est.items():
        xs = sorted(xs)
        summ[f"{vol}|{L}|{crit}"] = {"n_windows": len(xs), "median": xs[len(xs) // 2], "min": xs[0], "max": xs[-1]}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"status_counts": out, "estimates": summ}, f, ensure_ascii=False, indent=0)
    for m in ("W_CR1", "W_CR2_BM", "WP_CR1", "ENV_R4"):
        print(f"--- метод {m}")
        for vol in ("FULL", "V300"):
            for L in (12, 24, 36):
                parts = []
                for crit in C.CRITERIA + ("A[T2_slope]", "A[T2_slope0]", "final[T2_slope]", "final[T2_slope0]"):
                    c = res.get((vol, L, crit, m))
                    if not c:
                        continue
                    n = sum(v for k, v in c.items() if k != "width_sum")
                    parts.append(f"{crit}: P{c['PASS'] / n:.0%}/F{c['FAIL'] / n:.0%}" + (f"/C{c['CONDITIONAL'] / n:.0%}" if "CONDITIONAL" in c else ""))
                print(f"{vol:4} {L:2}w  " + "  ".join(parts))


if __name__ == "__main__":
    main()
