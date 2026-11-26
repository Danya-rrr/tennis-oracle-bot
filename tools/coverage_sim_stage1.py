#!/usr/bin/env python3
"""Перевірка покриття й хибних рішень інтервалів контуру A на історичному дизайні (ревізія 5; H3, H4, M1, M2, M3).

Що симулюється. Дизайн — справжні покрокові прогнози Core на ITF (p «менше 16.5», p перемоги, турнір, тиждень, гравчині;
`--hist`, будується `--dump`). Результати — синтетичні з ВІДОМОЮ істиною:
    m_i = σ(α_g + β·logit p_i)                          (маргінальна крива калібровки, точно логістична)
    y_i ~ Bernoulli(m_i + √(m_i(1−m_i))·clip(U_i, ±min(m_i,1−m_i)/√(m_i(1−m_i))))
    T1: U = u_турнір + v_тиждень + z_a + z_b             (схильність обох гравчинь до коротких матчів)
    T2: U = u_турнір + v_тиждень + z_fav − z_dog         (переоцінена / недооцінена гравчиня, знак за роллю)
Симетричне обрізання U зберігає E[y|p] = m точно, тож справжній зсув = середнє(p − m), справжній нахил — логістична
проєкція m на дизайн (рахується тим самим IRLS з дробовими y). Кожна симуляція — траєкторія з 36 тижнів;
перегляди на 8, 12, 24, 36 тижнях на накопичених даних (як у протоколі).

Критерії (одиниця — матч): A: T1_bias, T1_slope, T2_bias, T2_slope (з вільним членом), T2_slope0 (без вільного члена,
орієнтація фаворитки — варіант для рішення власника RA13); B: B_bias (зсув T1 у парах з розривом u ≥ 0.64).

Методи інтервалу (код — itfbot/qstats.py, той самий, що в qa-report):
  W_CR1, W_CR2, W_CR2_BM, WP_CR1 (тиждень × гравчиня), TW_CR1 (турнір × тиждень, t(G−1)),
  ENV_R4 = оболонка [min lo; max hi] з TW_CR1 і W_CR1 (наближення правила ревізії 4; для зсуву на 12 тижнях також
  точне правило ревізії 4 з бутстрепом TW_BOOT: ENV_R4B).

=====================================================================================================================
НАПЕРЕД ЗАФІКСОВАНІ КРИТЕРІЇ ПРИЙНЯТТЯ (SHA цього файлу пишеться в журнал прогону ДО симуляцій; змінювати після
перегляду результатів заборонено — нова версія = новий прогін з новим SHA і поясненням у протоколі):

K0. Рівні перегляду: 12 тижнів — 95 %; 24 і 36 тижнів — 97.5 % (Бонферроні: однобічні 2.5 % + 1.25 % + 1.25 % = 5 %
    сумарної імовірності хибного PASS для B на межі допуску); 8 тижнів — 95 % (перевірка на межі мінімумів).
K1. Для кожного критерію, кожної комірки (обсяг × залежність × істина) і кожного перегляду, ЛИШЕ серед симуляцій,
    де мінімальні умови цього критерію виконано (інакше PASS/FAIL неможливі): частку промахів З КОЖНОГО БОКУ окремо
    (істина < lo; істина > hi) оцінено, і однобічна 95 % верхня межа Клоппера–Пірсона ≤ 1.6 × номінал боку
    (95 %: 4.0 %; 97.5 %: 2.0 %). Комірка з < 200 симуляціями з виконаними мінімумами — «не оцінюється» (звіт показує).
K2. Частка невдалих оцінок (IRLS не зійшовся, NaN) ≤ 1 % у кожній комірці; інакше метод непридатний для комірки.
K3. Двоетапність (через багато перевірок): комірка, що не пройшла K1 на етапі 1 (2 000 симуляцій), переганяється з
    8 000 НОВИХ симуляцій (інший seed); рішення — лише за етапом 2. Інших повторів немає.
K4. Метод придатний для критерію, якщо K1–K3 виконано в УСІХ комірках і переглядах цього критерію.
    Серед придатних обирається метод з найменшою середньою шириною на (FULL, CAL, NULL, 12 тижнів, 95 %);
    за рівності — простіший у порядку W_CR1 < W_CR2 < W_CR2_BM < WP_CR1.
K5. Якщо для критерію немає придатного методу: допуски НЕ змінюються; спершу перевіряється, чи провал зникає при
    вищих мінімумах (лише в бік посилення), інакше статус перевірки — FAIL і готовність — NOT READY.
Сумарні імовірності (M3) рахуються на тих самих траєкторіях: хибний PASS B на будь-якому з переглядів 12/24/36
при істині на межі; хибний PASS A на 12 тижнях; хибний FAIL (будь-який критерій, будь-який перегляд) при NULL.
=====================================================================================================================

Запуск (лише читання data/ для --dump; результат пишеться у --out, не в проєкт):
  python -B tools/coverage_sim.py --dump --tf 20240601 --hist /tmp/hist.json
  python -B tools/coverage_sim.py --hist /tmp/hist.json --out /tmp/cov.json --sims 2000 --procs 18
"""
import argparse, datetime, hashlib, json, math, os, random, sys, time
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import qstats as Q          # noqa: E402

