"""Elo і розподіл геймів (Totals), хронологічний прохід по матчах."""
import math
from collections import defaultdict

from . import config
from .config import MIN_SURFACE_N, START_ELO, SURFACES, SURF_WEIGHT, TENDENCY_K

GSHARE_SLOPE = 0.55          # запасна лінійна формула частки геймів фаворита від імовірності перемоги (Totals.p_game)


# ---------- Elo (хто виграє) ----------
class _Pool(dict):
    """Рейтинги одного пулу Elo (загальний або одного покриття): гравчиня -> рейтинг.
    Невідома гравчиня має рейтинг start (рівень дебютанток пулу), і читання її НЕ записує (на відміну від defaultdict):
    з навченим стартом записане при читанні значення «замерзло» б на рівні моменту читання, а гравчиня ще не грала.
    Запис з'являється лише при оновленні (Elo.update) або явному присвоєнні. .get(p, x) повертає x, як у dict."""

    def __init__(self, start: float = START_ELO, *args) -> None:
        super().__init__(*args)
        self.start = start

    def __missing__(self, p: str) -> float:
        return self.start

    def copy(self) -> "_Pool":
        return _Pool(self.start, self)


class Elo:
    """Загальний Elo і Elo на кожному покритті. Нова гравчиня стартує з рівня дебютанток пулу (_Pool.start).
    При config.ELO_ROOKIE (дослід, рішення власника 10.12.2026; типово вимкнено) рівень дебютанток кожного пулу
    вчиться лише за минулим: коли гравчиня досягає config.ELO_ROOKIE_AT-го матчу в пулі, start += ELO_ROOKIE_RATE·(її
    рейтинг − start), як glicko.Glicko2.rookie. Вимкнено — start завжди START_ELO, тобто числа такі самі, як раніше."""

    def __init__(self) -> None:
        self.r = _Pool()
        self.rs = defaultdict(_Pool)
        self.n = defaultdict(int)
        self.ns = defaultdict(lambda: defaultdict(int))
        self.rookie_on = False         # load: чи зібрано модель з ELO_ROOKIE (core_match звіряє з перемикачем)

    @property
    def rookie(self) -> float:
        """Рівень дебютанток загального Elo: з цього рейтингу стартує нова гравчиня."""
        return self.r.start

    def start(self, surface: str | None = None) -> float:
        """Рівень дебютанток пулу: загального (surface=None) чи покриття. Записів не створює."""
        if surface is None:
            return self.r.start
        pool = self.rs.get(surface)
        return pool.start if pool is not None else START_ELO

    def surf_rating(self, p: str, surface: str) -> float:
        """Рейтинг p на покритті surface; невідома — рівень дебютанток цього покриття. Записів не створює."""
        pool = self.rs.get(surface)
        return pool[p] if pool is not None else START_ELO

    @staticmethod
    def _k(n):
        return 250.0 / ((n + 5) ** 0.4)

    def rating(self, p: str, surface: str | None) -> float:
        if surface in SURFACES:
            return (1 - SURF_WEIGHT) * self.r[p] + SURF_WEIGHT * self.surf_rating(p, surface)
        return self.r[p]

    def prob(self, a, b, surface):
        d = self.rating(a, surface) - self.rating(b, surface)
        return 1.0 / (1.0 + 10 ** (-d / 400.0))

    @staticmethod
    def _learn_rookie(pool: _Pool, n: dict, w: str, l: str) -> None:
        """Після матчу: гравчиня, що щойно зіграла ELO_ROOKIE_AT-й матч у пулі, зсуває рівень дебютанток пулу до свого
        рейтингу (уже після матчу, як у glicko). Лише при config.ELO_ROOKIE; модуль читається під час роботи."""
        if not config.ELO_ROOKIE:
            return
        for p in (w, l):
            if n[p] == config.ELO_ROOKIE_AT:
                pool.start += config.ELO_ROOKIE_RATE * (pool[p] - pool.start)

    def update(self, w: str, l: str, surface: str | None, ret: bool = False) -> None:
        ks = 0.7 if ret else 1.0
        p = 1.0 / (1.0 + 10 ** (-(self.r[w] - self.r[l]) / 400.0))
        kw, kl = self._k(self.n[w]) * ks, self._k(self.n[l]) * ks
        self.r[w] += kw * (1 - p)
        self.r[l] -= kl * (1 - p)
        self.n[w] += 1
        self.n[l] += 1
        self._learn_rookie(self.r, self.n, w, l)
        if surface in SURFACES:
            rs, ns = self.rs[surface], self.ns[surface]
            ps = 1.0 / (1.0 + 10 ** (-(rs[w] - rs[l]) / 400.0))
            ksw, ksl = self._k(ns[w]) * ks, self._k(ns[l]) * ks
            rs[w] += ksw * (1 - ps)
            rs[l] -= ksl * (1 - ps)
            ns[w] += 1
            ns[l] += 1
            self._learn_rookie(rs, ns, w, l)

    def dump(self) -> dict:
        """rookie / rookie_s — рівні дебютанток (загальний і покриттів); без ELO_ROOKIE завжди START_ELO."""
        return {"r": dict(self.r), "n": dict(self.n),
                "rs": {s: dict(d) for s, d in self.rs.items()},
                "ns": {s: dict(d) for s, d in self.ns.items()},
                "rookie": self.r.start, "rookie_s": {s: d.start for s, d in self.rs.items()},
                "rookie_on": bool(config.ELO_ROOKIE)}

    @classmethod
    def load(cls, d: dict) -> "Elo":
        """Стара модель без rookie / rookie_s — рівні START_ELO (так вона й рахувалась)."""
        e = cls()
        e.r.update(d["r"]); e.n.update(d["n"])
        e.r.start = d.get("rookie", START_ELO)
        e.rookie_on = bool(d.get("rookie_on", False))
        rookie_s = d.get("rookie_s", {})
        for s, dd in d["rs"].items():
            e.rs[s].update(dd)
            e.rs[s].start = rookie_s.get(s, START_ELO)
        for s, dd in d["ns"].items():
            e.ns[s].update(dd)
        return e


