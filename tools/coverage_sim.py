#!/usr/bin/env python3
"""Обов'язковий прогін перевірки покриття контуру A за правилом K1′ (план §3.9, висновок 4; RA14, затверджено 18.11.2026).

Версія K1′ (ревізія 5, крок F). Попередня версія етапу 1 — tools/coverage_sim_stage1.py (SHA f96d9d0e…); її результати в цьому
прогоні НЕ використовуються: інша мітка зерен (k1prime), жодного читання файлів етапів 1–2, рішення лише за цим прогоном.

Що симулюється (без змін відносно етапу 1). Дизайн — справжні покрокові прогнози Core на ITF (--dump з data/). Результати —
синтетичні з ВІДОМОЮ істиною: m = σ(α + β·logit p), y ~ Bernoulli(m + шум); шум = ефект турніру + тижня + гравчинь
(T1: сума обох; T2: фаворитка мінус аутсайдерка). Режими CAL / STRESS / PLAYER / WEEK, обсяги FULL / V300 / V150 / UNBAL,
істини NULL, BIAS_HI/LO (±3 п.п.), SLOPE_HI/LO (1,2 / 0,8), REAL. Траєкторія — 36 тижнів, перегляди 8/12/24/36.

Код рішень — лише itfbot/quality.py і itfbot/qstats.py (той самий, що рахує qa-report): мінімальні умови quality.minimums,
оцінки quality._fit, допуски quality.TOL, рівні quality.LEVELS, правило PASS/FAIL/UNDETERMINED qstats.decide, статус A
quality.status_A, підсумок quality.final_status. Критерії — quality.CRITERIA (T2 лише з вільним членом, RA13). Методи —
quality.DECISION_METHODS (аналітичні; оболонка ревізії 4 і бутстреп у рішенні не беруть участі).

=====================================================================================================================
ЗАФІКСОВАНІ ДО ПРОГОНУ ПРАВИЛА (SHA цього файлу записується в заголовок результату й у кожну контрольну точку; зміна файлу
після початку прогону -> відмова продовжувати; нова версія = новий прогін з новим SHA):

K0. Рівні: 8 і 12 тижнів — 95 %, 24 і 36 — 97,5 % (quality.LEVELS; 8 тижнів — перевірка на межі мінімумів).
K1′(а). Для кожного критерію, методу, режиму залежності, перегляду й боку: промахи (істина < нижньої межі; істина > верхньої)
    сумуються за всіма обсягами й істинами режиму, лише серед траєкторій з виконаними мінімумами; 95 % верхня межа
    Клоппера–Пірсона ≤ 1,2 × номінал боку (95 %: 3,0 %; 97,5 %: 1,5 %). Менше 200 придатних траєкторій — «не оцінюється».
K1′(б). Окрема комірка бракує метод лише при доведеному недопокритті: 95 % НИЖНЯ межа Клоппера–Пірсона частки промахів
    з боку > 1,6 × номінал (комірки з ≥ 200 придатними траєкторіями).
K2. Частка невдалих оцінок (IRLS не зійшовся, NaN) ≤ 1 % у кожній комірці.
K4. Метод придатний для критерію, якщо K1′(а), K1′(б) і K2 виконано всюди. Серед придатних — найменша середня ширина на
    (FULL, CAL, NULL, 12 тижнів, 95 %); за рівності — W_CR1 < W_CR2 < W_CR2_BM < WP_CR1 < TW_CR1. Кандидат — WP_CR1.
K5. Немає придатного методу: допуски НЕ змінюються. Кожна невдала перевірка K1′(а) мусить бути оцінена (≥ 200) і пройдена на траєкторіях, що виконують
    підвищені мінімуми MIN_K5 (n ≥ 2000, кластерів ≥ 100, тижнів ≥ 12; частки — як у quality.MIN). Придатний лише при
    MIN_K5 -> вердикт K5_RAISE_MINIMUMS (мінімуми протоколу підвищуються до MIN_K5 рішенням власника). Порушення K2 і K1′(б)
    K5 не знімає. Інакше — FAIL (NOT READY).
K3 етапу 1 (перегін на 8 000) скасовано: K1′ замінює його (рішення RA14).

Розподіл траєкторій (фіксується до прогону): мінімум 2 000 на комірку; для FULL і V300 (обсяги, де мінімуми зазвичай
виконуються) — max(2000, ⌈60000 / k_r⌉), де k_r — кількість комірок FULL і V300 режиму r (CAL 12, STRESS 10, PLAYER 2,
WEEK 2). Обґрунтування: точно номінальний метод хибно не проходить K1′(а) у жодній зі 160 перевірок (5 критеріїв × 4 режими ×
4 перегляди × 2 боки) з імовірністю ≤ 1,2 % (точний біноміальний розрахунок, функція k1_false_reject; припущення незалежності
перевірок консервативне). Разом 292 000 траєкторій.

Зерна: seed порції = f"{SEED}|k1prime|{обсяг}/{режим}/{істина}|{номер порції}" — результат не залежить від числа процесів,
розбиття й перезапусків. Контрольні точки — по порції (50 траєкторій) у --ckpt; перезапуск продовжує з місця зупинки.
=====================================================================================================================

Відтворювана команда (docs/TRACK_A_COVERAGE_RUN.md):
  python -B tools/coverage_sim.py --dump --tf 20240601 --hist H.json            # дизайн з data/ (SHA перевіряється)
  python -B tools/coverage_sim.py --hist H.json --expect-hist-sha256 0084e7c8… --ckpt CK --out R.json --summary R.md --procs N
"""
import argparse, datetime, hashlib, json, math, os, platform, random, sys, time
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import qstats as Q          # noqa: E402
from itfbot import quality as QL        # noqa: E402

