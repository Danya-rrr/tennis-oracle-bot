"""Статистичне ядро контуру A (ревізія 5): зсув, нахил калібровки, кластерні інтервали, межі Клоппера–Пірсона.

Один і той самий код рахує інтервали у звіті якості (`qa-report`) і в перевірці покриття (`tools/coverage_sim.py`),
тож симуляції перевіряють саме те, що потім вирішує PASS / FAIL. Лише stdlib, без випадковості (крім явного `seed`).

Оцінки (одиниця — матч):
  • зсув b = середнє(p − y): лінійна модель e ~ 1, e = p − y;
  • нахил калібровки: логістична регресія y ~ a + b·logit(p) (або y ~ b·logit(p) без вільного члена), IRLS за правилами плану §3.9.

Дисперсії (сендвіч, кластери задаються ключами):
  • CR1 — класичний кластерний сендвіч з поправкою G/(G−1)·(n−1)/(n−k), t(G−1);
  • CR2 — поправка Белла–Маккаффрі (bias-reduced linearization) з (I − H_gg)^(−1/2); ступені свободи — t(G−1) або
    наближення Белла–Маккаффрі (BM) для робочої моделі незалежності;
  • двостороння залежність «тиждень × гравчиня» (діадична, як у Cameron–Gelbach–Miller, з включенням-виключенням):
    два матчі залежні, якщо вони в одному тижні АБО мають спільну гравчиню. t(G_тижнів − 1).

Позначення кластерів: `weeks[i]` — ключ тижня (турнір вкладено в тиждень), `players[i]` — пара імен (a, b).
"""
import functools, math, random
from collections import defaultdict

# ---------- розподіли (лише stdlib) ----------


def _betacf(a, b, x):
    """Неперервний дріб для регуляризованої неповної бета-функції (Numerical Recipes, betacf)."""
    MAXIT, EPS, FPMIN = 400, 3e-16, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < EPS:
            break
    return h


