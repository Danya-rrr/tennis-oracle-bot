#!/usr/bin/env python3
"""H-COLLAPSE test at set level (T-030). Pre-registration: reports/03_collapse_prereg.md.

Question: after a lopsided first set (favourite won 6-0/6-1/6-2), is the second set shorter than an
independent-games model predicts? Data has set scores only, so the test is P(set-2 score | set-1 score, strength).

Models of the set-2 score (14 outcomes, favourite's side):
  M0  independent games, p = u (pre-match expected game share; what calibration.live_needs assumes)
  M1  independent games given match strength: p ~ Beta(k*u, k*(1-u)), posterior after set-1 games (null model)
  M3  M1 with the favourite's set-2 game probability shifted by delta on the logit scale after a G1 first set
  M2  empirical frequencies of the set-2 score by (set-1 score, strength bin) on discovery, +0.5 smoothing

No look-ahead: strength weights are fitted on matches before --train-before; k and delta on discovery only;
everything is reported on the confirmation period.

Run:  python tools/collapse_research.py [--out reports/03_collapse_results.json] [--rows-cache FILE]
"""
import argparse, datetime, glob, hashlib, json, math, os, random, subprocess, sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from itfbot.config import DATA_DIR, NO                                            # noqa: E402
from itfbot.core.distributions import CoreCollector, _cls, _core_fit             # noqa: E402
from itfbot.data import load_matches                                             # noqa: E402
from itfbot.dominance import _set_dist                                           # noqa: E402
from itfbot.ratings import walk                                                  # noqa: E402

SEED = 20261204
N_BOOT = 2000
GRID_N = 120
KAPPA_GRID = (4, 6, 8, 11, 15, 20, 27, 36, 48, 64, 85, 115, 150, 200, 300)
DELTA_GRID = tuple(round(-1.0 + 0.05 * i, 2) for i in range(51))           # -1.00 .. 1.50
G1 = ((6, 0), (6, 1), (6, 2))
BINS = ((0.56, 0.64), (0.64, 0.70), (0.70, 1.01))
PRIMARY_U = 0.64
OUTCOMES = ((6, 0), (6, 1), (6, 2), (6, 3), (6, 4), (7, 5), (7, 6),
            (0, 6), (1, 6), (2, 6), (3, 6), (4, 6), (5, 7), (6, 7))
OIDX = {o: i for i, o in enumerate(OUTCOMES)}
GAMES = [a + b for a, b in OUTCOMES]


# ---------- data ----------
def valid_set(a, b):
    """Regular set score (tiebreak = one game): 6-0..6-4, 7-5, 7-6 either way."""
    hi, lo = max(a, b), min(a, b)
    return (hi == 6 and lo <= 4) or (hi == 7 and lo in (5, 6))


def extract(train_before):
    """[(date, u, qual, a1, b1, a2, b2)] from the favourite's side; favourite known (data class 0/1)."""
    wo = []
    matches = load_matches(wo_out=wo)
    itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
    col = CoreCollector(fit_before=train_before, wo=wo, itf_only=itf_only)
    walk(matches, col.hook)
    col.flush()
    K = col.K
    w = _core_fit(col.XtX, col.Xty, list(range(K)))
    if w is None or col.nfit < 3000:
        sys.exit("too few matches before --train-before")
    rows = []
    for i in range(len(col.D)):
        o = col.O[i * NO:(i + 1) * NO]
        if not o[8]:                                     # ITF only
            continue
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(w, col.X[i * K:(i + 1) * K])), 0.03), 0.97)
        fw = s >= 0.5                                    # model favourite won the match
        u = s if fw else 1.0 - s
        na, nb = o[5], o[6]
        if (_cls(na, nb) if fw else _cls(nb, na)) == 2:
            continue
        w1, l1 = o[3], o[4]
        w2, l2 = col.Q[3 * i + 1], col.Q[3 * i + 2]
        a1, b1, a2, b2 = (w1, l1, w2, l2) if fw else (l1, w1, l2, w2)
        if not (valid_set(a1, b1) and valid_set(a2, b2)):
            continue
        rows.append((col.D[i], round(u, 4), 1 if o[7] == 0 else 0, a1, b1, a2, b2))
    return rows, col.nfit


