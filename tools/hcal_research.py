#!/usr/bin/env python3
"""H-CAL test (T-030): is the raw model P(total under L) biased in big-gap matches, by cold start and qualifying?
Pre-registration: reports/02_hcal_prereg.md. Two-sided; walk-forward folds (train before Jan 1 of year Y, test year Y).

Run:  python tools/hcal_research.py [--years 2024,2025,2026] [--out reports/02_hcal_results.json] [--rows-cache FILE]
"""
import argparse, json, os, random, sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from itfbot.config import NO                                                            # noqa: E402
from itfbot.core.distributions import CoreCollector, _cls, _core_fit, _mkt_p, core_bins_build, core_dist   # noqa: E402
from itfbot.data import load_matches                                                    # noqa: E402
from itfbot.ratings import walk                                                         # noqa: E402
from collapse_research import BINS, SEED, bh, bin_of, boot_mean, data_fingerprint, git_sha, week   # noqa: E402

LINES = (14.5, 15.5, 16.5, 17.5)
BIG_U = 0.64


def fold_rows(matches, wo, itf_only, year):
    """[(date, u, cls, qual, n_dog, total, [p(L) for L in LINES])] for matches of `year`, model trained before Jan 1."""
    cut, end = year * 10000 + 101, (year + 1) * 10000 + 101
    col = CoreCollector(fit_before=cut, wo=wo, itf_only=itf_only)
    walk(matches, col.hook)
    K = col.K
    w = _core_fit(col.XtX, col.Xty, list(range(K)))
    if w is None or col.nfit < 3000:
        sys.exit(f"too few matches before {cut}")
    bins = core_bins_build(col, w, hi=cut)
    cache, out = {}, []
    for i in range(len(col.D)):
        d = col.D[i]
        if d < cut or d >= end:
            continue
        o = col.O[i * NO:(i + 1) * NO]
        if not o[8]:
            continue
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(w, col.X[i * K:(i + 1) * K])), 0.03), 0.97)
        fav_w = s >= 0.5
        u = s if fav_w else 1.0 - s
        nf, nd = (o[5], o[6]) if fav_w else (o[6], o[5])
        c = _cls(nf, nd)
        key = (int(u * 200 + 0.5), c)
        if key not in cache:
            dd = core_dist(bins, key[0] / 200.0, c)
            cache[key] = None if dd is None else [_mkt_p(dd, "U", L) for L in LINES]
        ps = cache[key]
        if ps is None:
            continue
        out.append((d, round(u, 4), c, 1 if o[7] == 0 else 0, nd, o[0], ps))
    return out, col.nfit


def items(rows, sel_line=None):
    """[(week, pred - fact)] in percentage points over (match x line) pairs."""
    it = []
    for d, u, c, q, nd, tot, ps in rows:
        for L, p in zip(LINES, ps):
            if sel_line is None or L == sel_line:
                it.append((week(d), 100.0 * (p - (1.0 if tot < L else 0.0))))
    return it


def two_sided(b):
    """boot_mean result -> two-sided p from the one-sided P(mean >= 0)."""
    return min(1.0, 2 * min(b[3], 1 - b[3] + 1.0 / (2000 + 1)))


def summarize(rows, rng):
    b = boot_mean(items(rows), rng) if rows else None
    return {"n_matches": len(rows), "mean_pp": b and b[0], "ci95_pp": b and [b[1], b[2]]}