SEED = 20261116
SEED_TAG = "k1prime"
FORBIDDEN_TAGS = ("stage1", "stage2")
LOOKS = (8, 12, 24, 36)
LEVEL = {8: QL.LEVELS["final12"], 12: QL.LEVELS["final12"], 24: QL.LEVELS["ext24"], 36: QL.LEVELS["ext36"]}
EXTRA_LEVELS = (0.95, 0.975)
POOL_FACTOR = 1.2                        # K1′(а)
CELL_FACTOR = 1.6                        # K1′(б)
MIN_EVAL = 200
FAIL_MAX = 0.01                          # K2
GAP = QL.GAP
CRITERIA = QL.CRITERIA
METHODS = QL.DECISION_METHODS
TIE_ORDER = ("W_CR1", "W_CR2", "W_CR2_BM", "WP_CR1", "TW_CR1")
CANDIDATE = "WP_CR1"
MIN_K5 = dict(QL.MIN, n=2000, clusters_tw=100, weeks=12)
TARGET_POOL = 60000
BASE_SIMS = 2000
CHUNK = 50

REGIMES = {
    "CAL":    {"T1": (0.10, 0.00, 0.02), "T2": (0.05, 0.00, 0.05)},     # (σ_турнір, σ_тиждень, σ_гравчиня)
    "STRESS": {"T1": (0.15, 0.05, 0.05), "T2": (0.10, 0.05, 0.08)},
    "PLAYER": {"T1": (0.10, 0.00, 0.12), "T2": (0.05, 0.00, 0.12)},
    "WEEK":   {"T1": (0.10, 0.07, 0.02), "T2": (0.05, 0.07, 0.05)},
}
VOLUMES = ("FULL", "V300", "V150", "UNBAL")
TRUTHS = ("NULL", "BIAS_HI", "BIAS_LO", "SLOPE_HI", "SLOPE_LO", "REAL")



# ---------------- дизайн і генерація (дослівно з версії етапу 1) ----------------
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



# ---------------- розподіл траєкторій ----------------
def allocation():
    """{(обсяг, режим, істина): кількість траєкторій} за зафіксованим правилом (див. docstring)."""
    cs = cells()
    k = defaultdict(int)
    for v, r, t in cs:
        if v in ("FULL", "V300"):
            k[r] += 1
    return {c: (max(BASE_SIMS, math.ceil(TARGET_POOL / k[c[1]])) if c[0] in ("FULL", "V300") else BASE_SIMS) for c in cs}


def k1_false_reject(n, nom, factor=POOL_FACTOR):
    """P(K1′(а) відкидає точно номінальний метод) для n придатних траєкторій: P(CP_upper(X, n) > factor·nom), X ~ Bin(n, nom)."""
    lo, hi = 0, n
    while lo < hi:
        m = (lo + hi) // 2
        if Q.cp_upper(m, n) > factor * nom:
            hi = m
        else:
            lo = m + 1
    s, j = 0.0, lo
    while j <= n:
        t = math.exp(math.lgamma(n + 1) - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * math.log(nom) + (n - j) * math.log(1 - nom))
        s += t
        if t < 1e-15 and j > n * nom:
            break
        j += 1
    return s


