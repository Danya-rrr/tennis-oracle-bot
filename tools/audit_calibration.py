#!/usr/bin/env python3
"""Аудит якості імовірностей Core Engine на історії: Brier, log loss, калібровка, розрізи, стабільність у часі.

Хронологічно: модель і розподіли навчаються лише на матчах ДО --test-from, оцінюються матчі від --test-from (і до --test-to).
Ознаки матчу — лише з результатів, відомих до його можливого початку (itfbot/known.py).
Порогів і параметрів не підбирає. Історичних кефів ITF у базі немає, тому гроші (ROI, CLV) тут НЕ рахуються:
для кожного ринку показано «беззбитковий кеф» = кеф, нижче якого ставка мінусова при спостережуваній частоті.

Запуск:  python3 tools/audit_calibration.py --test-from 20240101 [--test-to 20250101] [--data-dir DIR]
"""
import argparse, math, os, sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from itfbot.config import CORE_HCP, CORE_LINES, NO         # noqa: E402
from itfbot.core.distributions import _cls, _core_fit, _mkt_p, _mkt_push, core_bins_build, core_dist   # noqa: E402
from itfbot.core import markets as _markets                 # noqa: E402
from itfbot.backtests import load_history                  # noqa: E402
from itfbot.known import EMBARGO, KnownCollector, train_hi, walk   # noqa: E402


class MetaCollector(KnownCollector):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.meta = []

    def hook(self, m, elo, tot, p_fav):
        n = len(self.D)
        super().hook(m, elo, tot, p_fav)
        if len(self.D) > n:
            self.meta.append((m["surface"] or "?", str(m.get("lvl") or "?"), m["rd"]))


def brier(ps, ys):
    return sum((p - y) ** 2 for p, y in zip(ps, ys)) / len(ps)


def logloss(ps, ys):
    return sum(-(y * math.log(min(max(p, 1e-4), 1 - 1e-4)) + (1 - y) * math.log(1 - min(max(p, 1e-4), 1 - 1e-4))) for p, y in zip(ps, ys)) / len(ps)