def analyse(rows):
    rng = random.Random(SEED)
    res = {}
    known = [r for r in rows if r[2] in (0, 1)]
    prim = [r for r in known if r[1] >= BIG_U]
    b = boot_mean(items(prim), rng)
    res["P1"] = {"n_matches": len(prim), "mean_pred_minus_fact_pp": b[0], "ci95_pp": [b[1], b[2]], "p_two_sided": two_sided(b)}
    res["verdict"] = ("model_understates (task H-CAL confirmed)" if b[2] < 0
                      else "model_overstates (task H-CAL rejected, opposite bias)" if b[1] > 0 else "no_bias_detected")

    fam, pv = [], []
    for L in LINES:
        for j in range(len(BINS)):
            for c in (0, 1):
                for q in (1, 0):
                    sel = [r for r in known if bin_of(r[1]) == j and r[2] == c and r[3] == q]
                    bb = boot_mean(items(sel, L), rng) if len(sel) >= 30 else None
                    fam.append({"line": L, "bin": j, "cls": c, "qual": q, "n": len(sel),
                                "mean_pp": bb and bb[0], "ci95_pp": bb and [bb[1], bb[2]], "p": two_sided(bb) if bb else 1.0})
                    pv.append(fam[-1]["p"])
    for f, r_ in zip(fam, bh(pv)):
        f["bh_reject"] = r_
    res["family"] = fam
    res["family_rejected"] = sum(f["bh_reject"] for f in fam)

    years = sorted({r[0] // 10000 for r in rows})
    res["by_year_big_gap"] = {str(y): summarize([r for r in prim if r[0] // 10000 == y], rng) for y in years}
    res["by_line_big_gap"] = {str(L): (lambda bb: {"mean_pp": bb[0], "ci95_pp": [bb[1], bb[2]]})(boot_mean(items(prim, L), rng))
                              for L in LINES}
    res["slices_big_gap"] = {
        "cls0_both_known": summarize([r for r in prim if r[2] == 0], rng),
        "cls1_dog_lt10": summarize([r for r in prim if r[2] == 1], rng),
        "dog_debutant_0": summarize([r for r in prim if r[4] == 0], rng),
        "cls2_fav_lt10": summarize([r for r in rows if r[2] == 2 and r[1] >= BIG_U], rng),
        "qualifying": summarize([r for r in prim if r[3] == 1], rng),
        "main_draw": summarize([r for r in prim if r[3] == 0], rng),
    }
    res["by_strength_bin_known"] = {f"{lo:.2f}-{min(hi, 1.0):.2f}": summarize([r for r in known if bin_of(r[1]) == j], rng)
                                    for j, (lo, hi) in enumerate(BINS)}
    # calibration curve, big gap: deciles of predicted probability
    pairs = sorted((p, 1.0 if tot < L else 0.0) for d, u, c, q, nd, tot, ps in prim for L, p in zip(LINES, ps))
    curve = []
    for k in range(10):
        chunk = pairs[k * len(pairs) // 10:(k + 1) * len(pairs) // 10]
        if chunk:
            curve.append({"pred": sum(p for p, _ in chunk) / len(chunk), "fact": sum(y for _, y in chunk) / len(chunk), "n": len(chunk)})
    res["calibration_curve_big_gap"] = curve
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", default="2024,2025,2026")
    ap.add_argument("--rows-cache")
    ap.add_argument("--out")
    a = ap.parse_args()
    years = [int(y) for y in a.years.split(",")]
    if a.rows_cache and os.path.exists(a.rows_cache):
        with open(a.rows_cache, encoding="utf-8") as f:
            cached = json.load(f)
        rows, nfit = [tuple(r) for r in cached["rows"]], cached["nfit"]
    else:
        wo = []
        matches = load_matches(wo_out=wo)
        itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
        rows, nfit = [], {}
        for y in years:
            r, n = fold_rows(matches, wo, itf_only, y)
            rows += r
            nfit[str(y)] = n
        if a.rows_cache:
            with open(a.rows_cache, "w", encoding="utf-8") as f:
                json.dump({"rows": rows, "nfit": nfit}, f)
    res = analyse(rows)
    res["meta"] = {"git_sha": git_sha(), "data": data_fingerprint(), "seed": SEED, "years": years, "nfit_by_fold": nfit,
                   "rows_total": len(rows), "prereg": "reports/02_hcal_prereg.md", "lines": LINES, "raw_model": True}
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