SEED = 20261116
LOOKS = (8, 12, 24, 36)
LEVEL = {8: 0.95, 12: 0.95, 24: 0.975, 36: 0.975}
EXTRA_LEVELS = (0.95, 0.975)             # покриття на обох рівнях на кожному перегляді (вимога H3.6)
SIDE_FACTOR = 1.6                        # K1
MIN_EVAL = 200                           # K1
FAIL_MAX = 0.01                          # K2
STAGE1, STAGE2 = 2000, 8000              # K3
GAP = 0.64
CRITERIA = ("T1_bias", "T1_slope", "T2_bias", "T2_slope", "T2_slope0", "B_bias")
METHODS = ("W_CR1", "W_CR2", "W_CR2_BM", "WP_CR1", "TW_CR1", "ENV_R4")
MIN = {"n": 1000, "clusters_tw": 50, "weeks": 8, "max_cluster_share": 0.05, "max_week_share": 0.25}
TOL = {"bias": (-0.03, 0.03), "slope": (0.8, 1.2)}
BOOT_B = 399

# Залежність: σ відносних ефектів (кореляція залишків ≈ σ²). CAL — за історією (N19, ревізія 5), решта — стрес.
REGIMES = {
    "CAL":    {"T1": (0.10, 0.00, 0.02), "T2": (0.05, 0.00, 0.05)},     # (σ_турнір, σ_тиждень, σ_гравчиня)
    "STRESS": {"T1": (0.15, 0.05, 0.05), "T2": (0.10, 0.05, 0.08)},
    "PLAYER": {"T1": (0.10, 0.00, 0.12), "T2": (0.05, 0.00, 0.12)},
    "WEEK":   {"T1": (0.10, 0.07, 0.02), "T2": (0.05, 0.07, 0.05)},
}
VOLUMES = ("FULL", "V300", "V150", "UNBAL")
TRUTHS = ("NULL", "BIAS_HI", "BIAS_LO", "SLOPE_HI", "SLOPE_LO", "REAL")


def cells():
    out = []
    for v in VOLUMES:
        for r in REGIMES:
            out.append((v, r, "NULL"))
        for r in ("CAL", "STRESS"):
            for t in ("BIAS_HI", "BIAS_LO", "SLOPE_HI", "SLOPE_LO"):
                out.append((v, r, t))
        out.append((v, "CAL", "REAL"))
    return out


