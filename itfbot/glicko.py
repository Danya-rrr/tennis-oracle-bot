"""Glicko-2 (Glickman, 2012) для победы в матче: рейтинг μ, отклонение φ (RD) и волатильность σ.

Кандидат на замену Elo в признаках модели — пока только для исследования (`backtest-tails`); `model.json`, `core_x` и
вердикты его не используют (решение о подключении — за владельцем).

Отличия от учебного алгоритма:
- каждый матч — отдельный рейтинговый период; между матчами φ растёт с простоем: φ² + σ²·(дней / PERIOD_DAYS), не выше
  PHI_MAX. Поэтому у редко играющих и новых игроков неопределённость большая, а у активных — сужается. Волатильность
  добавляется и в самом матче (φ* = √(φ² + σ²)), поэтому у часто играющих φ растёт чуть быстрее, чем в учебном периоде;
- новый игрок стартует с μ = rookie (уровень дебютанток базы), а не со средним: rookie обновляется скользящим средним
  рейтинга игроков на их ROOKIE_AT-м матче, то есть только по прошлому;
- матч может весить меньше (w < 1: снятие, юниорский матч): информация матча умножается на w — это то же, что
  дисперсия наблюдения в 1/w раз больше. Так юниорский матч становится шумным наблюдением, и вес относительно
  априорного рейтинга получается из дисперсий сам.
"""
import math
from dataclasses import dataclass

SCALE = 173.7178           # 400 / ln 10: перевод между шкалой Glicko (1500 ± RD) и внутренней
PHI0 = 350.0 / SCALE       # RD новичка
PHI_MAX = 350.0 / SCALE
SIGMA0 = 0.06
TAU = 0.5                  # ограничение изменения волатильности
PERIOD_DAYS = 7.0          # длина «периода» для роста φ при простое
ROOKIE_AT, ROOKIE_RATE = 10, 0.02
RET_W = 0.7                # вес матча со снятием (как у Elo: K × 0.7)


def g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + 3.0 * phi * phi / (math.pi * math.pi))


def expect(mu: float, mu_j: float, phi_j: float) -> float:
    return 1.0 / (1.0 + math.exp(-g(phi_j) * (mu - mu_j)))


@dataclass
class Player:
    mu: float
    phi: float
    sigma: float
    day: int          # день последнего обновления (ординал)
    n: int = 0
    first: int = 0    # день первого матча


def _new_sigma(phi: float, sigma: float, v: float, delta: float) -> float:
    """Волатильность после периода (алгоритм Иллинойса из статьи Glickman)."""
    a = math.log(sigma * sigma)

    def f(x: float) -> float:
        ex = math.exp(x)
        return ex * (delta * delta - phi * phi - v - ex) / (2.0 * (phi * phi + v + ex) ** 2) - (x - a) / (TAU * TAU)

    big_a = a
    if delta * delta > phi * phi + v:
        big_b = math.log(delta * delta - phi * phi - v)
    else:
        k = 1
        while f(a - k * TAU) < 0:
            k += 1
        big_b = a - k * TAU
    fa, fb = f(big_a), f(big_b)
    for _ in range(100):
        if abs(big_b - big_a) <= 1e-6:
            break
        c = big_a + (big_a - big_b) * fa / (fb - fa)
        fc = f(c)
        if fc * fb <= 0:
            big_a, fa = big_b, fb
        else:
            fa /= 2.0
        big_b, fb = c, fc
    return math.exp(big_a / 2.0)


class Glicko2:
    def __init__(self) -> None:
        self.p: dict[str, Player] = {}
        self.rookie = 0.0            # μ дебютантки (внутренняя шкала; 0 = 1500)

    def state(self, name: str, day: int) -> tuple[float, float, int]:
        """(μ, φ на день day с учётом простоя, матчей). Неизвестный игрок — (rookie, PHI0, 0)."""
        pl = self.p.get(name)
        if pl is None:
            return self.rookie, PHI0, 0
        idle = max(day - pl.day, 0) / PERIOD_DAYS
        return pl.mu, min(math.sqrt(pl.phi * pl.phi + pl.sigma * pl.sigma * idle), PHI_MAX), pl.n

    def prob(self, a: str, b: str, day: int) -> float:
        """P(a обыгрывает b) с учётом неопределённости обеих: g(√(φa² + φb²))."""
        ma, pa, _ = self.state(a, day)
        mb, pb, _ = self.state(b, day)
        return 1.0 / (1.0 + math.exp(-g(math.sqrt(pa * pa + pb * pb)) * (ma - mb)))

    def gap(self, a: str, b: str, day: int, z: float = 1.0) -> tuple[float, float]:
        """(разрыв μa − μb, нижняя граница μa − μb − z·√(φa² + φb²)) во внутренней шкале (×SCALE = пункты Glicko)."""
        ma, pa, _ = self.state(a, day)
        mb, pb, _ = self.state(b, day)
        d = ma - mb
        return d, d - z * math.sqrt(pa * pa + pb * pb)

    def update(self, w: str, l: str, day: int, weight: float = 1.0) -> None:
        """Матч в день day: w обыграла l. Обе стороны обновляются по состоянию до матча."""
        sw, sl = self.state(w, day), self.state(l, day)
        for name, (mu, phi, _), (mu_o, phi_o, _), s in ((w, sw, sl, 1.0), (l, sl, sw, 0.0)):
            pl = self.p.get(name)
            if pl is None:
                pl = self.p[name] = Player(mu, phi, SIGMA0, day, 0, day)
            gj = g(phi_o)
            e = expect(mu, mu_o, phi_o)
            v = 1.0 / (weight * gj * gj * max(e * (1.0 - e), 1e-9))
            delta = v * gj * (s - e) * weight
            sigma = _new_sigma(phi, pl.sigma, v, delta)
            phi_star = math.sqrt(phi * phi + sigma * sigma)
            phi_new = 1.0 / math.sqrt(1.0 / (phi_star * phi_star) + 1.0 / v)
            pl.mu = mu + phi_new * phi_new * gj * (s - e) * weight
            pl.phi, pl.sigma, pl.day = min(phi_new, PHI_MAX), sigma, max(pl.day, day)
            pl.n += 1
            if pl.n == ROOKIE_AT:
                self.rookie += ROOKIE_RATE * (pl.mu - self.rookie)
