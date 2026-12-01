#!/usr/bin/env python3
"""Дослідження (T-025): чи додають щось до Core Engine рівень турніру, особисті зустрічі (H2H) і рейтинг WTA на момент матчу.

Лише хронологія, без витоку: один прохід по історії (той самий CoreCollector, що в build), ознаки кожного матчу — лише з
минулого; H2H оновлюється ПІСЛЯ матчу. Ваги (гребенева регресія, як у build) навчаються лише на матчах до --eval-from,
розподіли тоталів (біни) — теж лише з них. Тест — усі матчі від --eval-from. Нічого не підбирається на тесті:
форма ознак і згладжування H2H задані наперед. Production-модель не змінюється, на диск нічого не пишеться.

Кандидати (усі антисиметричні, як решта ознак: модель без вільного члена):
  h2h   — частка геймів у попередніх зустрічах пари, згладжена до 0.5 (+6 геймів кожній), мінус 0.5;
  lvl   — різниця PSR × [турнір W50+] і різниця PSR × [W10–W15] (база — W25–W40; невідомий рівень = 0);
  rank  — (ln рейтингу слабшої − ln рейтингу сильнішої) / 3, якщо відомі обидва рейтинги, інакше 0.

  python tools/feature_research.py [--eval-from 2025-12-01]

Метрики на тесті: похибка частки геймів (п.п.), log loss P(менше 15.5 / 16.5 / 17.5) з розподілів «схожих матчів» —
усі матчі і пари з розривом (очікувана частка ≥ 0.64); різниця з базовою моделлю ± 95 % (парна). І залишки базової моделі
(факт − прогноз, менше 16.5) за рівнем турніру та наявністю H2H.
"""
import argparse, array, math, os, sys
from collections import defaultdict
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot.config import NO, TENDENCY_K                                                  # noqa: E402
from itfbot.core.distributions import CoreCollector, _cls, _core_fit, core_bins_build, core_dist, core_market   # noqa: E402
from itfbot.core.state import _date_shift                                                 # noqa: E402
from itfbot.data import load_matches                                                      # noqa: E402
from itfbot.ratings import walk                                                           # noqa: E402
from itfbot.util import _ll                                                               # noqa: E402

LINES = (15.5, 16.5, 17.5)
H2H_PRIOR = 6.0                 # геймів кожній гравчині, згладжування H2H (задано наперед, не підбирається)
EXTRA = ["h2h", "lvl_hi", "lvl_lo", "rank"]
GAP = 0.64                      # CORE_MIN_SHARE: «пари з розривом»


def level_group(lvl):
    """'15' -> 'lo', '25' -> 'mid', '60' / '50+H' -> 'hi'; 'S' (свіжі імпорти без рівня) і невідоме -> None."""
    digits = "".join(ch for ch in str(lvl or "").split("+")[0] if ch.isdigit())
    if not digits:
        return None
    v = int(digits)
    return "lo" if v <= 15 else "mid" if v <= 40 else "hi"


class H2H:
    def __init__(self):
        self.g = defaultdict(lambda: [0, 0])       # (a, b) з a < b -> [геймів a, геймів b]

    def share(self, a, b):
        key, flip = ((a, b), False) if a < b else ((b, a), True)
        ga, gb = self.g[key] if key in self.g else (0, 0)
        if flip:
            ga, gb = gb, ga
        return (ga + H2H_PRIOR) / (ga + gb + 2 * H2H_PRIOR) - 0.5, ga + gb

    def add(self, w, l, gw, gl):
        if w < l:
            e = self.g[(w, l)]
            e[0] += gw
            e[1] += gl
        else:
            e = self.g[(l, w)]
            e[0] += gl
            e[1] += gw


