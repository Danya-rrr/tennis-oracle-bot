"""Core Engine: навчання частки геймів, розподіли тоталів і фор, моделі окремих ліній."""
import array, datetime, math
from collections import defaultdict

from ..config import CB_N, CB_W, CF_NAMES, CORE_HCP, CORE_LINES, EXCL_CODES, NO, NS
from .scoring import core_score
from .state import Core, _date_shift, _dord, _side_full, core_x
from ..util import _solve, level_group


# Групи рівня турніру (util.level_group) у масиві колектора LG; індекс 0 = рівень невідомий.
LEVEL_CODES = (None, "lo", "mid", "hi")


# ---------- навчання: частка геймів (Stage 1) і розподіли з історії (Stage 2) ----------
class CoreCollector:
    """Один прохід по історії: до кожного матчу знімає ознаки (тільки те, що було відомо ДО нього),
    після матчу оновлює рейтинги і профілі. Підглядання в майбутнє немає."""

    def __init__(self, fit_before=None, with_scores=False, wo=None, itf_only=False):
        self.C = Core()
        self.K = len(CF_NAMES)
        self.XtX = [[0.0] * self.K for _ in range(self.K)]
        self.Xty = [0.0] * self.K
        self.nfit = 0
        self.fit_before, self.itf_only = fit_before, itf_only
        self.X, self.Y, self.D, self.O = array.array("f"), array.array("f"), array.array("i"), array.array("b")
        self.SC = array.array("B") if with_scores else None
        self.Q = array.array("B")                # на матч: (сетів, геймів переможниці у 2-му сеті, геймів переможеної у 2-му сеті)
        self.LG = array.array("B")               # на матч: індекс групи рівня турніру в LEVEL_CODES
        self.wo = sorted((_dord(d), l) for d, w, l, t in (wo or []) if t == "W")
        self.wi = 0
        self.day_max = 0
        self.mon = defaultdict(int)              # РРРРММ -> скільки жіночих матчів у базі (щоб бачити прогалини)

    def hook(self, m, elo, tot, p_fav):
        if m["tour"] != "W":
            return
        C = self.C
        day = _dord(m["date"])
        if C.t0 is None:
            C.t0 = day
        if day > self.day_max:
            self.day_max = day
        self.mon[m["date"] // 100] += 1
        wo = self.wo
        while self.wi < len(wo) and wo[self.wi][0] < day:
            C.walkover(wo[self.wi][1], wo[self.wi][0])
            self.wi += 1
        if C.is_dup(m, day):
            C.dups += 1
            return
        sets = m["sets"]
        if (m["total"] is not None and not m["ret"] and m["bo"] == 3 and sets and len(sets) >= 2
                and (m["itf"] or not self.itf_only)):
            w, l, surf, rd = m["w"], m["l"], m["surface"], m["rd"]
            qual = rd in ("Q", "Q1", "Q2", "Q3", "Q4")      # не rd[:1] == "Q": інакше чвертьфінал (QF) рахувався як кваліфікація
            x, sa, sb = core_x(C, elo, w, l, surf, day, qual, lvl=m.get("lvl"))
            K = self.K
            y = m["gw"] / (m["gw"] + m["gl"]) - 0.5
            if self.fit_before is None or m["date"] < self.fit_before:
                XtX, Xty = self.XtX, self.Xty
                for i in range(K):
                    xi = x[i]
                    if xi:
                        Xty[i] += xi * y
                        row = XtX[i]
                        for j in range(i, K):
                            row[j] += xi * x[j]
                self.nfit += 1
            self.X.extend(x)
            self.Y.append(y)
            self.D.append(m["date"])
            st = 0 if qual else 1 if rd in ("R128", "R64", "R32") else 2 if rd in ("R16", "QF", "SF", "F") else 3
            wd = datetime.date.fromordinal(day).weekday() if m["fs"] and m.get("date_precision") != "week" else -1
            self.O.extend((min(m["total"], 127), m["gw"], m["gl"], sets[0][0], sets[0][1],
                           min(sa[3], 127), min(sb[3], 127), st, 1 if m["itf"] else 0, wd))
            self.Q.extend((min(len(sets), 3), min(sets[1][0], 255), min(sets[1][1], 255)))
            self.LG.append(LEVEL_CODES.index(level_group(m.get("lvl"))))
            if self.SC is not None:
                if abs(x[2]) >= 0.04 or abs(x[0]) >= 0.12 or sa[3] < 3 or sb[3] < 3:
                    fw_ = sa[0] >= sb[0]
                    F = _side_full(C, w if fw_ else l, surf, day)
                    D_ = _side_full(C, l if fw_ else w, surf, day)
                    subs, _, _, _, _, excl = core_score(F, D_, surf)
                    eb = 0
                    for code, _a in excl:
                        eb |= 1 << EXCL_CODES.index(code)
                    self.SC.extend((1, 1 if fw_ else 0, int(100 * subs[1] + 0.5), int(100 * subs[2] + 0.5), int(100 * subs[3] + 0.5),
                                    255 if subs[4] is None else int(100 * subs[4] + 0.5), int(100 * subs[5] + 0.5),
                                    255 if subs[6] is None else int(100 * subs[6] + 0.5), int(100 * subs[9] + 0.5),
                                    min(int(100 * math.sqrt(F["var"] + D_["var"])), 255), eb))
                else:
                    self.SC.extend((0,) * NS)
        C.observe(m, day)

    def flush(self):
        while self.wi < len(self.wo):
            self.C.walkover(self.wo[self.wi][1], self.wo[self.wi][0])
            self.wi += 1


def _core_fit(XtX, Xty, idx, lam=1.0):
    """Гребенева регресія на вибраних ознаках (XtX зберігається верхнім трикутником)."""
    A = [[XtX[min(i, j)][max(i, j)] + (lam if i == j else 0.0) for j in idx] for i in idx]
    w = _solve(A, [Xty[i] for i in idx])
    if w is None:
        return None
    out = [0.0] * len(Xty)
    for i, v in zip(idx, w):
        out[i] = v
    return out


def _cls(nf, nd):
    """Клас даних пари: 0 = обидві відомі (від 10 матчів), 1 = слабша майже невідома, 2 = фаворитка майже невідома."""
    return 2 if nf < 10 else 1 if nd < 10 else 0


def core_bins_build(col, w, lo=None, hi=None, rows=None):
    """Реальні результати з історії за (клас даних, біна очікуваної частки геймів фаворитки).
    У кожній біні: матчів, перемог фаворитки, гістограми тоталу / різниці геймів / рахунку 1-го сету, сума часток геймів;
    якщо колектор зібрав сети (col.Q), ще гістограми рахунку за сетами, рахунку 2-го сету, геймів фаворитки, геймів слабшої
    і послідовності сетів ('WW', 'WLW', 'LWW', 'LL', 'WLL', 'LWL'; W = сет фаворитки) — усе з боку фаворитки моделі,
    для повного розкладу ринків (core/markets.py).
    rows — номери рядків колектора, якщо потрібна лише частина (пріор малознаної слабкої); None = усі."""
    K, X, Y, O, D = col.K, col.X, col.Y, col.O, col.D
    Q = getattr(col, "Q", None)
    full = Q is not None and len(Q) == 3 * len(D)
    bins = {}
    for i in (range(len(D)) if rows is None else rows):
        d = D[i]
        if (lo is not None and d < lo) or (hi is not None and d >= hi):
            continue
        b = i * K
        s = 0.5
        for k in range(K):
            s += w[k] * X[b + k]
        o = i * NO
        tot, gw, gl, w1, l1, na, nb = O[o], O[o + 1], O[o + 2], O[o + 3], O[o + 4], O[o + 5], O[o + 6]
        if s >= 0.5:
            u, fw, mar, s1, nf, nd, sh = s, 1, gw - gl, f"{w1}-{l1}", na, nb, 0.5 + Y[i]
        else:
            u, fw, mar, s1, nf, nd, sh = 1.0 - s, 0, gl - gw, f"{l1}-{w1}", nb, na, 0.5 - Y[i]
        j = min(int((u - 0.5) / CB_W), CB_N - 1)
        if full:
            ns, w2, l2 = Q[3 * i], Q[3 * i + 1], Q[3 * i + 2]
            wpat = "2-0" if ns == 2 else "2-1"
            seq = "WW" if ns == 2 else ("W" if w1 > l1 else "L") + ("W" if w2 > l2 else "L") + "W"      # з боку переможниці
            ext = ((wpat, f"{w2}-{l2}", gw, gl, seq) if fw
                   else (wpat[::-1], f"{l2}-{w2}", gl, gw, seq.translate(str.maketrans("WL", "LW"))))
        for key in ((_cls(nf, nd), j), (9, j)):
            bn = bins.get(key)
            if bn is None:
                bn = bins[key] = [0, 0, {}, {}, {}, 0.0] + ([{}, {}, {}, {}, {}] if full else [])
            bn[0] += 1
            bn[1] += fw
            bn[2][tot] = bn[2].get(tot, 0) + 1
            bn[3][mar] = bn[3].get(mar, 0) + 1
            bn[4][s1] = bn[4].get(s1, 0) + 1
            bn[5] += sh
            if full:
                for h_, k_ in zip(bn[6:11], ext):
                    h_[k_] = h_.get(k_, 0) + 1
    return bins


def core_dist(bins, u, cls):
    """Згладжений розподіл результатів для очікуваної частки u: сусідні біни з вагою, що спадає з відстанню.
    Якщо у своєму класі даних схожих матчів мало (< 300), розширює вікно, потім бере всі класи разом."""
    u = min(max(u, 0.5), 0.95)
    best = None
    for c in (cls, 9):
        for h in (0.03, 0.05, 0.08):
            n = fw = sh = 0.0
            T, M, S = {}, {}, {}
            XT = ({}, {}, {}, {}, {})             # рахунок за сетами, 2-й сет, геймів фаворитки, геймів слабшої, послідовність сетів
            nx = nq = 0.0
            for j in range(CB_N):
                cj = 0.5 + CB_W * (j + 0.5) if j < CB_N - 1 else 0.925
                wt = 1.0 - abs(u - cj) / h
                if wt <= 0.0:
                    continue
                bn = bins.get((c, j))
                if not bn:
                    continue
                n += wt * bn[0]
                fw += wt * bn[1]
                sh += wt * bn[5]
                for src, dst in ((bn[2], T), (bn[3], M), (bn[4], S)) + (tuple(zip(bn[6:11], XT)) if len(bn) >= 10 else ()):
                    for k_, v in src.items():
                        dst[k_] = dst.get(k_, 0.0) + wt * v
                if len(bn) >= 10:
                    nx += wt * bn[0]
                if len(bn) >= 11:
                    nq += wt * bn[0]
            if n > 0 and (best is None or n > best[0]):
                best = (n, fw, sh, T, M, S, c, XT, nx, nq)
            if n >= 300.0:
                break
        if best and best[0] >= 300.0:
            break
    if best is None:
        return None
    n, fw, sh, T, M, S, c, XT, nx, nq = best
    out = {"n": n, "pw": fw / n, "sh": sh / n, "T": {k_: v / n for k_, v in T.items()},
           "M": {k_: v / n for k_, v in M.items()}, "S": {k_: v / n for k_, v in S.items()}, "pooled": c == 9}
    if nx >= 0.999 * n:                           # сети є в усіх бінах вибірки (модель зібрана цією версією)
        for name, h_ in zip(("P", "S2", "GF", "GD"), XT):
            out[name] = {k_: v / nx for k_, v in h_.items()}
    if nq >= 0.999 * n:                           # послідовність сетів (T-029); у моделі T-027 її ще немає
        out["SQ"] = {k_: v / nq for k_, v in XT[4].items()}
    return out


# ---------- пріор малознаної слабкої: стадія, кількість матчів, рівень (етап 3c) ----------
# Клас даних 1 (слабка має менше 10 матчів, фаворитка від 10) змішує кваліфікацію з основною сіткою і дебютанток з тими,
# хто має 3–9 матчів. Пріор домішує до цього розподілу розподіли вужчих клітинок того ж класу, від ширшої до вужчої:
#   стадія -> стадія × кількість матчів слабкої (0 / 1–2 / 3–9) -> те саме × рівень турніру (W10–15 / W25–40 / W50+)
# кожного разу D = λ·D_клітинки + (1 − λ)·D, λ = n / (n + K), n — схожих матчів клітинки біля тієї ж частки геймів.
# Клітинки вчить build лише з останніх DP_YEARS років бази перед її кінцем (до відсічки): у старіших роках архіву ITF
# кваліфікацій немає, тож «основна сітка» там означає інше. Конструкцію й сталі вибрано на 2022–2025 (spec.md).
# увімкнено рішенням власника 05.12.2026; перемикач діє і на build (клітинки), і на core_ctx / core_match
DOG_PRIOR = True
DP_ID, DP_YEARS, DP_K, DP_K_LVL = "dog-2026-12-05", 5, 30.0, 300.0


def _dp_band(nd: int) -> int:
    """Скільки матчів у слабкої: 0 = жодного, 1 = 1–2, 2 = 3–9."""
    return 0 if nd == 0 else 1 if nd <= 2 else 2


def _dp_cells(stage: str, nd: int, level: str | None) -> list[tuple[str, float]]:
    """-> [(ключ клітинки, K)] у порядку домішування. stage: 'main', 'qual' або 'any' (спосіб входу невідомий)."""
    key = f"{stage}|{_dp_band(nd)}"
    cells = [] if stage == "any" else [(stage, DP_K)]
    cells.append((key, DP_K))
    if level:
        cells.append((f"{key}|{level}", DP_K_LVL))
    return cells


def core_prior_build(col: CoreCollector, w: list[float]) -> dict:
    """Клітинки пріора з рядків класу 1 за останні DP_YEARS років колектора. -> блок core["dog_prior"] у model.json.
    Без жодного придатного матчу — той самий блок без клітинок (since = None)."""
    K, X, O, D = col.K, col.X, col.O, col.D
    if not len(D):
        return {"id": DP_ID, "since": None, "n": 0, "bins": {}}
    since = _date_shift(D[-1], -365 * DP_YEARS)
    cells, n = defaultdict(list), 0
    for i in range(len(D)):
        if D[i] < since:
            continue
        b, o = i * K, i * NO
        s = 0.5
        for k in range(K):
            s += w[k] * X[b + k]
        nf, nd = (O[o + 5], O[o + 6]) if s >= 0.5 else (O[o + 6], O[o + 5])
        if _cls(nf, nd) != 1:
            continue
        n += 1
        level = LEVEL_CODES[col.LG[i]]
        for stage in ("qual" if O[o + 7] == 0 else "main", "any"):
            for key, _k in _dp_cells(stage, nd, level):
                cells[key].append(i)
    bins = {}
    for key, idx in sorted(cells.items()):
        bins[key] = {f"{c}|{j}": bn for (c, j), bn in core_bins_build(col, w, rows=idx).items() if c == 1}
    return {"id": DP_ID, "since": since, "n": n, "bins": bins}


def _dist_mix(a: dict, b: dict, lam: float) -> dict:
    """Суміш двох розподілів core_dist: (1 − lam)·a + lam·b. Кількість схожих матчів і позначка 'pooled' — від a.
    Гістограми, яких немає хоч в одному, у результат не потрапляють."""
    out = {"n": a["n"], "pooled": a["pooled"], "pw": (1.0 - lam) * a["pw"] + lam * b["pw"],
           "sh": (1.0 - lam) * a["sh"] + lam * b["sh"]}
    for name in ("T", "M", "S", "P", "S2", "GF", "GD", "SQ"):
        if name in a and name in b:
            h = {k_: (1.0 - lam) * v for k_, v in a[name].items()}
            for k_, v in b[name].items():
                h[k_] = h.get(k_, 0.0) + lam * v
            out[name] = h
    return out


def _mix_n_eff(parts: list[tuple[float, float]]) -> float:
    """Ефективний розмір вибірки суміші Σ α_k·p_k за parts = [(α_k, n_k)], Σ α_k = 1. Клітинки пріора вкладені: матчі
    вужчої входять у ширшу, тому cov(p_k, p_l) = σ² / max(n_k, n_l), і 1 / n_eff = ΣΣ α_k·α_l / max(n_k, n_l) (для
    вкладених вибірок це формула Кіша з вагою матчу Σ α_k / n_k по клітинках, куди він входить). n_k — ті самі зважені
    вікном кількості, що й d["n"]. Лише похибка вибірки: вибір ваг λ і зсув моделі сюди не входять."""
    return 1.0 / sum(a * b / max(n, m) for a, n in parts for b, m in parts)


def core_dist_prior(bins: dict, prior: dict | None, u: float, cls: int, qual: bool | None, nd: int,
                    level: str | None) -> dict | None:
    """core_dist, а для класу 1 при заданому пріорі (клітинка -> корзини) — з домішаними клітинками. qual: True =
    кваліфікація, False = основна сітка, None = невідомо; nd — матчів у слабкої; level — util.level_group турніру.
    Без пріора, для інших класів і коли жодної клітинки біля цієї частки немає, повертає саме core_dist. Лише в
    домішаному результаті є ключ "n_eff" (_mix_n_eff, не більше "n"); "n" лишається кількістю схожих матчів вихідного
    розподілу."""
    d = core_dist(bins, u, cls)
    if d is None or not prior or cls != 1:
        return d
    stage = "any" if qual is None else "qual" if qual else "main"
    parts = [(1.0, d["n"])]
    for key, k in _dp_cells(stage, nd, level):
        cell = prior.get(key)
        c = core_dist(cell, u, 1) if cell else None
        if c:
            lam = c["n"] / (c["n"] + k)
            d = _dist_mix(d, c, lam)
            parts = [(a * (1.0 - lam), n) for a, n in parts] + [(lam, c["n"])]
    if len(parts) > 1:
        # клітинка могла взяти ширше вікно й мати більше матчів, ніж вихідний розподіл: суміш не вважаємо точнішою за нього
        d["n_eff"] = min(_mix_n_eff(parts), d["n"])
    return d


def _mkt_p(d, kind, key):
    """Частота події: U = тотал менше key, H = фаворитка виграє з різницею більше key геймів, S = рахунок 1-го сету."""
    if kind == "U":
        return sum(v for t, v in d["T"].items() if t < key)
    if kind == "H":
        return sum(v for m_, v in d["M"].items() if m_ > key)
    return d["S"].get(key, 0.0)


def _mkt_push(d, kind, key):
    """Імовірність повернення ставки: результат рівно на цілій лінії (тотал = key; різниця геймів = key). На .5-лініях і в 1-му сеті = 0."""
    if kind == "U":
        return sum(v for t, v in d["T"].items() if t == key)
    if kind == "H":
        return sum(v for m_, v in d["M"].items() if m_ == key)
    return 0.0


def _mkt_name(kind, key):
    return f"менше {key:g}" if kind == "U" else f"фора −{key:g}" if kind == "H" else f"1-й сет {key.replace('-', ':')}"


def core_market(d):
    # n_eff — для похибки вибірки (analyze); відрізняється від n лише в суміші з пріором
    return {"n_eff": d.get("n_eff", d["n"]),
            "pu": {L: _mkt_p(d, "U", L) for L in CORE_LINES}, "hc": {h: _mkt_p(d, "H", h) for h in CORE_HCP},
            "s1": {k: d["S"].get(k, 0.0) for k in ("6-0", "6-1")}, "mean": sum(t * v for t, v in d["T"].items()),
            "pw": d["pw"], "sh": d["sh"], "n": d["n"], "pooled": d["pooled"], "d": d}


def _u_lo(u, var_f, var_d):
    """Песимістична частка геймів: мінус запас на невизначеність рейтингів обох."""
    return max(u - max(0.02, 0.5 * u * (1.0 - u) * math.sqrt(var_f + var_d)), 0.5)


def _lo_step(get, u, var_f, var_d, sh_mid):
    """Песимістичний розподіл: get(частка) -> словник з ключем 'sh' (реальна частка геймів у схожих матчах).
    На краю шкали або там, де схожих матчів мало, вікно згладжування дає ті самі матчі, що й основна оцінка.
    Тоді опускаємось нижче, доки вибірка не стане справді слабшою (хоча б на 1 п.п. геймів)."""
    ulo = _u_lo(u, var_f, var_d)
    d = get(ulo)
    k = 0
    while d is not None and d["sh"] > sh_mid - 0.01 and ulo > 0.52 and k < 12:
        ulo -= 0.01
        d = get(ulo)
        k += 1
    return d


# ---------- окрема модель на кожну лінію тоталу ----------
# Базовий метод бере всі лінії з одного розподілу схожих матчів. Тут кожна лінія має власну логістичну модель:
# P(тотал < L) від очікуваної частки геймів, класу даних, кваліфікації, різниці розгромних поразок / перемог і форми.
# Бот користується нею лише для тих ліній, де на останньому році бази (якого модель не бачила) вона точніша за базовий метод.
LM_UMIN, LM_CAP, LM_GAIN, LM_MIN_N, LM_EVAL_U = 0.56, 20000, 0.002, 1000, 0.60


def _lm_z(u, cls, qual, form, hl, bw):
    t = (u - 0.5) * 4.0
    return [1.0, t, t * t, 1.0 if cls == 1 else 0.0, 1.0 if qual else 0.0, 4.0 * hl, 4.0 * bw, 4.0 * form]


def _lm_p(b, z):
    e = 0.0
    for bk, zk in zip(b, z):
        e += bk * zk
    return 1.0 / (1.0 + math.exp(-min(max(e, -30.0), 30.0)))


def _lm_rows(col, w, lo=None, hi=None, cap=LM_CAP):
    """Рядки для моделей ліній: (z, тотал, u, клас). Лише пари з розривом від LM_UMIN і відомою фавориткою."""
    K, X, O, D = col.K, col.X, col.O, col.D
    out = []
    for i in range(len(D)):
        d = D[i]
        if (lo is not None and d < lo) or (hi is not None and d >= hi):
            continue
        b = i * K
        s = 0.5
        for k in range(K):
            s += w[k] * X[b + k]
        s = min(max(s, 0.03), 0.97)
        sg = 1.0 if s >= 0.5 else -1.0
        u = s if s >= 0.5 else 1.0 - s
        if u < LM_UMIN:
            continue
        o = i * NO
        c = _cls(O[o + 5], O[o + 6]) if sg > 0 else _cls(O[o + 6], O[o + 5])
        if c == 2:
            continue
        out.append((_lm_z(u, c, O[o + 7] == 0, sg * X[b + 5], sg * X[b + 10], sg * X[b + 11]), O[o], u, c))
    if cap and len(out) > cap:
        step = len(out) / cap
        out = [out[int(k * step)] for k in range(cap)]
    return out


def _lm_fit(rows, iters=8, start=None):
    """Логістична регресія окремо для кожної лінії (метод Ньютона з перевіркою кроку, легка гребенева поправка).
    -> {лінія: коефіцієнти} або None."""
    if len(rows) < 3000:
        return None
    nz, n, out = len(rows[0][0]), len(rows), {}

    def loss(b, L):
        t = 0.5 * sum(v * v for v in b[1:])
        for z, tot, _u, _c in rows:
            p = min(max(_lm_p(b, z), 1e-9), 1.0 - 1e-9)
            t -= math.log(p if tot < L else 1.0 - p)
        return t

    for L in CORE_LINES:
        m = sum(1 for r in rows if r[1] < L) / n
        if not 0.005 < m < 0.995:
            return None
        b = list(start[L]) if start else [math.log(m / (1.0 - m))] + [0.0] * (nz - 1)
        cur = loss(b, L)
        for _ in range(iters):
            A = [[0.0] * nz for _ in range(nz)]
            g = [0.0] * nz
            for z, tot, _u, _c in rows:
                p = _lm_p(b, z)
                r = (1.0 if tot < L else 0.0) - p
                wgt = p * (1.0 - p) + 1e-5
                for i in range(nz):
                    zi = z[i]
                    if zi:
                        g[i] += zi * r
                        zw = zi * wgt
                        row = A[i]
                        for j in range(i, nz):
                            row[j] += zw * z[j]
            for i in range(nz):
                for j in range(i):
                    A[i][j] = A[j][i]
                if i:
                    A[i][i] += 1.0
                    g[i] -= b[i]
            d = _solve(A, g)
            if d is None:
                return None
            step, ok = 1.0, False
            while step >= 0.05:                  # крок Ньютона приймаємо лише якщо похибка на навчанні справді зменшилась
                nb = [bi + step * di for bi, di in zip(b, d)]
                nl = loss(nb, L)
                if nl < cur:
                    ok = True
                    break
                step *= 0.5
            if not ok:
                break
            small = cur - nl < 1e-4 * n
            b, cur = nb, nl
            if small:
                break
        out[L] = b
    return out


def _lm_compare(rows, b, bins):
    """На рядках rows: базовий метод (частота в схожих матчах з bins) проти моделі лінії b.
    -> {лінія: (n, log loss базового, log loss моделі, середній прогноз базового, середній прогноз моделі, факт)}"""
    cache, acc = {}, {L: [0, 0.0, 0.0, 0.0, 0.0, 0] for L in CORE_LINES}
    for z, tot, u, c in rows:
        if u < LM_EVAL_U:
            continue
        key = (int(u * 200 + 0.5), c)
        if key not in cache:
            d = core_dist(bins, key[0] / 200.0, c)
            cache[key] = core_market(d)["pu"] if d else None
        pb = cache[key]
        if pb is None:
            continue
        for L in CORE_LINES:
            y = tot < L
            p0 = min(max(pb[L], 0.005), 0.995)
            p1 = min(max(_lm_p(b[L], z), 0.005), 0.995)
            a = acc[L]
            a[0] += 1
            a[1] -= math.log(p0 if y else 1.0 - p0)
            a[2] -= math.log(p1 if y else 1.0 - p1)
            a[3] += p0
            a[4] += p1
            a[5] += y
    return {L: (a[0], a[1] / a[0], a[2] / a[0], a[3] / a[0], a[4] / a[0], a[5] / a[0]) for L, a in acc.items() if a[0]}


def core_lm_build(col, w):
    """Навчає моделі ліній і вирішує для кожної лінії, чи вона точніша за базовий метод на останньому році бази.
    Перевірка чесна щодо ліній і розподілів (вони з даних до цього року); ваги частки геймів спільні для обох методів."""
    if not len(col.D):
        return None
    dh = _date_shift(col.D[-1], -365)
    tr, ho = _lm_rows(col, w, hi=dh), _lm_rows(col, w, lo=dh, cap=0)
    b0 = _lm_fit(tr) if len(ho) >= LM_MIN_N else None
    if b0 is None:
        return None
    cmp_ = _lm_compare(ho, b0, core_bins_build(col, w, hi=dh))
    use = {L: (L in cmp_ and cmp_[L][0] >= LM_MIN_N and cmp_[L][2] < cmp_[L][1] - LM_GAIN) for L in CORE_LINES}
    b = (_lm_fit(_lm_rows(col, w), iters=2, start=b0) or b0) if any(use.values()) else b0
    return {"b": {f"{L:g}": [round(v, 5) for v in b[L]] for L in CORE_LINES}, "use": {f"{L:g}": use[L] for L in CORE_LINES},
            "ll": {f"{L:g}": [round(cmp_[L][1], 4), round(cmp_[L][2], 4), cmp_[L][0]] for L in CORE_LINES if L in cmp_}}


def core_finish(col):
    """Після проходу по історії: навчити модель частки геймів, зібрати розподіли, шкалу PSR. -> dict для model.json"""
    w = _core_fit(col.XtX, col.Xty, list(range(col.K)))
    if w is None:
        return None
    col.flush()
    bins = core_bins_build(col, w)
    col.C.finish(col.day_max)
    lm = core_lm_build(col, w)
    if lm:
        on = [k for k, v in lm["use"].items() if v]
        print("Моделі окремих ліній проти частоти в схожих матчах (останній рік бази, log loss, менше = краще): "
              + ", ".join(f"<{k}: {v[0]:.4f} / {v[1]:.4f}" for k, v in lm["ll"].items()))
        print("  увімкнено для ліній: " + (", ".join("менше " + k for k in on) if on else f"жодної (виграш менший за {LM_GAIN}); бот лишається на базовому методі"))
    out = {"w": [round(v, 6) for v in w], "names": CF_NAMES, "n": col.nfit, "itf_only": col.itf_only, "lm": lm,
           "bins": {f"{c}|{j}": bn for (c, j), bn in bins.items()}, "state": col.C.dump(col.day_max),
           "months": {str(k): v for k, v in sorted(col.mon.items())[-36:]}}
    if DOG_PRIOR:                                 # вимкнений перемикач не змінює model.json
        out["dog_prior"] = core_prior_build(col, w)
        block = out["dog_prior"]
        print(f"Пріор малознаної слабкої ({DP_ID}) увімкнено: {block['n']} матчів класу 1"
              + (f" від {block['since']}" if block["since"] else " (придатних матчів немає)"))
    return out