# ---------- Тотали (скільки геймів) ----------
class Totals:
    """Емпіричний розподіл загальної кількості геймів за (тур, покриття, сила фаворита)
    + поправка на тенденції конкретних гравців (чи грають вони довші/коротші матчі, ніж типово)."""

    def __init__(self, k=TENDENCY_K, scale=1.0):
        self.k = k
        self.scale = scale
        self.h = defaultdict(lambda: defaultdict(int))   # ключ -> {всього_геймів: к-сть}
        self.n = defaultdict(int)
        self.sum = defaultdict(float)
        self.res = {}                                     # гравець -> [сума залишків, к-сть]
        self.gshare = {}                                  # 'тур|біна' -> [к-сть, сума частки геймів фаворита]
        self.dom = None                                   # модель домінування: {'w': [...], 'form': {...}, 'n': N}
        self.live_hist = {}                               # 'тур|стан|біна' -> {всього_геймів: к-сть}

    @staticmethod
    def pbin(p_fav):
        return min(max(int((p_fav - 0.5) * 10), 0), 4)

    def key(self, tour, surface, b, bo):
        k = (tour, bo, surface, b)
        return k if self.n[k] >= MIN_SURFACE_N else (tour, bo, "*", b)

    def mean(self, key):
        n = self.n[key]
        return self.sum[key] / n if n else None

    def update(self, tour, bo, surface, b, total, a, c):
        mu = self.mean(self.key(tour, surface, b, bo))
        if mu is not None:
            for p in (a, c):
                r = self.res.setdefault(p, [0.0, 0])
                r[0] += total - mu
                r[1] += 1
        for k in {(tour, bo, surface, b), (tour, bo, "*", b), (tour, bo, "*", -1)}:
            self.h[k][total] += 1
            self.n[k] += 1
            self.sum[k] += total

    def shift(self, a, c):
        t = 0.0
        for p in (a, c):
            s, n = self.res.get(p, (0.0, 0))
            t += s / (n + self.k)
        return t * self.scale

    def _pu(self, key, line, shift):
        n = self.n[key]
        if n < 30:
            return None
        pmf = {t: cnt / n for t, cnt in self.h[key].items()}
        y = line - shift
        m = int(math.floor(y + 0.5))
        F = sum(p for t, p in pmf.items() if t <= m - 1)
        return min(max(F + pmf.get(m, 0.0) * (y - (m - 0.5)), 0.0), 1.0)

    def p_under(self, tour, bo, surface, b, line, a, c):
        return self._pu(self.key(tour, surface, b, bo), line, self.shift(a, c))

    def p_game(self, tour, p_fav):
        """Очікувана частка геймів, яку виграє фаворит матчу (за Elo), з історії; запасна лінійна формула."""
        b = min(int((p_fav - 0.5) * 20), 9)
        n, sm = self.gshare.get(f"{tour}|{b}", [0, 0.0])
        if n >= 200:
            return sm / n
        return 0.5 + GSHARE_SLOPE * (p_fav - 0.5)

    def p_under_base(self, tour, bo, line):
        return self._pu((tour, bo, "*", -1), line, 0.0)

    def dump(self):
        return {"h": {"|".join(map(str, k)): {str(t): c for t, c in d.items()} for k, d in self.h.items()},
                "res": self.res, "k": self.k, "scale": self.scale, "gshare": self.gshare, "dom": self.dom, "live_hist": self.live_hist}

    @classmethod
    def load(cls, d):
        o = cls(d.get("k", TENDENCY_K), d.get("scale", 1.0))
        for ks, dd in d["h"].items():
            tour, bo, surf, b = ks.split("|")
            k = (tour, int(bo), surf, int(b))
            for t, c in dd.items():
                o.h[k][int(t)] = c
                o.n[k] += c
                o.sum[k] += int(t) * c
        o.res = {p: list(v) for p, v in d["res"].items()}
        o.gshare = d.get("gshare", {})
        o.dom = d.get("dom")
        o.live_hist = d.get("live_hist", {})
        return o


def walk(matches, hook=None, k=TENDENCY_K, scale=1.0):
    """Проходить матчі в хронології. hook(m, elo, totals, p_fav) викликається ПЕРЕД оновленням."""
    elo, tot = Elo(), Totals(k, scale)
    pt = {}
    for m in matches:
        p = elo.prob(m["w"], m["l"], m["surface"])
        p_fav = max(p, 1 - p)
        if hook:
            hook(m, elo, tot, p_fav)
        if m["total"] is not None and not m["ret"]:
            tot.update(m["tour"], m["bo"], m["surface"], Totals.pbin(p_fav), m["total"], m["w"], m["l"])
        elo.update(m["w"], m["l"], m["surface"], m["ret"])
        pt[m["w"]] = m["tour"]
        pt[m["l"]] = m["tour"]
    return elo, tot, pt