# ---------------- оцінка на перегляді (код рішень — quality.py / qstats.py) ----------------
def truth_of(crit, rows):
    """Справжнє значення параметра критерію на рядках, що реально входять в оцінку (quality._fit відбирає ті самі рядки)."""
    if crit in ("T1_bias", "B_bias"):
        return sum(r["p1"] - r["m1"] for r in rows) / len(rows)
    if crit == "T2_bias":
        return sum(r["p2"] - r["m2"] for r in rows) / len(rows)
    key = ("p1", "m1") if crit == "T1_slope" else ("p2", "m2")
    tr = Q.fit_logistic([r[key[0]] for r in rows], [r[key[1]] for r in rows], intercept=True)
    return tr.beta[-1] if tr.ok else float("nan")


def all_intervals(fit, c, rows, levels):
    """-> {level: {method: (lo, hi)}} через qstats.variance / ci_from (дисперсія кожного методу — один раз)."""
    est = sum(a * b for a, b in zip(c, fit.beta))
    wk = [r["wk"] for r in rows]
    var = {}
    for m in METHODS:
        if m == "TW_CR1":
            var[m] = Q.variance(fit, c, m, weeks=[(r["wk"], r["tid"]) for r in rows])
        else:
            var[m] = Q.variance(fit, c, m, weeks=wk, players=[r["pl"] for r in rows])
    return {lv: {m: Q.ci_from(est, *var[m], lv) for m in METHODS} for lv in levels}


def _min_ok(rows, mins):
    ok, m = QL.minimums(rows)
    if mins is QL.MIN:
        return ok
    return bool(m["n"] >= mins["n"] and m["clusters_tw"] >= mins["clusters_tw"] and m["weeks"] >= mins["weeks"]
                and (m["max_cluster_share"] or 1) <= mins["max_cluster_share"] and (m["max_week_share"] or 1) <= mins["max_week_share"])


