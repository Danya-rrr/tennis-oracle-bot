#!/usr/bin/env python3
"""Дослідження перекалібрування P(менше) на справжніх кефах ITF (вхід — dump.csv з `tools/odds_backtest.py --dump`).

Хронологічно: підбір параметрів лише на відрізку TUNE (зрізи 2026-01-01, 2026-04-01 → матчі 01–06.2026), перевірка на TEST
(зрізи 2026-07-01, 2026-10-01 → 07–11.2026). Варіанти ймовірності:
  MODEL  — модель бота як є;
  MARKET — ринкова ймовірність без маржі (пропорційний де-віг «менше/більше» відкриття контори; Superbet, далі eFortuna, Betclic);
  CAL    — logit p' = a + b·logit(p_model), підібрано на TUNE;
  BLEND  — logit p' = a + b·logit(p_model) + c·logit(p_market), підібрано на TUNE.
Для кожного: Brier і log loss на TEST (усі пари з кефами й лише кандидати), і правило ставки бота з цією ймовірністю:
кандидат (вердикт «КАНДИДАТ…»), очікуваний результат ≥ 10 % і песимістично ≥ 0 (песимістична = p'·pl/p), одна ставка на матч
(найбільший очікуваний результат), ціна — відкриття Superbet (момент рішення), податок 12 %, розрахунок за фактом.
Лише stdlib, нічого не пише, крім --out. Це дослідження: модель бота не змінюється.

  python tools/calib_research.py ШЛЯХ/dump.csv [--out ЗВІТ.md]
"""
import argparse, csv, math, sys

TUNE = ("2026-01-01", "2026-04-01")
TEST = ("2026-07-01", "2026-10-01")
BOOKS = ("superbet.pl", "efortuna.pl", "betclic.pl")
TAX, EDGE = 0.12, 0.10
EPS = 1e-4


def lg(p):
    p = min(max(p, EPS), 1 - EPS)
    return math.log(p / (1 - p))


def sg(z):
    return 1.0 / (1.0 + math.exp(-z))


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r["p"], r["pl"], r["line"], r["under"] = float(r["p"]), float(r["pl"]), float(r["line"]), int(r["under"])
            r["cand"] = r["verdict"].startswith("КАНДИДАТ")
            r["pm"], r["sb_open"] = None, fnum(r.get("superbet.pl_open_under"))
            for b in BOOKS:                                   # ринок: перша контора з обома боками відкриття
                u, o = fnum(r.get(f"{b}_open_under")), fnum(r.get(f"{b}_open_over"))
                if u and o and u > 1 and o > 1:
                    r["pm"] = (1 / u) / (1 / u + 1 / o)
                    break
            rows.append(r)
    return rows


def fit_logit(X, y, iters=50, ridge=1e-6):
    """Ньютон для логістичної регресії; X — рядки ознак (з одиницею). -> коефіцієнти."""
    k = len(X[0])
    w = [0.0] * k
    for _ in range(iters):
        g, H = [0.0] * k, [[ridge if i == j else 0.0 for j in range(k)] for i in range(k)]
        for x, t in zip(X, y):
            p = sg(sum(wi * xi for wi, xi in zip(w, x)))
            for i in range(k):
                g[i] += (t - p) * x[i]
                for j in range(k):
                    H[i][j] += p * (1 - p) * x[i] * x[j]
        step = solve(H, g)
        w = [wi + si for wi, si in zip(w, step)]
        if max(abs(s) for s in step) < 1e-9:
            break
    return w