# ---------- independent-games set model ----------
def set_probs(p):
    """Probabilities of the 14 set scores (favourite's side) when the favourite wins each game with p."""
    out = [0.0] * len(OUTCOMES)
    for (t, fav_won), pr in _set_dist(p, 0, 0).items():
        lo = t - 7 if t >= 12 else t - 6
        hi = 7 if t >= 12 else 6
        out[OIDX[(hi, lo) if fav_won else (lo, hi)]] += pr
    return out


_PG = [(k + 0.5) / GRID_N for k in range(GRID_N)]
_SP = {}


def sp_shift(k, delta):
    key = (k, delta)
    v = _SP.get(key)
    if v is None:
        p = _PG[k]
        if delta:
            z = math.log(p / (1 - p)) + delta
            p = 1.0 / (1.0 + math.exp(-z))
        v = _SP[key] = set_probs(p)
    return v


_W = {}


def beta_w(al, be):
    key = (round(al, 3), round(be, 3))
    v = _W.get(key)
    if v is None:
        lw = [(al - 1) * math.log(p) + (be - 1) * math.log(1 - p) for p in _PG]
        mx = max(lw)
        e = [math.exp(x - mx) for x in lw]
        s = sum(e)
        v = _W[key] = [x / s for x in e]
    return v


_M = {}


def m1(u, a, b, kappa, delta=0.0):
    """Set-2 score distribution under M1 (delta=0) or M3, given set-1 games a:b (favourite:underdog)."""
    ur = round(u * 200) / 200
    key = (ur, a, b, kappa, delta)
    v = _M.get(key)
    if v is None:
        wts = beta_w(kappa * ur + a, kappa * (1 - ur) + b)
        v = [0.0] * len(OUTCOMES)
        for k, wk in enumerate(wts):
            if wk < 1e-12:
                continue
            sp = sp_shift(k, delta)
            for j in range(len(OUTCOMES)):
                v[j] += wk * sp[j]
        _M[key] = v
    return v


_M0 = {}


def m0(u):
    ur = round(u * 200) / 200
    v = _M0.get(ur)
    if v is None:
        v = _M0[ur] = set_probs(ur)
    return v


def ll(dist, o):
    return -math.log(max(dist[OIDX[o]], 1e-9))


def mean_games(dist):
    return sum(p * g for p, g in zip(dist, GAMES))


def bin_of(u):
    for j, (lo, hi) in enumerate(BINS):
        if lo <= u < hi:
            return j
    return None