def run_task(args):
    """Одна порція траєкторій однієї комірки. -> (комірка, накопичувачі, траєкторії, кількість)."""
    hist_path, cell, n_sims, seed_str = args
    R, byw, W, TP = _cache(hist_path)
    vol, reg, truth = cell
    rng = random.Random(seed_str)
    # key -> [n_eval, lower_miss, upper_miss, nan, width_sum, PASS, FAIL, UND, n_all, n_eval_k5, lower_k5, upper_k5]
    acc = defaultdict(lambda: [0] * 12)
    traj = defaultdict(int)
    for s in range(n_sims):
        s0 = rng.randrange(len(W) - 36 + 1)
        weeks = W[s0:s0 + 36]
        data = gen_outcomes(select_weeks(byw, weeks, vol, rng), weeks, reg, TP[truth], rng)
        for r in data:
            r["t2_fav"] = "p1"                                       # дизайн уже в орієнтації фаворитки (t2_orient при --dump/load_hist)
        st = {}
        for look in LOOKS:
            ws = set(weeks[:look])
            rows_all = [r for r in data if r["wk"] in ws]
            for crit in CRITERIA:
                base = [r for r in rows_all if r["gap"]] if crit == "B_bias" else rows_all
                if not base:
                    fit = None
                else:
                    fit, rows, c, kind = QL._fit(crit, base)
                if fit is None or not fit.ok:
                    for level in EXTRA_LEVELS:
                        for m in METHODS:
                            a = acc[(look, crit, level, m)]
                            a[8] += 1
                            a[3] += 1
                            if level == LEVEL[look]:
                                st[(look, crit, m)] = "UNDETERMINED"
                    continue
                tr = truth_of(crit, rows)
                ok_min, ok_k5 = _min_ok(rows, QL.MIN), _min_ok(rows, MIN_K5)
                tol = QL.TOL[kind]
                ivl = all_intervals(fit, c, rows, EXTRA_LEVELS)
                for level in EXTRA_LEVELS:
                    for m, (lo, hi) in ivl[level].items():
                        a = acc[(look, crit, level, m)]
                        a[8] += 1
                        if not (lo == lo and hi == hi) or not (tr == tr):
                            a[3] += 1
                            status = "UNDETERMINED"
                        else:
                            status = Q.decide(lo, hi, tol[0], tol[1], minimums_ok=ok_min)
                            if ok_min:
                                a[0] += 1
                                a[1] += tr < lo
                                a[2] += tr > hi
                                a[4] += hi - lo
                            if ok_k5:
                                a[9] += 1
                                a[10] += tr < lo
                                a[11] += tr > hi
                        a[5 + ("PASS", "FAIL", "UNDETERMINED").index(status)] += 1
                        if level == LEVEL[look]:
                            st[(look, crit, m)] = status
        for m in METHODS:                                             # траєкторія за правилами протоколу (quality)
            A = ("T1_bias", "T1_slope", "T2_bias", "T2_slope")
            a12 = QL.status_A([st[(12, c_, m)] for c_ in A])
            a_later_fail = any(st[(L, c_, m)] == "FAIL" for L in (24, 36) for c_ in A)
            b = {L: st[(L, "B_bias", m)] for L in (12, 24, 36)}
            f12 = QL.final_status(a12, b[12])
            fin = f12
            if f12 == "CONDITIONAL":
                for L in (24, 36):
                    if any(st[(L, c_, m)] == "FAIL" for c_ in A) or b[L] == "FAIL":
                        fin = "FAIL"
                        break
                    if b[L] == "PASS":
                        fin = "PASS"
                        break
            traj[(m, "final12", f12)] += 1
            traj[(m, "final36", fin)] += 1
            traj[(m, "A12", a12)] += 1
            traj[(m, "B_pass_any", any(b[L] == "PASS" for L in (12, 24, 36)))] += 1
            traj[(m, "any_fail", a12 == "FAIL" or a_later_fail or any(v == "FAIL" for v in b.values()))] += 1
            for c_ in A + ("B_bias",):
                traj[(m, "pass12_" + c_, st[(12, c_, m)] == "PASS")] += 1
    return cell, {"|".join(map(str, k)): v for k, v in acc.items()}, {"|".join(map(str, k)): v for k, v in traj.items()}, n_sims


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