def solve(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[piv] = M[piv], M[c]
        for r in range(n):
            if r != c and M[c][c]:
                f = M[r][c] / M[c][c]
                M[r] = [a - f * bb for a, bb in zip(M[r], M[c])]
    return [M[i][n] / M[i][i] for i in range(n)]


def metrics(ps, ys):
    n = len(ys)
    if not n:
        return None
    br = sum((p - y) ** 2 for p, y in zip(ps, ys)) / n
    ll = -sum(y * math.log(min(max(p, EPS), 1 - EPS)) + (1 - y) * math.log(1 - min(max(p, EPS), 1 - EPS)) for p, y in zip(ps, ys)) / n
    return {"n": n, "mean_p": sum(ps) / n, "rate": sum(ys) / n, "brier": br, "logloss": ll}


def bets(rows, prob):
    """Правило бота з імовірністю prob(r). -> список прибутків (1 од.) і частка виграшів."""
    best = {}
    for r in rows:
        if not r["cand"] or not r["sb_open"]:
            continue
        p = prob(r)
        if p is None:
            continue
        pl = p * (r["pl"] / r["p"]) if r["p"] > 0 else p
        eff = r["sb_open"] * (1 - TAX)
        e, el = p * eff - 1, pl * eff - 1
        if e >= EDGE and el >= 0 and (r["match"] not in best or e > best[r["match"]][0]):
            best[r["match"]] = (e, eff - 1 if r["under"] else -1.0, p)
    pr = [v[1] for v in best.values()]
    n = len(pr)
    if not n:
        return {"bets": 0}
    m = sum(pr) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in pr) / (n - 1)) if n > 1 else float("nan")
    return {"bets": n, "hit": sum(1 for x in pr if x > 0) / n, "roi": m, "se": sd / math.sqrt(n), "p_avg": sum(v[2] for v in best.values()) / n}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    rows = [r for r in load(a.dump) if r["pm"] is not None]
    tune = [r for r in rows if r["cut"] in TUNE]
    test = [r for r in rows if r["cut"] in TEST]
    w_cal = fit_logit([[1.0, lg(r["p"])] for r in tune if r["cand"]], [r["under"] for r in tune if r["cand"]])
    w_bl = fit_logit([[1.0, lg(r["p"]), lg(r["pm"])] for r in tune if r["cand"]], [r["under"] for r in tune if r["cand"]])
    V = {"MODEL": lambda r: r["p"], "MARKET": lambda r: r["pm"],
         "CAL": lambda r: sg(w_cal[0] + w_cal[1] * lg(r["p"])),
         "BLEND": lambda r: sg(w_bl[0] + w_bl[1] * lg(r["p"]) + w_bl[2] * lg(r["pm"]))}
    L = [f"# Перекалібрування P(менше) на справжніх кефах ITF", "",
         f"Рядків «матч × лінія» з ринковою ймовірністю: {len(rows)} (TUNE {len(tune)}, TEST {len(test)}); кандидатів: TUNE "
         f"{sum(r['cand'] for r in tune)}, TEST {sum(r['cand'] for r in test)}.",
         f"Підібрано на TUNE (лише кандидати): CAL a={w_cal[0]:+.3f}, b={w_cal[1]:.3f}; BLEND a={w_bl[0]:+.3f}, b_model={w_bl[1]:.3f}, "
         f"c_market={w_bl[2]:.3f}.", ""]
    for name, part in (("TEST, кандидати", [r for r in test if r["cand"]]), ("TEST, усі пари", test), ("TUNE, кандидати", [r for r in tune if r["cand"]])):
        L += [f"## Калібровка — {name}", "| Варіант | n | сер. P | факт | Brier | log loss |", "|---|---|---|---|---|---|"]
        for k, f in V.items():
            m = metrics([f(r) for r in part], [r["under"] for r in part])
            if m:
                L.append(f"| {k} | {m['n']} | {m['mean_p']:.1%} | {m['rate']:.1%} | {m['brier']:.4f} | {m['logloss']:.4f} |")
        L.append("")
    L += ["## Правило ставки з кожною ймовірністю (Superbet, відкриття, податок 12 %)", "| Варіант | Відрізок | Ставок | P сер. | Виграно | ROI ± SE |", "|---|---|---|---|---|---|"]
    for k, f in V.items():
        for seg, part in (("TUNE", tune), ("TEST", test)):
            b = bets(part, f)
            if b["bets"]:
                L.append(f"| {k} | {seg} | {b['bets']} | {b['p_avg']:.1%} | {b['hit']:.1%} | {100 * b['roi']:+.1f}% ± {100 * b['se']:.1f}% |")
            else:
                L.append(f"| {k} | {seg} | 0 | | | |")
    L += ["", "MARKET за правилом майже не ставить за побудовою: ринкова ймовірність не дає +10 % проти власного кефа з маржею й податком.",
          "Висновок робиться лише за TEST; TUNE показано для порівняння (на ньому підбирались CAL і BLEND)."]
    txt = "\n".join(L)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