def collect(matches, wo, itf_only):
    col = CoreCollector(fit_before=None, wo=wo, itf_only=itf_only)
    h2h = H2H()
    ex, meta = [], []                               # додаткові ознаки рядка; (група рівня, чи була H2H, ранги відомі)

    def hook(m, elo, tot, p_fav):
        if m["tour"] != "W":
            return
        n0, d0 = len(col.Y), col.C.dups
        hs, hg = h2h.share(m["w"], m["l"])
        col.hook(m, elo, tot, p_fav)
        if col.C.dups != d0:
            return                                   # дубль: CoreCollector його пропустив, H2H теж не чіпаємо
        if len(col.Y) > n0:
            fg = col.X[n0 * col.K + 2]               # різниця PSR (ознака 2), з боку переможниці
            lg = level_group(m["lvl"])
            wr, lr = m.get("wr"), m.get("lr")
            rk = (math.log(lr) - math.log(wr)) / 3.0 if wr and lr and wr > 0 and lr > 0 else 0.0
            ex.extend((hs, fg if lg == "hi" else 0.0, fg if lg == "lo" else 0.0, rk))
            meta.append((lg, hg > 0, rk != 0.0))
        if m["gw"] is not None and m["gl"] is not None and not m["ret"]:
            h2h.add(m["w"], m["l"], m["gw"], m["gl"])

    walk(matches, hook, k=TENDENCY_K, scale=1.0)
    return col, ex, meta


def gram(X, Y, D, K, before):
    XtX = [[0.0] * K for _ in range(K)]
    Xty = [0.0] * K
    n = 0
    for i in range(len(Y)):
        if D[i] >= before:
            continue
        x = X[i * K:(i + 1) * K]
        y = Y[i]
        n += 1
        for a in range(K):
            xa = x[a]
            if xa:
                Xty[a] += xa * y
                row = XtX[a]
                for b in range(a, K):
                    row[b] += xa * x[b]
    return XtX, Xty, n