# ---------------- K1′, K2, K4, K5 ----------------
def evaluate(acc_by_cell):
    """-> {table, pooled, cell_viol, k2_viol, eligible, eligible_k5, selection, verdict} за правилами K1′/K2/K4/K5."""
    table, pooled, pooled_k5 = [], defaultdict(lambda: [0, 0, 0]), defaultdict(lambda: [0, 0, 0])
    cell_viol, k2_viol = defaultdict(list), defaultdict(list)
    width = {}
    for cell, acc in sorted(acc_by_cell.items()):
        vol, reg, truth = cell.split("/")
        for k, a in sorted(acc.items()):
            look, crit, level, m = k.split("|")
            look, level = int(look), float(level)
            n_eval, lm, um, nan, wsum, P, F, U, nall, nk5, lk5, uk5 = a
            nom = (1 - level) / 2
            table.append({"cell": cell, "look": look, "crit": crit, "level": level, "method": m, "n_eval": n_eval, "n_all": nall,
                          "lower_miss": lm / n_eval if n_eval else None, "upper_miss": um / n_eval if n_eval else None,
                          "fail_rate": nan / nall if nall else None, "mean_width": wsum / n_eval if n_eval else None,
                          "pass": P / n_eval if n_eval else None, "fail": F / n_eval if n_eval else None})
            if level != LEVEL[look]:
                continue
            if cell == "FULL/CAL/NULL" and look == 12:
                width[(crit, m)] = wsum / n_eval if n_eval else None
            if nall and nan / nall > FAIL_MAX:
                k2_viol[(crit, m)].append({"cell": cell, "look": look, "fail_rate": nan / nall})
            for side, cnt in (("lower", lm), ("upper", um)):
                p = pooled[(crit, m, reg, look, side)]
                p[0] += n_eval
                p[1] += cnt
                if n_eval >= MIN_EVAL and Q.cp_lower(cnt, n_eval) > CELL_FACTOR * nom:
                    cell_viol[(crit, m)].append({"cell": cell, "look": look, "side": side, "rate": cnt / n_eval,
                                                 "cp_lower": Q.cp_lower(cnt, n_eval)})
            for side, cnt in (("lower", lk5), ("upper", uk5)):
                p = pooled_k5[(crit, m, reg, look, side)]
                p[0] += nk5
                p[1] += cnt
    def pool_rows(pool):
        out, bad = [], defaultdict(list)
        for (crit, m, reg, look, side), (n, cnt, _) in sorted(pool.items()):
            nom = (1 - LEVEL[look]) / 2
            row = {"crit": crit, "method": m, "regime": reg, "look": look, "side": side, "n_eval": n, "misses": cnt,
                   "rate": cnt / n if n else None, "cp_upper": Q.cp_upper(cnt, n) if n else None, "threshold": POOL_FACTOR * nom}
            row["status"] = "not_evaluated" if n < MIN_EVAL else ("pass" if row["cp_upper"] <= row["threshold"] else "fail")
            if row["status"] == "fail":
                bad[(crit, m)].append(row)
            out.append(row)
        return out, bad
    pooled_rows, pooled_bad = pool_rows(pooled)
    pooled_k5_rows, pooled_k5_bad = pool_rows(pooled_k5)
    eligible = {c: {m: not (pooled_bad.get((c, m)) or cell_viol.get((c, m)) or k2_viol.get((c, m))) for m in METHODS} for c in CRITERIA}
    k5_n = {(r["crit"], r["method"], r["regime"], r["look"], r["side"]): r["n_eval"] for r in pooled_k5_rows}

    def _k5_ok(c, m):
        # K5 не рятує «порожніми» перевірками: кожна невдала на базових мінімумах перевірка K1′(а) мусить бути оцінена
        # (≥ MIN_EVAL) і пройдена на MIN_K5; K2 — без порушень; K1′(б) на MIN_K5 не відстежується, тож не знімається.
        if k2_viol.get((c, m)) or cell_viol.get((c, m)) or pooled_k5_bad.get((c, m)):
            return False
        return all(k5_n.get((r["crit"], r["method"], r["regime"], r["look"], r["side"]), 0) >= MIN_EVAL for r in pooled_bad.get((c, m), []))
    eligible_k5 = {c: {m: _k5_ok(c, m) for m in METHODS} for c in CRITERIA}
    selection, verdict = {}, "PASSED"
    for c in CRITERIA:
        cand = [m for m in METHODS if eligible[c][m]]
        rule = "K4"
        if not cand:
            cand = [m for m in METHODS if eligible_k5[c][m]]
            rule = "K5" if cand else "FAIL"
        if cand:
            best = min(cand, key=lambda m: ((width.get((c, m)) if width.get((c, m)) is not None else float("inf")), TIE_ORDER.index(m)))
        else:
            best = None
        selection[c] = {"method": best, "rule": rule, "eligible": cand,
                        "mean_width_FULL_CAL_NULL_12w": {m: width.get((c, m)) for m in METHODS}}
        if rule == "FAIL":
            verdict = "FAIL"
        elif rule == "K5" and verdict == "PASSED":
            verdict = "K5_RAISE_MINIMUMS"
    return {"table": table, "pooled": pooled_rows, "pooled_k5": pooled_k5_rows,
            "cell_violations": {f"{c}|{m}": v for (c, m), v in cell_viol.items()},
            "k2_violations": {f"{c}|{m}": v for (c, m), v in k2_viol.items()},
            "eligible": eligible, "eligible_k5": eligible_k5, "selection": selection, "verdict": verdict}


# ---------------- запуск з контрольними точками ----------------
def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def head_info(hist_path, seed_tag):
    return {"tool_sha256": _sha(os.path.abspath(__file__)), "quality_sha256": _sha(os.path.join(ROOT, "itfbot", "quality.py")),
            "qstats_sha256": _sha(os.path.join(ROOT, "itfbot", "qstats.py")), "hist_sha256": _sha(hist_path), "seed": SEED,
            "seed_tag": seed_tag, "allocation_sha256": hashlib.sha256(json.dumps(sorted(("/".join(c), n) for c, n in allocation().items()))
                                                                     .encode("utf-8")).hexdigest(),
            "python": platform.python_version(), "platform": platform.platform()}


def tasks_for(hist_path, seed_tag, sel=None, sims=None):
    al = allocation()
    out = []
    for cell in (sel or cells()):
        n = sims if sims is not None else al[cell]
        for i in range(0, n, CHUNK):
            out.append((os.path.abspath(hist_path), cell, min(CHUNK, n - i), f"{SEED}|{seed_tag}|{'/'.join(cell)}|{i}"))
    return out


