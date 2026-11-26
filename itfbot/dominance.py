"""Модель домінування (частка геймів фаворита) і розподіл геймів. (Лайв-бектести прибрано 24.11.2026 разом з live.)"""
import math
from collections import defaultdict

from .util import _solve


# ---------- ЛАЙВ: тотал при поточному рахунку ----------
def _set_dist(p, ga, gb):
    """Розподіл {(всього геймів у сеті, A виграв сет): ймовірність} з рахунку ga:gb.
    p = ймовірність, що A виграє гейм. Тайбрейк при 6:6 = 1 гейм (7:6 -> 13)."""
    memo = {}

    def rec(a, b):
        if (a, b) in memo:
            return memo[(a, b)]
        if a == 6 and b == 6:
            r = {(13, True): p, (13, False): 1 - p}
        elif (a >= 6 or b >= 6) and abs(a - b) >= 2:
            r = {(a + b, a > b): 1.0}
        else:
            acc = defaultdict(float)
            for key, pr in rec(a + 1, b).items():
                acc[key] += p * pr
            for key, pr in rec(a, b + 1).items():
                acc[key] += (1 - p) * pr
            r = dict(acc)
        memo[(a, b)] = r
        return r
    return rec(ga, gb)


def _total_dist(p, sets_a, sets_b, base, ga, gb):
    """Розподіл фінального числа геймів. base = геймів у завершених сетах; (ga, gb) = поточний сет."""
    out = defaultdict(float)
    for (t, aw), pr in _set_dist(p, ga, gb).items():
        sa, sb = sets_a + (1 if aw else 0), sets_b + (0 if aw else 1)
        if sa == 2 or sb == 2:
            out[base + t] += pr
        else:
            for tot_, pr2 in _total_dist(p, sa, sb, base + t, 0, 0).items():
                out[tot_] += pr * pr2
    return out


def _p_under(p, sets_a, sets_b, base, ga, gb, line):
    return sum(pr for t, pr in _total_dist(p, sets_a, sets_b, base, ga, gb).items() if t < line)


# ---------- модель домінування: яку частку геймів виграє фаворит ----------
DOM_NAMES = ["const", "elo", "elo*|elo|", "форма", "досвід", "новачок", "ранг", "ранг?"]
FORM_N = 5


def _form(form, p):
    lst = form.get(p)
    if not lst:
        return 0.0
    return (sum(lst) + 0.5 * 3) / (len(lst) + 3) - 0.5      # згладжена форма: частка геймів за останні матчі мінус 0.5


def dom_features(elo, form, a, b, surface, ra=None, rb=None):
    """Ознаки для пари; a = фаворит за Elo. ra/rb = рейтинги (ATP/WTA/ITF), якщо відомі."""
    d = (elo.rating(a, surface) - elo.rating(b, surface)) / 400.0
    na, nb = elo.n.get(a, 0), elo.n.get(b, 0)
    if ra and rb and ra > 0 and rb > 0:
        rk, unk = math.log(rb / ra), 0.0
    else:
        rk, unk = 0.0, 1.0
    return [1.0, d, d * abs(d), _form(form, a) - _form(form, b),
            math.log1p(na) - math.log1p(nb), 1.0 if nb < 10 else 0.0, rk, unk]


def _fit(XtX, Xty, idx, lam=1.0):
    A = [[XtX[i][j] + (lam if (i == j and i != 0) else 0.0) for j in idx] for i in idx]
    w = _solve(A, [Xty[i] for i in idx])
    return dict(zip(idx, w)) if w else None


class DomCollector:
    """Збирає (ознаки -> частка геймів фаворита) під час проходу по історії. Без підглядання в майбутнє."""

    def __init__(self, eval_from=None):
        self.K = len(DOM_NAMES)
        self.XtX = [[0.0] * self.K for _ in range(self.K)]
        self.Xty = [0.0] * self.K
        self.n = 0
        self.test = []
        self.form = {}
        self.eval_from = eval_from

    def hook(self, m, elo, tot, p_fav):
        if m["gw"] is None or m["ret"]:
            return
        tg = m["gw"] + m["gl"]
        if tg <= 0:
            return
        if elo.n.get(m["w"], 0) >= 5 and elo.n.get(m["l"], 0) >= 5:
            fav_w = elo.prob(m["w"], m["l"], m["surface"]) >= 0.5
            a, b = (m["w"], m["l"]) if fav_w else (m["l"], m["w"])
            ra, rb = (m["wr"], m["lr"]) if fav_w else (m["lr"], m["wr"])
            y = m["gw"] / tg if fav_w else m["gl"] / tg
            x = dom_features(elo, self.form, a, b, m["surface"], ra, rb)
            if self.eval_from is None or m["date"] < self.eval_from:
                for i in range(self.K):
                    xi = x[i]
                    if xi:
                        self.Xty[i] += xi * y
                        row = self.XtX[i]
                        for j in range(self.K):
                            row[j] += xi * x[j]
                self.n += 1
            else:
                self.test.append((x, y, m["total"], m["bo"], m.get("sets"), fav_w, p_fav))
        sw = m["gw"] / tg
        for pl, sh in ((m["w"], sw), (m["l"], 1 - sw)):
            lst = self.form.setdefault(pl, [])
            lst.append(round(sh, 4))
            if len(lst) > FORM_N:
                del lst[0]

    def fit(self, idx=None):
        """За замовчуванням БЕЗ ознак досвіду (4, 5): на реальних даних вони нічого не додавали."""
        use = idx if idx is not None else [i for i in range(self.K) if i not in (4, 5)]
        w = _fit(self.XtX, self.Xty, use)
        if w is None or idx is not None:
            return w
        return {i: w.get(i, 0.0) for i in range(self.K)}


def dom_share(elo, tot, n1, n2, surf, tour, r1=None, r2=None):
    """(частка геймів фаворита, чи фаворит = n1, звідки оцінка)."""
    pm = elo.prob(n1, n2, surf)
    fav_is_1 = pm >= 0.5
    fav, oth = (n1, n2) if fav_is_1 else (n2, n1)
    rf, ro = (r1, r2) if fav_is_1 else (r2, r1)
    if tot.dom and tot.dom.get("w"):
        x = dom_features(elo, tot.dom["form"], fav, oth, surf, rf, ro)
        sh = sum(w * xi for w, xi in zip(tot.dom["w"], x))
        return min(max(sh, 0.5), 0.95), fav_is_1, "модель домінування (Elo+форма+досвід+ранг)"
    return tot.p_game(tour, max(pm, 1 - pm)), fav_is_1, "середня за Elo"


_dist_cache = {}


def _pu_from_dist(d, line):
    return sum(v for t, v in d.items() if t < line)


def _state_label(f1, o1):
    """Стан після 1-го сету з боку фаворита."""
    if f1 > o1:
        return "виграв 7:x" if f1 == 7 else f"виграв 6:{o1}"
    return "програв 1-й сет"