def summarize(rows, tax):
    """rows: [(p_win, p_push, outcome)] outcome: 1 win, 0 loss, 0.5 push. -> текст."""
    n = len(rows)
    dec = [r for r in rows if r[2] != 0.5]
    if len(dec) < 50:
        return f"n={n} замало"
    ps, ys = [r[0] / max(1 - r[1], 1e-9) for r in dec], [r[2] for r in dec]           # без push: умовна імовірність виграшу
    pm, ym = sum(ps) / len(ps), sum(ys) / len(ys)
    se = math.sqrt(max(ym * (1 - ym), 1e-9) / len(dec))
    base = brier([ym] * len(dec), ys)
    be = 1 / max(ym * (1 - tax), 1e-9)
    return (f"n={n:>6} | прогноз {pm:.1%} факт {ym:.1%} ±{1.96 * se:.1%} | Brier {brier(ps, ys):.4f} (база {base:.4f}, skill {1 - brier(ps, ys) / base:+.1%}) | "
            f"logloss {logloss(ps, ys):.4f} | беззбитковий кеф {be:.2f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test-from", type=int, required=True)
    ap.add_argument("--test-to", type=int, default=99999999)
    ap.add_argument("--tax", type=float, default=0.12)
    ap.add_argument("--data-dir", help="папка з CSV (за замовч. data/ проєкту)")
    a = ap.parse_args()
    if a.data_dir:
        import itfbot.data as data_mod
        data_mod.DATA_DIR = a.data_dir
    wo = []
    matches = load_history(wo)
    itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
    col = MetaCollector(fit_before=train_hi(a.test_from), with_scores=False, wo=wo, itf_only=itf_only)
    walk(matches, col.hook)
    K = col.K
    w = _core_fit(col.XtX, col.Xty, list(range(K)))
    if w is None or col.nfit < 3000:
        sys.exit("замало матчів до --test-from")
    bins = core_bins_build(col, w, hi=train_hi(a.test_from))
    cache = {}
    res = defaultdict(list)                                  # ринок -> [(p, push, outcome, meta, дата, клас, частка)]
    for i in range(len(col.D)):
        d = col.D[i]
        if d < a.test_from or d >= a.test_to:
            continue
        xs = col.X[i * K:(i + 1) * K]
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(w, xs)), 0.03), 0.97)
        o = col.O[i * NO:(i + 1) * NO]
        tot, gw, gl, w1, l1, na, nb = o[0], o[1], o[2], o[3], o[4], o[5], o[6]
        fav_w = s >= 0.5
        u = s if fav_w else 1.0 - s
        nf, nd = (na, nb) if fav_w else (nb, na)
        c = _cls(nf, nd)
        key = (int(u * 200 + 0.5), c)
        if key not in cache:
            dd = core_dist(bins, key[0] / 200.0, c)
            cache[key] = dd
        dd = cache[key]
        if dd is None:
            continue
        mar = (gw - gl) if fav_w else (gl - gw)
        s1 = f"{w1}-{l1}" if fav_w else f"{l1}-{w1}"
        meta = (col.meta[i], d, c, u)
        for L in CORE_LINES:
            p, pu = _mkt_p(dd, "U", L), _mkt_push(dd, "U", L)
            res[f"менше {L:g}"].append((p, pu, 1.0 if tot < L else (0.5 if tot == L else 0.0), *meta))
        for h in CORE_HCP:
            res[f"фора −{h:g}"].append((_mkt_p(dd, "H", h), _mkt_push(dd, "H", h), 1.0 if mar > h else (0.5 if mar == h else 0.0), *meta))
        res["1-й сет 6:0"].append((_mkt_p(dd, "S", "6-0"), 0.0, 1.0 if s1 == "6-0" else 0.0, *meta))
        fm = _markets.compute(dd)                            # повний розклад (T-027): ті самі розподіли, інші події
        if fm is None:
            continue
        ns, w2, l2 = col.Q[3 * i], col.Q[3 * i + 1], col.Q[3 * i + 2]
        s2 = f"{w2}-{l2}" if fav_w else f"{l2}-{w2}"
        gd = gl if fav_w else gw
        res["перемога фаворитки"].append((fm["pw"], 0.0, 1.0 if fav_w else 0.0, *meta))
        res["2:0 фаворитки"].append((fm["sets"]["2-0"], 0.0, 1.0 if fav_w and ns == 2 else 0.0, *meta))
        res["3 сети"].append((fm["p3"], 0.0, 1.0 if ns == 3 else 0.0, *meta))
        res["1-й сет фаворитки"].append((fm["set_w"][0], 0.0, 1.0 if _markets._won(s1) else 0.0, *meta))
        res["2-й сет фаворитки"].append((fm["set_w"][1], 0.0, 1.0 if _markets._won(s2) else 0.0, *meta))
        top1 = fm["s1"][0][0]
        res["рахунок 1-го сету (найімовірніший)"].append((fm["s1"][0][1], 0.0, 1.0 if s1 == top1 else 0.0, *meta))
        for h in (3.5, 4.5, 5.5):
            res[f"фора −{h:g}"].append((fm["hcp"][h], 0.0, 1.0 if mar > h else 0.0, *meta))
        for L in (8.5, 9.5):
            res[f"1-й сет менше {L:g}"].append((fm["s1tot"][L], 0.0, 1.0 if w1 + l1 < L else 0.0, *meta))
        for L in (4.5, 5.5, 6.5):
            res[f"слабка менше {L:g}"].append((fm["gd"][L], 0.0, 1.0 if gd < L else 0.0, *meta))
    print(f"Аудит калібровки. Навчання: дати рядків раніше {train_hi(a.test_from)} ({col.nfit} матчів; "
          f"{EMBARGO} днів перед тестом пропущено). Тест: {a.test_from}–{a.test_to if a.test_to < 99999999 else 'кінець бази'}. "
          f"Лише ITF-рівень: {itf_only}. Податок {a.tax:.0%}.")
    print("Вибір порогів і параметрів не проводився. Кефів ITF у базі немає: ROI і CLV тут не рахуються.\n")
    for mk, rows in res.items():
        print(f"== {mk}\n   усі матчі: {summarize([(r[0], r[1], r[2]) for r in rows], a.tax)}")
        strong = [r for r in rows if r[6] >= 0.64 and r[5] != 2]
        print(f"   пари з розривом (фаворитка ≥64% геймів, фаворитка відома): {summarize([(r[0], r[1], r[2]) for r in strong], a.tax)}")
    focus = ["менше 15.5", "менше 16.5", "фора −8.5", "1-й сет 6:0", "2:0 фаворитки", "фора −4.5"]
    for title, fn in (("покриття", lambda r: r[3][0]), ("рівень турніру", lambda r: r[3][1]), ("клас даних (0=обидві відомі, 1=слабка невідома, 2=фаворитка невідома)", lambda r: r[5]),
                      ("розрив (частка геймів)", lambda r: "≥0.80" if r[6] >= 0.80 else "0.70–0.80" if r[6] >= 0.70 else "0.64–0.70" if r[6] >= 0.64 else "<0.64"),
                      ("квартал", lambda r: f"{r[4] // 10000}-Q{(r[4] // 100 % 100 - 1) // 3 + 1}")):
        print(f"\n### Розріз: {title}")
        for mk in focus:
            groups = defaultdict(list)
            for r in res[mk]:
                groups[fn(r)].append((r[0], r[1], r[2]))
            for g in sorted(groups, key=str):
                print(f"   {mk:<12} {str(g):<10} {summarize(groups[g], a.tax)}")


if __name__ == "__main__":
    from itfbot.util import utf8_stdio
    utf8_stdio()
    main()