def betainc(a, b, x):
    """Регуляризована неповна бета-функція I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def t_cdf(t, df):
    if df <= 0:
        raise ValueError("df > 0")
    if math.isinf(df):
        return 0.5 * math.erfc(-t / math.sqrt(2.0))
    x = df / (df + t * t)
    tail = 0.5 * betainc(df / 2.0, 0.5, x)
    return 1.0 - tail if t > 0 else tail


@functools.lru_cache(maxsize=4096)
def t_ppf(q, df):
    """Квантиль t(df), бісекція (точність 1e-12). df може бути дробовим (Белл–Маккаффрі)."""
    if not 0.0 < q < 1.0:
        raise ValueError("0 < q < 1")
    if q == 0.5:
        return 0.0
    if q < 0.5:
        return -t_ppf(1.0 - q, df)
    lo, hi = 0.0, 1.0
    while t_cdf(hi, df) < q:
        hi *= 2.0
        if hi > 1e12:
            return float("inf")
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < q:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12 * max(1.0, hi):
            break
    return 0.5 * (lo + hi)


def beta_ppf(q, a, b):
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if betainc(a, b, mid) < q:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-14:
            break
    return 0.5 * (lo + hi)


def cp_upper(k, n, conf=0.95):
    """Однобічна верхня межа Клоппера–Пірсона для частки k/n з довірою conf."""
    if k >= n:
        return 1.0
    return beta_ppf(conf, k + 1, n - k)


def cp_lower(k, n, conf=0.95):
    if k <= 0:
        return 0.0
    return beta_ppf(1.0 - conf, k, n - k + 1)


# ---------- лінійна алгебра k ≤ 2 ----------


def _inv(M):
    if len(M) == 1:
        return [[1.0 / M[0][0]]] if M[0][0] != 0 else None
    a, b, c, d = M[0][0], M[0][1], M[1][0], M[1][1]
    det = a * d - b * c
    if det == 0:
        return None
    return [[d / det, -b / det], [-c / det, a / det]]


def _mm(A, B):
    return [[sum(A[i][t] * B[t][j] for t in range(len(B))) for j in range(len(B[0]))] for i in range(len(A))]


def _mv(A, v):
    return [sum(A[i][t] * v[t] for t in range(len(v))) for i in range(len(A))]


def _chol(M):
    """Нижньо-трикутний L: M = L Lᵀ (k ≤ 2, M додатно визначена)."""
    if len(M) == 1:
        return [[math.sqrt(M[0][0])]]
    l11 = math.sqrt(M[0][0])
    l21 = M[1][0] / l11
    l22 = math.sqrt(max(M[1][1] - l21 * l21, 0.0))
    return [[l11, 0.0], [l21, l22]]


def _eig_sym(M):
    """Власні значення й вектори симетричної k×k (k ≤ 2): ([λ], [[v-стовпці]])."""
    if len(M) == 1:
        return [M[0][0]], [[1.0]]
    a, b, d = M[0][0], M[0][1], M[1][1]
    if abs(b) < 1e-300:
        return [a, d], [[1.0, 0.0], [0.0, 1.0]]
    tr, det = a + d, a * d - b * b
    disc = math.sqrt(max(tr * tr / 4.0 - det, 0.0))
    l1, l2 = tr / 2.0 + disc, tr / 2.0 - disc
    v1 = [l1 - d, b]
    n1 = math.hypot(*v1)
    v1 = [v1[0] / n1, v1[1] / n1]
    v2 = [-v1[1], v1[0]]
    return [l1, l2], [[v1[0], v2[0]], [v1[1], v2[1]]]


# ---------- модель: дизайн, оцінка, оцінювальні внески ----------


class Fit:
    """Результат оцінки: коефіцієнти, «хліб» B = (XᵀWX)⁻¹, внески до скорів по спостереженнях, інформація по спостереженнях."""
    __slots__ = ("beta", "B", "score", "info", "n", "k", "ok", "reason", "iters")

    def __init__(self, **kw):
        for s in self.__slots__:
            setattr(self, s, kw.get(s))


def fit_mean(e):
    """Зсув: e ~ 1 (ідентичний зв'язок, W = I). score_i = e_i − ē, info_i = 1."""
    n = len(e)
    if n == 0:
        return Fit(ok=False, reason="порожня вибірка", n=0, k=1)
    m = math.fsum(e) / n
    return Fit(beta=[m], B=[[1.0 / n]], score=[[x - m] for x in e], info=[[[1.0]] for _ in e], n=n, k=1, ok=True, reason=None, iters=0)


P_CLIP = (1e-6, 1.0 - 1e-6)


def logit(p):
    p = min(max(p, P_CLIP[0]), P_CLIP[1])
    return math.log(p / (1.0 - p))


def _sigm(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def fit_logistic(p, y, intercept=True, max_iter=50, tol=1e-8):
    """Нахил калібровки: y ~ a + b·logit(p) (intercept=True) або y ~ b·logit(p).
    IRLS (Ньютон з половинним кроком), старт a = 0, b = 1; правила відмови — план §3.9.
    y може бути дробовим (0..1) — так рахується «справжній» параметр для симуляцій."""
    n = len(p)
    xs = [logit(v) for v in p]
    k = 2 if intercept else 1
    bad = lambda r: Fit(ok=False, reason=r, n=n, k=k, beta=None, B=None, score=None, info=None, iters=0)
    if n == 0:
        return bad("порожня вибірка")
    if any(math.isinf(x) or math.isnan(x) for x in xs):
        return bad("нескінченні значення")
    ys = list(y)
    if all(v == ys[0] for v in ys) and ys[0] in (0, 1):
        return bad("усі y однакові")
    mx = math.fsum(xs) / n
    if math.fsum((x - mx) ** 2 for x in xs) / n < 1e-12 and intercept:
        return bad("дисперсія logit(p) < 1e-12")
    exp, log1p = math.exp, math.log1p

    def pas(a, b):
        """Один прохід: nll, градієнт, гессіан у точці (a, b)."""
        nll = g0 = g1 = h00 = h01 = h11 = 0.0
        for x, yy in zip(xs, ys):
            z = a + b * x
            if z >= 0:
                ez = exp(-z)
                mu = 1.0 / (1.0 + ez)
                nll += z + log1p(ez) - yy * z
            else:
                ez = exp(z)
                mu = ez / (1.0 + ez)
                nll += log1p(ez) - yy * z
            r = yy - mu
            w = mu * (1.0 - mu)
            g0 += r
            g1 += r * x
            h00 += w
            h01 += w * x
            h11 += w * x * x
        return nll, g0, g1, h00, h01, h11

    a, b = 0.0, 1.0
    cur = pas(a, b)
    it = 0
    for it in range(1, max_iter + 1):
        nll, g0, g1, h00, h01, h11 = cur
        if intercept:
            det = h00 * h11 - h01 * h01
            if det <= 1e-12 * n * n:
                return bad("визначник гессіана ≤ 1e−12·n²")
            s0, s1 = (h11 * g0 - h01 * g1) / det, (-h01 * g0 + h00 * g1) / det
        else:
            if h11 <= 1e-12 * n * n:
                return bad("визначник гессіана ≤ 1e−12·n²")
            s0, s1 = 0.0, g1 / h11
        t = 1.0
        while True:
            na, nb = a + t * s0, b + t * s1
            new = pas(na, nb)
            if new[0] <= nll + 1e-12 * max(1.0, abs(nll)) or t < 1e-6:
                break
            t *= 0.5
        delta = max(abs(na - a), abs(nb - b))
        a, b, cur = na, nb, new
        if abs(a) > 10 or abs(b) > 10:
            return bad("|a| або |b| > 10")
        if delta < tol:
            break
    else:
        return bad("немає збіжності")
    _, _, _, h00, h01, h11 = cur
    score, info = [], []
    for x, yy in zip(xs, ys):
        mu = _sigm(a + b * x)
        r = yy - mu
        w = mu * (1.0 - mu)
        if intercept:
            score.append([r, r * x])
            info.append([[w, w * x], [w * x, w * x * x]])
        else:
            score.append([r * x])
            info.append([[w * x * x]])
    H = [[h00, h01], [h01, h11]] if intercept else [[h11]]
    return Fit(beta=[a, b] if intercept else [b], B=_inv(H), score=score, info=info, n=n, k=k, ok=True, reason=None, iters=it)


# ---------- кластерні дисперсії ----------


def _group(keys, vecs, k):
    S = defaultdict(lambda: [0.0] * k)
    for key, v in zip(keys, vecs):
        s = S[key]
        for j in range(k):
            s[j] += v[j]
    return S


def _quad(B, S_list, c):
    """cᵀ B (Σ S Sᵀ) B c."""
    Bc = _mv(B, c)
    return math.fsum((sum(a * b for a, b in zip(Bc, S))) ** 2 for S in S_list)


def var_cr1(fit, keys, c):
    """CR1 для контрасту c: G/(G−1)·(n−1)/(n−k)·cᵀB(ΣS_gS_gᵀ)Bc. -> (var, G)."""
    S = _group(keys, fit.score, fit.k)
    G, n, k = len(S), fit.n, fit.k
    if G < 2:
        return float("nan"), G
    adj = G / (G - 1.0) * (n - 1.0) / (n - k)
    return adj * _quad(fit.B, S.values(), c), G


def _cr2_parts(fit, keys):
    """Для кожного кластера: скоригований скор S*_g = S_g + I_g Rᵀ V diag(((1−λ)^(−1/2) − 1)/λ) Vᵀ R S_g,
    де B = RᵀR, λ, V — власні з R I_g Rᵀ (I_g = Σ_g w x xᵀ). Також P_g = Z'AZ, P2_g = Z'A²Z для ступенів свободи BM."""
    k = fit.k
    S = _group(keys, fit.score, k)
    I = defaultdict(lambda: [[0.0] * k for _ in range(k)])
    for key, Ii in zip(keys, fit.info):
        M = I[key]
        for a in range(k):
            for b in range(k):
                M[a][b] += Ii[a][b]
    L = _chol(fit.B)                       # B = L Lᵀ, тож R = Lᵀ
    R = [[L[j][i] for j in range(k)] for i in range(k)]
    Rt = L
    out = {}
    for g, Sg in S.items():
        Ig = I[g]
        C = _mm(_mm(R, Ig), Rt)            # R I_g Rᵀ, симетрична
        lam, V = _eig_sym(C)
        f1, f2 = [], []
        for l in lam:
            l = min(max(l, 0.0), 1.0 - 1e-12)
            f1.append(((1.0 - l) ** -0.5 - 1.0) / l if l > 1e-12 else 0.5)
            f2.append(((1.0 - l) ** -1.0 - 1.0) / l if l > 1e-12 else 1.0)
        D1 = [[sum(V[i][t] * f1[t] * V[j][t] for t in range(k)) for j in range(k)] for i in range(k)]
        D2 = [[sum(V[i][t] * f2[t] * V[j][t] for t in range(k)) for j in range(k)] for i in range(k)]
        T1 = _mm(_mm(_mm(Ig, Rt), D1), R)  # I_g Rᵀ D1 R
        adj = _mv(T1, Sg)
        Sstar = [Sg[j] + adj[j] for j in range(k)]
        # Z'AZ = I_g + I_g Rᵀ D1 R I_g ; Z'A²Z = I_g + I_g Rᵀ D2 R I_g
        P = [[Ig[i][j] + v for j, v in enumerate(row)] for i, row in enumerate(_mm(T1, Ig))]
        T2 = _mm(_mm(_mm(Ig, Rt), D2), R)
        P2 = [[Ig[i][j] + v for j, v in enumerate(row)] for i, row in enumerate(_mm(T2, Ig))]
        out[g] = (Sstar, P, P2)
    return out


def var_cr2(fit, keys, c, bm_df=True):
    """CR2 (Bell–McCaffrey) для контрасту c. -> (var, G, df). df = BM-наближення (bm_df) або G − 1."""
    parts = _cr2_parts(fit, keys)
    G = len(parts)
    if G < 2:
        return float("nan"), G, float("nan")
    v = _quad(fit.B, [p[0] for p in parts.values()], c)
    if not bm_df:
        return v, G, G - 1.0
    Bc = _mv(fit.B, c)
    d, M = [], []
    for Sstar, P, P2 in parts.values():
        d.append(sum(Bc[i] * sum(P2[i][j] * Bc[j] for j in range(fit.k)) for i in range(fit.k)))
        M.append(_mv(P, Bc))
    BM = [_mv(fit.B, m) for m in M]
    tr = math.fsum(d) - math.fsum(sum(a * b for a, b in zip(M[g], BM[g])) for g in range(G))
    fro = 0.0
    for g in range(G):
        for h in range(G):
            o = (d[g] if g == h else 0.0) - sum(a * b for a, b in zip(M[g], BM[h]))
            fro += o * o
    df = tr * tr / fro if fro > 0 else float(G - 1)
    return v, G, max(min(df, G - 1.0), 1.0)


def var_twoway_week_player(fit, weeks, players, c):
    """Діадична двостороння залежність: Σ_{i,j залежні} cᵀB s_i s_jᵀ Bc, залежні = той самий тиждень АБО спільна гравчиня.
    Включення-виключення: Σ_w + Σ_p − Σ_пара − Σ_(w,p) + Σ_(w,пара). Множник G_w/(G_w−1); результат не менший за тижневий CR1
    (консервативне виправлення недодатності). -> (var, G_w)."""
    k = fit.k
    Bc = _mv(fit.B, c)
    z = [sum(a * b for a, b in zip(Bc, s)) for s in fit.score]          # cᵀB s_i (скаляр)
    sw, sp, spair, swp, swpair = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
    for zi, w, pl in zip(z, weeks, players):
        a, b = pl
        pair = (a, b) if a <= b else (b, a)
        sw[w] += zi
        sp[a] += zi
        sp[b] += zi
        spair[pair] += zi
        swp[(w, a)] += zi
        swp[(w, b)] += zi
        swpair[(w, pair)] += zi
    sq = lambda d: math.fsum(v * v for v in d.values())
    G = len(sw)
    if G < 2:
        return float("nan"), G
    v = sq(sw) + sq(sp) - sq(spair) - sq(swp) + sq(swpair)
    v *= G / (G - 1.0)
    v1, _ = var_cr1(fit, weeks, c)
    return max(v, v1), G


# ---------- інтервали ----------
METHODS = ("W_CR1", "W_CR2", "W_CR2_BM", "WP_CR1", "TW_CR1", "TW_BOOT")


def variance(fit, c, method, weeks=None, players=None):
    """-> (var, G, df) для аналітичних методів. TW_CR1 = CR1 з кластерами турнір × тиждень (weeks = ключі (тиждень, турнір))."""
    if method in ("W_CR1", "TW_CR1"):
        v, G = var_cr1(fit, weeks, c)
        return v, G, G - 1.0
    if method == "W_CR2":
        return var_cr2(fit, weeks, c, bm_df=False)
    if method == "W_CR2_BM":
        return var_cr2(fit, weeks, c, bm_df=True)
    if method == "WP_CR1":
        v, G = var_twoway_week_player(fit, weeks, players, c)
        return v, G, G - 1.0
    raise ValueError(method)


def ci_from(est, v, G, df, level):
    if not (v == v) or G < 2:
        return float("nan"), float("nan")
    se = math.sqrt(max(v, 0.0))
    t = t_ppf(1.0 - (1.0 - level) / 2.0, df)
    return est - t * se, est + t * se


def interval(fit, c, level, method, weeks=None, players=None, tw=None, boot=None):
    """-> (lo, hi, info). method:
       W_CR1     — тиждень, CR1, t(G−1) (ревізія 4);
       W_CR2     — тиждень, CR2, t(G−1);
       W_CR2_BM  — тиждень, CR2, t(df Белла–Маккаффрі);
       WP_CR1    — тиждень × гравчиня (діадично), t(G_w − 1);
       TW_CR1    — CR1 за турніром × тижнем (weeks = ключі (тиждень, турнір)), t(G−1);
       TW_BOOT   — процентильний кластерний бутстреп за турніром × тижнем (лише для зсуву; boot = (B, seed))."""
    est = sum(a * b for a, b in zip(c, fit.beta))
    if method == "TW_BOOT":
        if fit.k != 1:
            raise ValueError("TW_BOOT реалізовано лише для зсуву")
        B, seed = boot
        lo, hi, G = boot_mean_ci([s[0] + fit.beta[0] for s in fit.score], tw, level, B, seed)
        return lo, hi, {"G": G, "df": None, "se": None, "est": est}
    v, G, df = variance(fit, c, method, weeks, players)
    lo, hi = ci_from(est, v, G, df, level)
    return lo, hi, {"G": G, "df": df, "se": math.sqrt(v) if v == v and v >= 0 else float("nan"), "est": est}


def _pctl(xs, q):
    xs = sorted(xs)
    i = q * (len(xs) - 1)
    lo = int(i)
    return xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (i - lo)


def boot_mean_dist(e, keys, B, seed):
    """Бутстреп-розподіл середнього (кластери з поверненням; порядок кластерів — за відсортованими ключами)."""
    g = defaultdict(lambda: [0.0, 0])
    for x, kk in zip(e, keys):
        c = g[kk]
        c[0] += x
        c[1] += 1
    cs = [g[kk] for kk in sorted(g, key=repr)]
    G = len(cs)
    rng = random.Random(seed)
    bs = []
    for _ in range(B):
        s = n = 0
        for _ in range(G):
            c = cs[rng.randrange(G)]
            s += c[0]
            n += c[1]
        bs.append(s / n)
    return bs, G


def boot_mean_ci(e, keys, level, B, seed):
    """Процентильний кластерний бутстреп середнього (перевибір кластерів з поверненням). Детермінований за seed;
    порядок кластерів — за відсортованими ключами (не за порядком появи), щоб результат не залежав від порядку рядків."""
    bs, G = boot_mean_dist(e, keys, B, seed)
    a = (1.0 - level) / 2.0
    return _pctl(bs, a), _pctl(bs, 1.0 - a), G


# ---------- правило критерію ----------


def decide(lo, hi, tol_lo, tol_hi, minimums_ok=True, reliable=True):
    """PASS — інтервал повністю в допуску; FAIL — повністю поза ним; решта UNDETERMINED. Без мінімумів — лише UNDETERMINED."""
    if not minimums_ok or not reliable or not (lo == lo and hi == hi):
        return "UNDETERMINED"
    if tol_lo <= lo and hi <= tol_hi:
        return "PASS"
    if hi < tol_lo or lo > tol_hi:
        return "FAIL"
    return "UNDETERMINED"


# ---------- T2: орієнтація за фавориткою (план §3.9, M4) ----------
T2_TIE_EPS = 1e-9


def t2_orient(p1_win, eps=T2_TIE_EPS):
    """Наперед зафіксоване правило T2: фаворитка = учасниця з p1_win > 0.5 (p1) або < 0.5 (p2) за основною моделлю запису.
    -> (t2_fav ∈ {'p1','p2'} | None, t2_p | None). |p1_win − 0.5| < eps -> (None, None): матч не входить у T2 і рахується окремо.
    Не залежить від поля `fav` Core (воно — фаворитка за часткою геймів і може не збігатися з p_win > 0.5)."""
    if p1_win is None or not (p1_win == p1_win) or not 0.0 <= p1_win <= 1.0:
        return None, None
    if abs(p1_win - 0.5) < eps:
        return None, None
    return ("p1", p1_win) if p1_win > 0.5 else ("p2", 1.0 - p1_win)