def _ck(d, t):
    return os.path.join(d, "_".join(t[1]) + "__" + t[3].rsplit("|", 1)[1] + ".json")


def _work(ta):
    t, path = ta
    cell, ac, tj, n = run_task(t)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"cell": list(cell), "acc": ac, "traj": tj, "n": n, "seed": t[3]}, f)
    os.replace(tmp, path)
    return path


def run_all(hist_path, ckpt, procs=1, seed_tag=SEED_TAG, sel=None, sims=None, expect_hist=None, log=print):
    """Прогін з контрольними точками. Заголовок (SHA інструмента, quality, qstats, дизайну, розподіл) пишеться в ckpt/run.json
    при першому запуску; при продовженні мусить збігатися повністю, інакше — відмова (правила не змінюються посеред прогону)."""
    if seed_tag in FORBIDDEN_TAGS:
        raise SystemExit(f"мітка зерен {seed_tag} належить етапам 1–2: обов'язковий прогін використовує нові зерна")
    head = head_info(hist_path, seed_tag)
    if expect_hist and head["hist_sha256"] != expect_hist:
        raise SystemExit(f"SHA дизайну {head['hist_sha256']} ≠ очікуваного {expect_hist}")
    os.makedirs(ckpt, exist_ok=True)
    rp = os.path.join(ckpt, "run.json")
    if os.path.exists(rp):
        old = json.load(open(rp, encoding="utf-8"))
        if {k: old["head"].get(k) for k in head if k not in ("python", "platform")} != {k: head[k] for k in head if k not in ("python", "platform")}:
            raise SystemExit("контрольні точки належать іншому прогону (інший SHA інструмента/quality/qstats/дизайну, зерна чи розподіл): "
                             "продовження заборонене")
    else:
        with open(rp, "w", encoding="utf-8") as f:
            json.dump({"head": head, "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                       "sel": None if sel is None else ["/".join(c) for c in sel], "sims": sims}, f, ensure_ascii=False)
    tasks = tasks_for(hist_path, seed_tag, sel, sims)
    todo = [(t, _ck(ckpt, t)) for t in tasks if not os.path.exists(_ck(ckpt, t))]
    log(f"порцій {len(tasks)}, готових {len(tasks) - len(todo)}, залишилось {len(todo)}")
    t0 = time.time()
    if todo:
        if procs > 1:
            import multiprocessing as mp
            with mp.Pool(procs) as pool:
                for k, _ in enumerate(pool.imap_unordered(_work, todo)):
                    if k % 50 == 0:
                        log(f"{k + 1}/{len(todo)} {time.time() - t0:.0f}s")
        else:
            for k, x in enumerate(map(_work, todo)):
                pass
    acc, traj, nsim = {}, {}, defaultdict(int)
    for t in tasks:
        r = json.load(open(_ck(ckpt, t), encoding="utf-8"))
        if r["seed"] != t[3]:
            raise SystemExit("контрольна точка не відповідає порції: " + _ck(ckpt, t))
        key = "/".join(r["cell"])
        merge(acc.setdefault(key, {}), r["acc"])
        merge(traj.setdefault(key, {}), r["traj"])
        nsim[key] += r["n"]
    ev = evaluate(acc)
    res = {"head": head, "finished_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "elapsed_s": time.time() - t0,
           "params": {"looks": LOOKS, "level": LEVEL, "regimes": REGIMES, "volumes": VOLUMES, "truths": TRUTHS, "criteria": CRITERIA,
                      "methods": METHODS, "min": QL.MIN, "min_k5": MIN_K5, "pool_factor": POOL_FACTOR, "cell_factor": CELL_FACTOR,
                      "min_eval": MIN_EVAL, "fail_max": FAIL_MAX, "target_pool": TARGET_POOL, "base_sims": BASE_SIMS, "gap": GAP,
                      "tol": QL.TOL, "truth_params": _cache(os.path.abspath(hist_path))[3]},
           "sims": dict(nsim), "trajectory": traj}
    res.update(ev)
    # result_sha256 — детермінований: без часу, тривалості, версії Python і платформи (ті самі зерна й SHA -> той самий хеш)
    det = dict(res, head={k: v for k, v in head.items() if k not in ("python", "platform")})
    det.pop("finished_utc", None)
    det.pop("elapsed_s", None)
    rsha = hashlib.sha256(json.dumps(det, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    res["protocol_block"] = {"methods": {c: ev["selection"][c]["method"] for c in CRITERIA},
                             "coverage_check": {"passed": ev["verdict"] == "PASSED", "verdict": ev["verdict"],
                                                "tool_sha256": head["tool_sha256"], "quality_sha256": head["quality_sha256"],
                                                "qstats_sha256": head["qstats_sha256"], "hist_sha256": head["hist_sha256"],
                                                "result_sha256": rsha}}
    return res


def summary_md(res):
    """Структура підсумкового звіту (docs/TRACK_A_COVERAGE_RUN.md, розділ «Звіт»)."""
    h, s = res["head"], res["selection"]
    L = ["# Обов'язковий прогін K1′: підсумок", "",
         f"- Вердикт: **{res['verdict']}**",
         f"- SHA: інструмент `{h['tool_sha256']}`, quality `{h['quality_sha256']}`, qstats `{h['qstats_sha256']}`, дизайн `{h['hist_sha256']}`",
         f"- Зерна: {h['seed']}|{h['seed_tag']}; траєкторій усього {sum(res['sims'].values())}; result_sha256 `{res['protocol_block']['coverage_check']['result_sha256']}`",
         "", "## Вибір методу (K4, запасний K5)", "| Критерій | Метод | Правило | Придатні | Ширина FULL/CAL/NULL 12 тиж. |", "|---|---|---|---|---|"]
    for c in CRITERIA:
        w = s[c]["mean_width_FULL_CAL_NULL_12w"]
        L.append(f"| {c} | {s[c]['method']} | {s[c]['rule']} | {', '.join(s[c]['eligible']) or '—'} | "
                 + ", ".join(f"{m} {w[m]:.4f}" for m in METHODS if w.get(m) is not None) + " |")
    L += ["", "## K1′(а): об'єднано за режимом (лише невдалі)", "| Критерій | Метод | Режим | Перегляд | Бік | n | Частка | CP верхня | Поріг |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in res["pooled"]:
        if r["status"] == "fail":
            L.append(f"| {r['crit']} | {r['method']} | {r['regime']} | {r['look']} | {r['side']} | {r['n_eval']} | {r['rate']:.4f} | {r['cp_upper']:.4f} | {r['threshold']:.4f} |")
    L += ["", "## K1′(б) і K2", f"- порушень K1′(б): {sum(len(v) for v in res['cell_violations'].values())}; K2: {sum(len(v) for v in res['k2_violations'].values())}",
          "", "## Блок для протоколу (docs/TRACK_A_PROTOCOL.md)", "```json", json.dumps(res["protocol_block"], ensure_ascii=False, indent=1), "```"]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dump", action="store_true", help="побудувати --hist з data/ (лише читання)")
    ap.add_argument("--tf", type=int, default=20240601)
    ap.add_argument("--hist", required=True)
    ap.add_argument("--expect-hist-sha256", dest="expect_hist")
    ap.add_argument("--ckpt")
    ap.add_argument("--out")
    ap.add_argument("--summary")
    ap.add_argument("--procs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--plan", action="store_true", help="лише показати розподіл траєкторій і SHA (без прогону)")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if a.dump:
        dump_history(a.tf, a.hist)
        return
    if a.plan:
        al = allocation()
        print(json.dumps(head_info(a.hist, SEED_TAG), ensure_ascii=False, indent=1))
        print(f"траєкторій {sum(al.values())}, комірок {len(al)}; порцій {len(tasks_for(a.hist, SEED_TAG))}")
        return
    if not (a.ckpt and a.out):
        raise SystemExit("потрібні --ckpt і --out")
    res = run_all(a.hist, a.ckpt, a.procs, expect_hist=a.expect_hist)
    with open(a.out + ".tmp", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, default=str)
    os.replace(a.out + ".tmp", a.out)
    if a.summary:
        with open(a.summary, "w", encoding="utf-8") as f:
            f.write(summary_md(res))
    print("вердикт:", res["verdict"], json.dumps(res["protocol_block"], ensure_ascii=False))


if __name__ == "__main__":
    main()