# ---------------- дизайн ----------------
def week_of(d):
    x = datetime.date(d // 10000, d // 100 % 100, d % 100).isocalendar()
    return (x[0], x[1])


def load_hist(path):
    R = json.load(open(path, encoding="utf-8"))
    for r in R:
        r["wk"] = week_of(r["d"])
        o, p2 = Q.t2_orient(r["pw_w"])
        r["t2p"] = p2
        r["fav"], r["dog"] = (r["w"], r["l"]) if r["pw_w"] > 0.5 else (r["l"], r["w"])
        r["gap"] = r["u"] >= GAP
        r["x1"] = Q.logit(r["p"])
        r["x2"] = Q.logit(p2) if p2 is not None else None
    return [r for r in R if r["t2p"] is not None]


def _alpha_for_bias(rows, xkey, pkey, beta, target):
    """α: середнє(p − σ(α + β x)) = target (бісекція)."""
    lo, hi = -5.0, 5.0
    for _ in range(100):
        a = (lo + hi) / 2
        b = sum(r[pkey] - Q._sigm(a + beta * r[xkey]) for r in rows) / len(rows)
        if b > target:
            lo = a
        else:
            hi = a
    return (lo + hi) / 2


def truth_params(R):
    """Параметри кривих для кожного типу істини (α для груп gap / не gap у T1, α для T2)."""
    gap = [r for r in R if r["gap"]]
    ngap = [r for r in R if not r["gap"]]
    out = {"NULL": {"b1": 1.0, "a1g": 0.0, "a1n": 0.0, "b2": 1.0, "a2": 0.0},
           "SLOPE_HI": {"b1": 1.2, "a1g": 0.0, "a1n": 0.0, "b2": 1.2, "a2": 0.0},
           "SLOPE_LO": {"b1": 0.8, "a1g": 0.0, "a1n": 0.0, "b2": 0.8, "a2": 0.0}}
    for name, t in (("BIAS_HI", 0.03), ("BIAS_LO", -0.03)):
        out[name] = {"b1": 1.0, "a1g": _alpha_for_bias(gap, "x1", "p", 1.0, t), "a1n": _alpha_for_bias(ngap, "x1", "p", 1.0, t),
                     "b2": 1.0, "a2": _alpha_for_bias(R, "x2", "t2p", 1.0, t)}
    # REAL: крива справжньої моделі на історії (ревізія 5: T1 нахил 0.947, зсуви груп як в історії; T2 0.98)
    bg = sum(r["p"] - r["y"] for r in gap) / len(gap)
    bn = sum(r["p"] - r["y"] for r in ngap) / len(ngap)
    b2 = sum(r["t2p"] - (1 if r["pw_w"] > 0.5 else 0) for r in R) / len(R)
    out["REAL"] = {"b1": 0.947, "a1g": _alpha_for_bias(gap, "x1", "p", 0.947, bg), "a1n": _alpha_for_bias(ngap, "x1", "p", 0.947, bn),
                   "b2": 0.98, "a2": _alpha_for_bias(R, "x2", "t2p", 0.98, b2), "hist_bias": {"gap": bg, "nongap": bn, "t2": b2}}
    return out


def select_weeks(byw, weeks, volume, rng):
    """-> список тижнів, кожен — список рядків. FULL — усе; V300/V150 — цілі турніри до обсягу; UNBAL — V150 + один
    «важкий» тиждень серед перших 12 з усіма матчами (частка найбільшого тижня ≈ 20–30 %)."""
    heavy = rng.randrange(12) if volume == "UNBAL" else -1
    out = []
    for i, w in enumerate(weeks):
        rows = byw[w]
        if volume == "FULL" or i == heavy:
            out.append(list(rows))
            continue
        cap = 300 if volume == "V300" else 150
        t = defaultdict(list)
        for r in rows:
            t[r["tid"]].append(r)
        ks = sorted(t)
        rng.shuffle(ks)
        sel = []
        for k in ks:
            if len(sel) >= cap:
                break
            sel += t[k]
        out.append(sel)
    return out


def gen_outcomes(rows_by_week, weeks, regime, tp, rng):
    """Синтетичні y1 (менше 16.5), y2 (перемога фаворитки T2) і m1, m2 для кожного рядка. Рядки копіюються."""
    s1t, s1w, s1p = REGIMES[regime]["T1"]
    s2t, s2w, s2p = REGIMES[regime]["T2"]
    ut1, ut2, uw1, uw2, zp1, zp2 = {}, {}, {}, {}, {}, {}
    g = lambda d, k, s: d[k] if k in d else d.setdefault(k, rng.gauss(0.0, s) if s > 0 else 0.0)
    out = []
    for w, rows in zip(weeks, rows_by_week):
        for r in rows:
            m1 = Q._sigm((tp["a1g"] if r["gap"] else tp["a1n"]) + tp["b1"] * r["x1"])
            U1 = g(ut1, r["tid"], s1t) + g(uw1, w, s1w) + g(zp1, r["w"], s1p) + g(zp1, r["l"], s1p)
            m2 = Q._sigm(tp["a2"] + tp["b2"] * r["x2"])
            U2 = g(ut2, r["tid"], s2t) + g(uw2, w, s2w) + g(zp2, r["fav"], s2p) - g(zp2, r["dog"], s2p)
            y1 = 1 if rng.random() < _perturb(m1, U1) else 0
            y2 = 1 if rng.random() < _perturb(m2, U2) else 0
            out.append({"wk": w, "tid": r["tid"], "pl": (r["w"], r["l"]), "gap": r["gap"], "p1": r["p"], "p2": r["t2p"],
                        "m1": m1, "m2": m2, "y1": y1, "y2": y2})
    return out


def _perturb(m, U):
    s = math.sqrt(m * (1.0 - m))
    b = min(m, 1.0 - m) / s
    return m + s * max(-b, min(b, U))


# ---------------- оцінка на перегляді ----------------
def minimums(rows):
    n = len(rows)
    if n == 0:
        return False, {}
    tw, wk = defaultdict(int), defaultdict(int)
    for r in rows:
        tw[(r["wk"], r["tid"])] += 1
        wk[r["wk"]] += 1
    m = {"n": n, "clusters_tw": len(tw), "weeks": len(wk), "max_cluster_share": max(tw.values()) / n, "max_week_share": max(wk.values()) / n}
    ok = (n >= MIN["n"] and m["clusters_tw"] >= MIN["clusters_tw"] and m["weeks"] >= MIN["weeks"]
          and m["max_cluster_share"] <= MIN["max_cluster_share"] and m["max_week_share"] <= MIN["max_week_share"])
    return ok, m


def crit_fit(crit, rows):
    """-> (fit, truth, c, kind)"""
    if not rows:
        kind = "bias" if crit.endswith("bias") else "slope"
        return Q.Fit(ok=False, reason="порожня вибірка", n=0, k=1), float("nan"), [1], kind
    if crit in ("T1_bias", "B_bias"):
        f = Q.fit_mean([r["p1"] - r["y1"] for r in rows])
        return f, sum(r["p1"] - r["m1"] for r in rows) / len(rows), [1], "bias"
    if crit == "T2_bias":
        f = Q.fit_mean([r["p2"] - r["y2"] for r in rows])
        return f, sum(r["p2"] - r["m2"] for r in rows) / len(rows), [1], "bias"
    if crit == "T1_slope":
        p, y, m = [r["p1"] for r in rows], [r["y1"] for r in rows], [r["m1"] for r in rows]
        inter = True
    else:
        p, y, m = [r["p2"] for r in rows], [r["y2"] for r in rows], [r["m2"] for r in rows]
        inter = crit == "T2_slope"
    f = Q.fit_logistic(p, y, intercept=inter)
    tr = Q.fit_logistic(p, m, intercept=inter)
    return f, (tr.beta[-1] if tr.ok else float("nan")), ([0, 1] if inter else [1]), "slope"


def intervals(fit, c, rows, levels, boot_seed=None):
    """-> {level: {method: (lo, hi)}}. Дисперсія кожного методу рахується один раз."""
    wk = [r["wk"] for r in rows]
    tw = [(r["wk"], r["tid"]) for r in rows]
    pl = [r["pl"] for r in rows]
    est = sum(a * b for a, b in zip(c, fit.beta))
    var = {m: Q.variance(fit, c, m, weeks=wk, players=pl) for m in ("W_CR1", "W_CR2", "W_CR2_BM", "WP_CR1")}
    var["TW_CR1"] = Q.variance(fit, c, "TW_CR1", weeks=tw)
    bs = None
    if boot_seed is not None and fit.k == 1:
        bs, _ = Q.boot_mean_dist([sc[0] + fit.beta[0] for sc in fit.score], tw, BOOT_B, boot_seed)
    out = {}
    for level in levels:
        o = {m: Q.ci_from(est, *var[m], level) for m in var}
        o["ENV_R4"] = (min(o["TW_CR1"][0], o["W_CR1"][0]), max(o["TW_CR1"][1], o["W_CR1"][1]))
        if bs is not None:
            a = (1.0 - level) / 2.0
            o["TW_BOOT"] = (Q._pctl(bs, a), Q._pctl(bs, 1.0 - a))
            o["ENV_R4B"] = (min(o["TW_BOOT"][0], o["W_CR1"][0]), max(o["TW_BOOT"][1], o["W_CR1"][1]))
        out[level] = o
    return out


def run_task(args):
    """Одна порція симуляцій однієї комірки. -> накопичувачі (лише лічильники й суми)."""
    hist_path, cell, n_sims, seed_str = args
    R, byw, W, TP = _cache(hist_path)
    vol, reg, truth = cell
    rng = random.Random(seed_str)
    acc = defaultdict(lambda: [0] * 9)        # key -> [n_eval, lower_miss, upper_miss, nan, width_sum, PASS, FAIL, UND, n_all]
    traj = defaultdict(int)                   # (method, a_variant) -> підсумки траєкторії
    for s in range(n_sims):
        s0 = rng.randrange(len(W) - 36 + 1)
        weeks = W[s0:s0 + 36]
        rows_by_week = select_weeks(byw, weeks, vol, rng)
        data = gen_outcomes(rows_by_week, weeks, reg, TP[truth], rng)
        st = {}                                # (look, crit, method) -> статус для траєкторії (рівень протоколу)
        for look in LOOKS:
            ws = set(weeks[:look])
            rows_all = [r for r in data if r["wk"] in ws]
            for crit in CRITERIA:
                rows = [r for r in rows_all if r["gap"]] if crit == "B_bias" else rows_all
                ok_min, _ = minimums(rows) if rows else (False, {})
                fit, tr, c, kind = crit_fit(crit, rows)
                tol = TOL[kind]
                if not fit.ok or not (tr == tr):
                    for level in EXTRA_LEVELS:
                        for m in METHODS:
                            a = acc[(look, crit, level, m)]
                            a[8] += 1
                            a[3] += 1
                            if level == LEVEL[look]:
                                st[(look, crit, m)] = "UNDETERMINED"
                    continue
                bseed = f"{seed_str}|{s}|{look}|{crit}" if look == 12 and kind == "bias" else None
                ivl = intervals(fit, c, rows, EXTRA_LEVELS, bseed)
                for level in EXTRA_LEVELS:
                    for m, (lo, hi) in ivl[level].items():
                        a = acc[(look, crit, level, m)]
                        a[8] += 1
                        if not (lo == lo and hi == hi):
                            a[3] += 1
                            status = "UNDETERMINED"
                        else:
                            status = Q.decide(lo, hi, tol[0], tol[1], minimums_ok=ok_min)
                            if ok_min:
                                a[0] += 1
                                a[1] += tr < lo
                                a[2] += tr > hi
                                a[4] += hi - lo
                                a[5 + ("PASS", "FAIL", "UNDETERMINED").index(status)] += 1
                        if level == LEVEL[look]:
                            st[(look, crit, m)] = status
        # траєкторія: правила протоколу (A на 12 тижнях; B на 12/24/36; A лише погіршується)
        for m in METHODS:
            for av in ("T2_slope", "T2_slope0"):
                A = ("T1_bias", "T1_slope", "T2_bias", av)
                a12 = [st[(12, c_, m)] for c_ in A]
                aS = "FAIL" if "FAIL" in a12 else "PASS" if all(x == "PASS" for x in a12) else "UNDETERMINED"
                a_later_fail = any(st[(L, c_, m)] == "FAIL" for L in (24, 36) for c_ in A)
                b = {L: st[(L, "B_bias", m)] for L in (12, 24, 36)}
                # 12 тижнів
                f12 = _final(aS, b[12])
                traj[(m, av, "final12", f12)] += 1
                # з продовженням до 36 тижнів (лише якщо після 12 тижнів A = PASS і B = UNDETERMINED, тобто CONDITIONAL)
                fin = f12
                if f12 == "CONDITIONAL":
                    for L in (24, 36):
                        if any(st[(L, c_, m)] == "FAIL" for c_ in A) or b[L] == "FAIL":
                            fin = "FAIL"
                            break
                        if b[L] == "PASS":
                            fin = "PASS"
                            break
                traj[(m, av, "final36", fin)] += 1
                traj[(m, av, "A12", aS)] += 1
                for L in (12, 24, 36):
                    traj[(m, av, f"B{L}", b[L])] += 1
                traj[(m, av, "B_pass_any", any(b[L] == "PASS" for L in (12, 24, 36)))] += 1
                traj[(m, av, "any_fail", aS == "FAIL" or a_later_fail or any(v == "FAIL" for v in b.values()))] += 1
                for c_ in A + ("B_bias",):
                    traj[(m, av, "pass12_" + c_, st[(12, c_, m)] == "PASS")] += 1
    return cell, {"|".join(map(str, k)): v for k, v in acc.items()}, {"|".join(map(str, k)): v for k, v in traj.items()}, n_sims


def _final(a, b):
    if a == "FAIL" or b == "FAIL":
        return "FAIL"
    if a == "PASS":
        return "PASS" if b == "PASS" else "CONDITIONAL"
    return "UNDETERMINED"


_C = {}


def _cache(path):
    if path not in _C:
        R = load_hist(path)
        byw = defaultdict(list)
        for r in R:
            byw[r["wk"]].append(r)
        _C[path] = (R, byw, sorted(byw), truth_params(R))
    return _C[path]


def merge(dst, src):
    for k, v in src.items():
        if k in dst:
            dst[k] = [a + b for a, b in zip(dst[k], v)] if isinstance(v, list) else dst[k] + v
        else:
            dst[k] = v


def evaluate(acc_by_cell, sims_by_cell):
    """K1/K2: -> {crit: {method: [порушення]}} і таблиця рядків."""
    viol = defaultdict(lambda: defaultdict(list))
    table = []
    for cell, acc in acc_by_cell.items():
        for k, a in acc.items():
            look, crit, level, m = k.split("|")
            look, level = int(look), float(level)
            n_eval, lm, um, nan, wsum, P, F, U, nall = a
            nom = (1 - level) / 2
            row = {"cell": cell, "look": look, "crit": crit, "level": level, "method": m, "n_eval": n_eval, "n_all": nall,
                   "lower_miss": lm / n_eval if n_eval else None, "upper_miss": um / n_eval if n_eval else None,
                   "cp_lower_miss": Q.cp_upper(lm, n_eval) if n_eval else None, "cp_upper_miss": Q.cp_upper(um, n_eval) if n_eval else None,
                   "fail_rate": nan / nall if nall else None, "mean_width": wsum / n_eval if n_eval else None,
                   "pass": P / n_eval if n_eval else None, "fail": F / n_eval if n_eval else None}
            table.append(row)
            if m not in METHODS or level != LEVEL[look]:
                continue
            if nall and nan / nall > FAIL_MAX:
                viol[crit][m].append((cell, look, "K2", nan / nall))
            if n_eval < MIN_EVAL:
                continue
            for side, cnt in (("lower", lm), ("upper", um)):
                if Q.cp_upper(cnt, n_eval) > SIDE_FACTOR * nom:
                    viol[crit][m].append((cell, look, "K1_" + side, cnt / n_eval, Q.cp_upper(cnt, n_eval)))
    return viol, table


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dump", action="store_true", help="побудувати --hist з data/ (лише читання)")
    ap.add_argument("--tf", type=int, default=20240601)
    ap.add_argument("--hist", required=True)
    ap.add_argument("--out")
    ap.add_argument("--sims", type=int, default=STAGE1)
    ap.add_argument("--procs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--chunk", type=int, default=50)
    ap.add_argument("--cells", help="комірки через кому: VOL/REG/TRUTH (за замовчуванням усі)")
    ap.add_argument("--seed-tag", default="stage1")
    a = ap.parse_args()
    if a.dump:
        dump_history(a.tf, a.hist)
        return
    me = open(os.path.abspath(__file__), "rb").read()
    qs = open(os.path.join(ROOT, "itfbot", "qstats.py"), "rb").read()
    hist_sha = hashlib.sha256(open(a.hist, "rb").read()).hexdigest()
    head = {"tool_sha256": hashlib.sha256(me).hexdigest(), "qstats_sha256": hashlib.sha256(qs).hexdigest(), "hist_sha256": hist_sha,
            "seed": SEED, "seed_tag": a.seed_tag, "sims_per_cell": a.sims, "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "python": sys.version}
    print(json.dumps(head, ensure_ascii=False))
    sys.stdout.flush()
    sel = cells() if not a.cells else [tuple(c.split("/")) for c in a.cells.split(",")]
    tasks = []
    for cell in sel:
        for i in range(0, a.sims, a.chunk):
            tasks.append((os.path.abspath(a.hist), cell, min(a.chunk, a.sims - i), f"{SEED}|{a.seed_tag}|{'/'.join(cell)}|{i}"))
    acc, traj, nsim = {}, {}, defaultdict(int)
    t0 = time.time()
    if a.procs > 1:
        import multiprocessing as mp
        with mp.Pool(a.procs) as pool:
            for k, (cell, ac, tj, n) in enumerate(pool.imap_unordered(run_task, tasks)):
                key = "/".join(cell)
                merge(acc.setdefault(key, {}), ac)
                merge(traj.setdefault(key, {}), tj)
                nsim[key] += n
                if k % 50 == 0:
                    print(f"{k + 1}/{len(tasks)} {time.time() - t0:.0f}s", flush=True)
    else:
        for cell, ac, tj, n in map(run_task, tasks):
            key = "/".join(cell)
            merge(acc.setdefault(key, {}), ac)
            merge(traj.setdefault(key, {}), tj)
            nsim[key] += n
    viol, table = evaluate(acc, nsim)
    res = {"head": head, "finished_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "elapsed_s": time.time() - t0,
           "params": {"looks": LOOKS, "level": LEVEL, "regimes": REGIMES, "volumes": VOLUMES, "min": MIN, "side_factor": SIDE_FACTOR,
                      "min_eval": MIN_EVAL, "fail_max": FAIL_MAX, "boot_B": BOOT_B, "gap": GAP, "truth_params": _cache(os.path.abspath(a.hist))[3]},
           "sims": nsim, "violations": {c: dict(v) for c, v in viol.items()}, "table": table, "trajectory": traj}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, default=str)
    print("violations:", json.dumps({c: {m: len(v) for m, v in d.items()} for c, d in viol.items()}, ensure_ascii=False))


def dump_history(tf, out_path):
    """Покрокові прогнози Core на ITF з tf (навчання до tf). Лише читання data/; результат — у out_path."""
    from itfbot.config import NO
    from itfbot.core.distributions import CoreCollector, _cls, _core_fit, _mkt_p, core_bins_build, core_dist
    from itfbot.data import load_matches
    from itfbot.ratings import walk

    class MC(CoreCollector):
        def __init__(s, **kw):
            super().__init__(**kw)
            s.meta = []

        def hook(s, m, elo, tot, p_fav):
            n = len(s.D)
            super().hook(m, elo, tot, p_fav)
            if len(s.D) > n:
                s.meta.append((m["tid"], m["lvl"], m["rd"], m["w"], m["l"]))

    wo = []
    ms = load_matches(wo_out=wo, identity=False)
    col = MC(fit_before=tf, with_scores=False, wo=wo, itf_only=True)
    walk(ms, col.hook)
    K = col.K
    w = _core_fit(col.XtX, col.Xty, list(range(K)))
    bins = core_bins_build(col, w, hi=tf)
    cache, out = {}, []
    for i in range(len(col.D)):
        d = col.D[i]
        if d < tf:
            continue
        xs = col.X[i * K:(i + 1) * K]
        s = min(max(0.5 + sum(a * b for a, b in zip(w, xs)), 0.03), 0.97)
        o = col.O[i * NO:(i + 1) * NO]
        tot, na, nb = o[0], o[5], o[6]
        fav_w = s >= 0.5
        u = s if fav_w else 1 - s
        nf, nd = (na, nb) if fav_w else (nb, na)
        c = _cls(nf, nd)
        key = (int(u * 200 + 0.5), c)
        if key not in cache:
            cache[key] = core_dist(bins, key[0] / 200.0, c)
        dd = cache[key]
        if dd is None:
            continue
        tid, lvl, rd, wn, ln = col.meta[i]
        p_w = dd["pw"] if fav_w else 1.0 - dd["pw"]
        out.append({"d": d, "tid": tid, "lvl": lvl, "rd": rd, "u": u, "c": c, "w": wn, "l": ln,
                    "p": _mkt_p(dd, "U", 16.5), "y": 1 if tot < 16.5 else 0, "pw_w": p_w})
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    print("rows", len(out))


if __name__ == "__main__":
    main()