def pm(vals):
    """Середнє і півширина 95 % інтервалу."""
    n = len(vals)
    if n < 2:
        return float("nan"), float("nan")
    mu = sum(vals) / n
    sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / (n - 1))
    return mu, 1.96 * sd / math.sqrt(n)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--eval-from", type=int, default=None, help="РРРРММДД; за замовч. рік до кінця бази")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    wo = []
    matches = load_matches(wo_out=wo)
    dmax = matches[-1]["date"]
    d2 = a.eval_from or _date_shift(dmax, -365)
    itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
    col, ex, meta = collect(matches, wo, itf_only)
    K0, E = col.K, len(EXTRA)
    K = K0 + E
    n = len(col.Y)
    X = array.array("d", bytes(8 * n * K))
    for i in range(n):
        X[i * K:i * K + K0] = array.array("d", col.X[i * K0:(i + 1) * K0])
        X[i * K + K0:(i + 1) * K] = array.array("d", ex[i * E:(i + 1) * E])
    XtX, Xty, nfit = gram(X, col.Y, col.D, K, d2)
    base = list(range(K0))
    variants = [("базова (16 ознак)", base), ("+ H2H", base + [K0]), ("+ рівень турніру", base + [K0 + 1, K0 + 2]),
                ("+ рейтинг WTA", base + [K0 + 3]), ("+ усі три", base + [K0, K0 + 1, K0 + 2, K0 + 3])]
    W = {}
    for nm, idx in variants:
        w = _core_fit(XtX, Xty, idx)                 # уже вектор довжини K: нулі поза idx
        if w is None:
            sys.exit(f"Не вдалося навчити варіант «{nm}»")
        W[nm] = w
    test = [i for i in range(n) if col.D[i] >= d2]
    print(f"Дослідження ознак (T-025){' — лише ITF' if itf_only else ''}. Рядків {n}; навчання до {d2}: {nfit}; тест від {d2}: {len(test)}")
    cov = defaultdict(int)
    for i in test:
        lg, hh, rk = meta[i]
        cov["рівень відомий"] += lg is not None
        cov["була H2H"] += hh
        cov["обидва рейтинги"] += rk
    print("Покриття ознак на тесті: " + ", ".join(f"{k} {100 * v / len(test):.0f} %" for k, v in cov.items()))
    trn = [i for i in range(n) if col.D[i] < d2]
    covt = defaultdict(int)
    for i in trn:
        covt["обидва рейтинги"] += meta[i][2]
        covt["була H2H"] += meta[i][1]
    print("Покриття на навчанні: " + ", ".join(f"{k} {100 * v / len(trn):.0f} %" for k, v in covt.items()))
    print("Ваги нових ознак: " + "; ".join(f"{nm}: " + ", ".join(f"{EXTRA[j - K0]} {W[nm][j]:+.3f}" for j in range(K0, K) if W[nm][j])
                                         for nm, _ in variants[1:]))

    def share(w, i):
        x = X[i * K:(i + 1) * K]
        return min(max(0.5 + sum(wk * xk for wk, xk in zip(w, x)), 0.03), 0.97)

    print("\n1) Похибка прогнозу частки геймів на тесті (RMSE, п.п.; менше = краще), різниця квадратів похибки з базовою:")
    se0 = [(share(W[variants[0][0]], i) - 0.5 - col.Y[i]) ** 2 for i in test]
    for nm, _ in variants:
        se = [(share(W[nm], i) - 0.5 - col.Y[i]) ** 2 for i in test]
        mu, hw = pm([s - s0 for s, s0 in zip(se, se0)])
        print(f"   {nm:<20} {100 * math.sqrt(sum(se) / len(se)):.3f}" + ("" if nm == variants[0][0] else f"   Δ {1e4 * mu:+.3f} ± {1e4 * hw:.3f} (×1e-4)"))

    colv = SimpleNamespace(K=K, X=X, Y=col.Y, O=col.O, D=col.D)
    LL = {}
    U = {}
    for nm, _ in variants:
        bins = core_bins_build(colv, W[nm], hi=d2)
        cache = {}
        rows = {}
        for i in test:
            s = share(W[nm], i)
            o = i * NO
            fav_w = s >= 0.5
            u = s if fav_w else 1.0 - s
            na, nb = col.O[o + 5], col.O[o + 6]
            c = _cls(*((na, nb) if fav_w else (nb, na)))
            key = (int(u * 200 + 0.5), c)
            if key not in cache:
                d = core_dist(bins, key[0] / 200.0, c)
                cache[key] = core_market(d)["pu"] if d else None
            pu = cache[key]
            if pu is not None:
                rows[i] = pu
                U.setdefault(nm, {})[i] = u
        LL[nm] = rows
    common = [i for i in test if all(i in LL[nm] for nm, _ in variants)]
    b0 = variants[0][0]
    for title, sub in (("усі матчі тесту", common), (f"пари з розривом (базова частка ≥ {GAP})", [i for i in common if U[b0][i] >= GAP])):
        print(f"\n2) Log loss P(менше L) на тесті, {title}, n = {len(sub)} (0.6931 = монетка; Δ < 0 — краще за базову):")
        if len(sub) < 30:
            print("   замало матчів")
            continue
        for L in LINES:
            l0 = [_ll(LL[b0][i][L], 1 if col.O[i * NO] < L else 0) for i in sub]
            parts = [f"базова {sum(l0) / len(l0):.4f}"]
            for nm, _ in variants[1:]:
                li = [_ll(LL[nm][i][L], 1 if col.O[i * NO] < L else 0) for i in sub]
                mu, hw = pm([x - y for x, y in zip(li, l0)])
                parts.append(f"{nm} Δ {1e3 * mu:+.2f}±{1e3 * hw:.2f}")
            print(f"   менше {L:g}: " + " | ".join(parts) + "  (Δ ×1e-3)")
    print("\n3) Залишки базової моделі на тесті (менше 16.5): факт − прогноз, п.п. ± 95 %. Якщо групи різні — ознака несе сигнал понад модель.")
    for title, sub in (("усі", common), (f"з розривом ≥ {GAP}", [i for i in common if U[b0][i] >= GAP])):
        print(f"   {title}:")
        groups = defaultdict(list)
        for i in sub:
            lg, hh, rk = meta[i]
            r = (1 if col.O[i * NO] < 16.5 else 0) - LL[b0][i][16.5]
            groups["рівень " + {"lo": "W10–W15", "mid": "W25–W40", "hi": "W50+", None: "невідомий"}[lg]].append(r)
            groups["H2H була" if hh else "H2H не було"].append(r)
            groups["рейтинги відомі" if rk else "рейтингу немає"].append(r)
        for k in sorted(groups):
            mu, hw = pm(groups[k])
            print(f"     {k:<18} n={len(groups[k]):>6}  {100 * mu:+.1f} ± {100 * hw:.1f}")


if __name__ == "__main__":
    main()