# ---------- bootstrap by week clusters ----------
def week(d):
    return datetime.date(d // 10000, (d // 100) % 100, d % 100).toordinal() // 7


def boot_mean(items, rng, n=N_BOOT):
    """items: [(cluster, value)] -> (mean, lo95, hi95, one-sided p for mean >= 0)."""
    cl = defaultdict(lambda: [0.0, 0])
    for c, v in items:
        cl[c][0] += v
        cl[c][1] += 1
    keys = list(cl)
    if not keys:
        return None
    tot_s = sum(cl[k][0] for k in keys)
    tot_n = sum(cl[k][1] for k in keys)
    stats = []
    for _ in range(n):
        s = m = 0
        for _k in range(len(keys)):
            c = cl[keys[rng.randrange(len(keys))]]
            s += c[0]
            m += c[1]
        stats.append(s / m)
    stats.sort()
    p_ge0 = (sum(1 for x in stats if x >= 0) + 1) / (n + 1)
    return tot_s / tot_n, stats[int(0.025 * n)], stats[int(0.975 * n) - 1], p_ge0


def boot_diff(items, rng, n=N_BOOT):
    """items: [(cluster, group 0/1, value)] -> mean(group 0) - mean(group 1) with CI and one-sided p for diff >= 0."""
    cl = defaultdict(lambda: [0.0, 0, 0.0, 0])
    for c, g, v in items:
        cl[c][2 * g] += v
        cl[c][2 * g + 1] += 1
    keys = list(cl)
    agg = [sum(cl[k][i] for k in keys) for i in range(4)]
    if not agg[1] or not agg[3]:
        return None
    stats = []
    for _ in range(n):
        s = [0.0, 0, 0.0, 0]
        for _k in range(len(keys)):
            c = cl[keys[rng.randrange(len(keys))]]
            for i in range(4):
                s[i] += c[i]
        if s[1] and s[3]:
            stats.append(s[0] / s[1] - s[2] / s[3])
    stats.sort()
    m = len(stats)
    p_ge0 = (sum(1 for x in stats if x >= 0) + 1) / (m + 1)
    return agg[0] / agg[1] - agg[2] / agg[3], stats[int(0.025 * m)], stats[int(0.975 * m) - 1], p_ge0, agg[1], agg[3]


def bh(pvals, q=0.05):
    """Benjamini-Hochberg: list of booleans (rejected)."""
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    m = len(pvals)
    k_max = 0
    for r, i in enumerate(order, 1):
        if pvals[i] <= q * r / m:
            k_max = r
    rej = [False] * m
    for r, i in enumerate(order, 1):
        rej[i] = r <= k_max
    return rej


# ---------- provenance ----------
def git_sha():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def data_fingerprint():
    h = hashlib.sha256()
    files = sorted(glob.glob(os.path.join(DATA_DIR, "wta*.csv")))
    for p in files:
        h.update(os.path.basename(p).encode())
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return {"files": len(files), "sha256": h.hexdigest()}


# ---------- analysis ----------
def fit_kappa(disc):
    best = None
    for kp in KAPPA_GRID:
        s = sum(ll(m1(u, a1, b1, kp), (a2, b2)) for _d, u, _q, a1, b1, a2, b2 in disc)
        if best is None or s < best[1]:
            best = (kp, s)
    return best[0]


def fit_delta(rows, kappa):
    best = None
    for dl in DELTA_GRID:
        s = sum(ll(m1(u, a1, b1, kappa, dl), (a2, b2)) for _d, u, _q, a1, b1, a2, b2 in rows)
        if best is None or s < best[1]:
            best = (dl, s)
    return best[0]


def analyse(rows, a):
    rng = random.Random(SEED)
    disc = [r for r in rows if a.disc_from <= r[0] < a.conf_from]
    conf = [r for r in rows if r[0] >= a.conf_from]
    res = {"n_discovery": len(disc), "n_confirmation": len(conf)}

    kappa = fit_kappa(disc)
    res["kappa"] = kappa
    deltas = {}
    for j in range(len(BINS)):
        sub = [r for r in disc if (r[3], r[4]) in G1 and bin_of(r[1]) == j]
        deltas[j] = fit_delta(sub, kappa) if len(sub) >= 200 else 0.0
    res["delta_by_bin"] = {f"{BINS[j][0]:.2f}-{min(BINS[j][1], 1.0):.2f}": deltas[j] for j in deltas}

    emp = defaultdict(lambda: [0.5] * len(OUTCOMES))           # M2 counts, +0.5 smoothing
    for _d, u, _q, a1, b1, a2, b2 in disc:
        j = bin_of(u)
        if j is not None:
            emp[(a1, b1, j)][OIDX[(a2, b2)]] += 1

    def m2(u, a1, b1):
        c = emp[(a1, b1, bin_of(u))]
        s = sum(c)
        return [x / s for x in c]

    def m3(u, a1, b1):
        j = bin_of(u)
        dl = deltas.get(j, 0.0) if (a1, b1) in G1 and j is not None else 0.0
        return m1(u, a1, b1, kappa, dl)

    # primary P1 and the BH family
    def stat_items(sel):
        return [(week(d), (a2 + b2) - mean_games(m1(u, a1, b1, kappa))) for d, u, q, a1, b1, a2, b2 in sel]

    prim = [r for r in conf if (r[3], r[4]) in G1 and r[1] >= PRIMARY_U]
    p1 = boot_mean(stat_items(prim), rng)
    lld = boot_mean([(week(d), ll(m3(u, a1, b1), (a2, b2)) - ll(m1(u, a1, b1, kappa), (a2, b2)))
                     for d, u, q, a1, b1, a2, b2 in prim], rng)
    res["P1"] = {"n": len(prim), "mean_actual_minus_M1_games": p1[0], "ci95": [p1[1], p1[2]], "p_one_sided": p1[3],
                 "ll_M3_minus_M1": lld[0], "ll_ci95": [lld[1], lld[2]]}
    res["verdict"] = "confirmed" if (p1[2] < 0 and lld[2] < 0) else "rejected" if p1[2] >= 0 else "inconclusive"

    fam, pv = [], []
    for s1 in G1:
        for j in range(len(BINS)):
            sel = [r for r in conf if (r[3], r[4]) == s1 and bin_of(r[1]) == j]
            b = boot_mean(stat_items(sel), rng) if sel else None
            fam.append({"set1": f"{s1[0]}-{s1[1]}", "bin": j, "n": len(sel),
                        "mean": b and b[0], "ci95": b and [b[1], b[2]], "p": b[3] if b else 1.0})
            pv.append(b[3] if b else 1.0)
    for f, r_ in zip(fam, bh(pv)):
        f["bh_reject"] = r_
    res["family"] = fam

    # model comparison on confirmation (all known-favourite matches, and G1 with u >= 0.64)
    def lls(sel):
        n = len(sel) or 1
        return {name: sum(ll(fn(u, a1, b1), (a2, b2)) for _d, u, _q, a1, b1, a2, b2 in sel) / n
                for name, fn in (("M0", lambda u, a1, b1: m0(u)), ("M1", lambda u, a1, b1: m1(u, a1, b1, kappa)),
                                 ("M3", m3), ("M2", m2))}
    res["logloss_conf_all"] = lls([r for r in conf if bin_of(r[1]) is not None])
    res["logloss_conf_primary"] = lls(prim)

    # mean set-2 games and P(fav wins set 2 losing <= 2 games) in the primary group
    def p_short(dist):
        return dist[OIDX[(6, 0)]] + dist[OIDX[(6, 1)]] + dist[OIDX[(6, 2)]]
    n = len(prim) or 1
    res["primary_detail"] = {
        "set2_games": {"actual": sum(a2 + b2 for *_x, a2, b2 in prim) / n,
                       "M0": sum(mean_games(m0(u)) for _d, u, *_x in prim) / n,
                       "M1": sum(mean_games(m1(u, a1, b1, kappa)) for _d, u, _q, a1, b1, _a2, _b2 in prim) / n,
                       "M3": sum(mean_games(m3(u, a1, b1)) for _d, u, _q, a1, b1, _a2, _b2 in prim) / n},
        "p_fav_set2_le2": {"actual": sum(1 for *_x, a2, b2 in prim if a2 == 6 and b2 <= 2) / n,
                           "M0": sum(p_short(m0(u)) for _d, u, *_x in prim) / n,
                           "M1": sum(p_short(m1(u, a1, b1, kappa)) for _d, u, _q, a1, b1, _a2, _b2 in prim) / n,
                           "M3": sum(p_short(m3(u, a1, b1)) for _d, u, _q, a1, b1, _a2, _b2 in prim) / n}}
    by_state = {}
    for s1 in G1:
        sel = [r for r in prim if (r[3], r[4]) == s1]
        k = len(sel) or 1
        by_state[f"{s1[0]}-{s1[1]}"] = {
            "n": len(sel), "actual_games": sum(r[5] + r[6] for r in sel) / k,
            "M0_games": sum(mean_games(m0(r[1])) for r in sel) / k,
            "M1_games": sum(mean_games(m1(r[1], r[3], r[4], kappa)) for r in sel) / k,
            "actual_p_le2": sum(1 for r in sel if r[5] == 6 and r[6] <= 2) / k,
            "M0_p_le2": sum(p_short(m0(r[1])) for r in sel) / k,
            "M1_p_le2": sum(p_short(m1(r[1], r[3], r[4], kappa)) for r in sel) / k}
    res["primary_by_state"] = by_state

    # E1: exchangeability of set-1 and set-2 scores (model-free)
    e1 = []
    for s in G1:
        for j in range(len(BINS)):
            items = [(week(d), 0, a2 + b2) for d, u, q, a1, b1, a2, b2 in conf if (a1, b1) == s and bin_of(u) == j]
            items += [(week(d), 1, a1 + b1) for d, u, q, a1, b1, a2, b2 in conf if (a2, b2) == s and bin_of(u) == j]
            b = boot_diff(items, rng)
            if b:
                e1.append({"s": f"{s[0]}-{s[1]}", "bin": j, "set2_given_set1_minus_set1_given_set2": b[0],
                           "ci95": [b[1], b[2]], "p_one_sided": b[3], "n_set1_eq_s": b[4], "n_set2_eq_s": b[5]})
    res["E1_exchangeability"] = e1

    # randomized PIT of set-2 games under M1, primary group (deciles)
    pit = [0] * 10
    for _d, u, _q, a1, b1, a2, b2 in prim:
        dist = m1(u, a1, b1, kappa)
        g = a2 + b2
        below = sum(p for p, gg in zip(dist, GAMES) if gg < g)
        at = sum(p for p, gg in zip(dist, GAMES) if gg == g)
        v = below + rng.random() * at
        pit[min(int(v * 10), 9)] += 1
    res["pit_deciles_M1_primary"] = pit

    # shape check: set-1 games, actual vs prior M1 (no conditioning)
    def shape(sel):
        k = len(sel) or 1
        return {"n": len(sel), "actual": sum(r[3] + r[4] for r in sel) / k,
                "M1_prior": sum(mean_games(m1(r[1], 0, 0, kappa)) for r in sel) / k,
                "M0": sum(mean_games(m0(r[1])) for r in sel) / k}
    res["shape_set1"] = {f"bin{j}": shape([r for r in conf if bin_of(r[1]) == j]) for j in range(len(BINS))}

    # slices: qualifying vs main draw, primary statistic
    res["slices"] = {}
    for name, qv in (("qualifying", 1), ("main_draw", 0)):
        sel = [r for r in prim if r[2] == qv]
        b = boot_mean(stat_items(sel), rng) if sel else None
        res["slices"][name] = {"n": len(sel), "mean": b and b[0], "ci95": b and [b[1], b[2]]}
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--train-before", type=int, default=20230101)
    ap.add_argument("--disc-from", type=int, default=20150101)
    ap.add_argument("--conf-from", type=int, default=20230101)
    ap.add_argument("--rows-cache", help="JSON file to store/reuse extracted rows (skip the slow walk)")
    ap.add_argument("--out", help="write results JSON here")
    a = ap.parse_args()
    if a.rows_cache and os.path.exists(a.rows_cache):
        with open(a.rows_cache, encoding="utf-8") as f:
            cached = json.load(f)
        rows, nfit = [tuple(r) for r in cached["rows"]], cached["nfit"]
    else:
        rows, nfit = extract(a.train_before)
        if a.rows_cache:
            with open(a.rows_cache, "w", encoding="utf-8") as f:
                json.dump({"rows": rows, "nfit": nfit}, f)
    res = analyse(rows, a)
    res["meta"] = {"git_sha": git_sha(), "data": data_fingerprint(), "seed": SEED, "n_boot": N_BOOT, "grid_n": GRID_N,
                   "train_before": a.train_before, "disc_from": a.disc_from, "conf_from": a.conf_from,
                   "nfit_strength": nfit, "rows_total": len(rows), "prereg": "reports/03_collapse_prereg.md",
                   "max_date": max(r[0] for r in rows) if rows else None}
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
