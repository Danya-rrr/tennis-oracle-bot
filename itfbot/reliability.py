"""Калибровка вероятностей: диаграмма надёжности, изотонная регрессия (PAV), Platt и логистическая регрессия, метрики
и блочный bootstrap. Только stdlib. Это инструменты измерения: в рабочий расчёт (core_match, calibration) не подключены.

Соглашения: p — прогноз вероятности события, y — исход 0/1, w — вес строки (по умолчанию 1). Пустая выборка — None,
а не исключение: отчёт печатает «нет данных».
"""
import math
import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

EPS = 1e-6


def _clip(p: float) -> float:
    return min(max(p, EPS), 1.0 - EPS)


def logit(p: float) -> float:
    p = _clip(p)
    return math.log(p / (1.0 - p))


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def log_loss(p: Sequence[float], y: Sequence[int]) -> float | None:
    if not p:
        return None
    return -sum(math.log(_clip(q)) if t else math.log(1.0 - _clip(q)) for q, t in zip(p, y)) / len(p)


def brier(p: Sequence[float], y: Sequence[int]) -> float | None:
    if not p:
        return None
    return sum((q - t) ** 2 for q, t in zip(p, y)) / len(p)


def wilson(k: float, n: float, z: float = 1.96) -> tuple[float, float]:
    """95 % интервал Уилсона для доли k/n."""
    if n <= 0:
        return 0.0, 1.0
    f = k / n
    d = 1.0 + z * z / n
    c = (f + z * z / (2 * n)) / d
    h = z * math.sqrt(f * (1 - f) / n + z * z / (4 * n * n)) / d
    return max(c - h, 0.0), min(c + h, 1.0)


@dataclass
class Bin:
    lo: float
    hi: float
    n: int
    mean_p: float
    freq: float
    ci_lo: float
    ci_hi: float


def reliability(p: Sequence[float], y: Sequence[int], edges: Sequence[float]) -> list[Bin]:
    """Корзины [edges[i], edges[i+1]) (последняя включает правый край): средний прогноз против частоты с 95 % Уилсоном.
    Строки вне edges не учитываются; пустые корзины пропускаются."""
    acc: dict[int, list[float]] = defaultdict(lambda: [0, 0.0, 0])
    last = len(edges) - 2
    for q, t in zip(p, y):
        for i in range(len(edges) - 1):
            if edges[i] <= q < edges[i + 1] or (i == last and q == edges[-1]):
                a = acc[i]
                a[0] += 1; a[1] += q; a[2] += t
                break
    out = []
    for i in sorted(acc):
        n, sp, k = acc[i]
        lo, hi = wilson(k, n)
        out.append(Bin(edges[i], edges[i + 1], int(n), sp / n, k / n, lo, hi))
    return out


def ece(bins: Sequence[Bin]) -> float | None:
    """Ожидаемая ошибка калибровки: Σ n_i·|прогноз_i − частота_i| / Σ n_i."""
    n = sum(b.n for b in bins)
    return sum(b.n * abs(b.mean_p - b.freq) for b in bins) / n if n else None


# ---------- изотонная регрессия ----------
def pav_fit(p: Sequence[float], y: Sequence[int], w: Sequence[float] | None = None) -> list[tuple[float, float]]:
    """Изотонная регрессия y на p (pool adjacent violators). -> узлы (x, y) с неубывающим y: x — средний p блока.
    Между узлами применение (iso_apply) линейное, за краями — постоянное."""
    if not p:
        return []
    ws = list(w) if w is not None else [1.0] * len(p)
    order = sorted(range(len(p)), key=lambda i: p[i])
    blocks: list[list[float]] = []          # [сумма w·y, сумма w, сумма w·x]
    for i in order:
        blocks.append([ws[i] * y[i], ws[i], ws[i] * p[i]])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] >= blocks[-1][0] / blocks[-1][1]:
            b = blocks.pop()
            a = blocks[-1]
            a[0] += b[0]; a[1] += b[1]; a[2] += b[2]
    return [(b[2] / b[1], b[0] / b[1]) for b in blocks]


def iso_apply(knots: Sequence[tuple[float, float]], p: float) -> float:
    if not knots:
        return p
    if p <= knots[0][0]:
        return knots[0][1]
    if p >= knots[-1][0]:
        return knots[-1][1]
    lo, hi = 0, len(knots) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if knots[mid][0] <= p:
            lo = mid
        else:
            hi = mid
    (x0, y0), (x1, y1) = knots[lo], knots[hi]
    return y0 + (p - x0) / (x1 - x0) * (y1 - y0) if x1 > x0 else y0


# ---------- логистическая регрессия и Platt ----------
def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Гаусс с выбором главного элемента для маленьких систем."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[piv] = m[piv], m[c]
        if abs(m[c][c]) < 1e-12:
            raise ValueError("вырожденная система")
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]


def logit_fit(x: Sequence[Sequence[float]], y: Sequence[int], l2: float = 1e-3, iters: int = 50) -> list[float]:
    """Логистическая регрессия Ньютоном. Свободный член — первый коэффициент (в x его нет). l2 — штраф кроме
    свободного члена. -> [b0, b1, …]."""
    k = len(x[0]) + 1 if x else 1
    beta = [0.0] * k
    for _ in range(iters):
        g = [0.0] * k
        h = [[0.0] * k for _ in range(k)]
        for row, t in zip(x, y):
            v = (1.0, *row)
            q = sigmoid(sum(b * f for b, f in zip(beta, v)))
            d, s = t - q, q * (1 - q)
            for i in range(k):
                g[i] += d * v[i]
                for j in range(i, k):
                    h[i][j] += s * v[i] * v[j]
        for i in range(k):
            for j in range(i):
                h[i][j] = h[j][i]
            if i:
                g[i] -= l2 * beta[i]
                h[i][i] += l2
        step = _solve(h, g)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-9:
            break
    return beta


def logit_predict(beta: Sequence[float], row: Sequence[float]) -> float:
    return sigmoid(beta[0] + sum(b * f for b, f in zip(beta[1:], row)))


def platt_fit(p: Sequence[float], y: Sequence[int]) -> tuple[float, float]:
    """Platt на логит прогноза: P' = σ(a + b·logit p). Без данных — тождество (0, 1)."""
    if len(p) < 2 or len(set(y)) < 2:
        return 0.0, 1.0
    try:
        a, b = logit_fit([[logit(q)] for q in p], y, l2=1e-6)
    except ValueError:          # полное разделение классов
        return 0.0, 1.0
    return a, b


def platt_apply(ab: tuple[float, float], p: float) -> float:
    return sigmoid(ab[0] + ab[1] * logit(p))


# ---------- неопределённость ----------
def block_bootstrap(groups: Sequence[str], stat: Callable[[list[int]], float | None], n_boot: int = 400,
                    seed: int = 7) -> tuple[float, float] | None:
    """95 % перцентильный интервал stat(индексы строк) при пересэмплировании блоков (например, недель): матчи одной
    недели зависимы, поэтому строки одного блока берутся вместе. stat получает список индексов (с повторами)."""
    by: dict[str, list[int]] = defaultdict(list)
    for i, g in enumerate(groups):
        by[g].append(i)
    keys = list(by)
    if len(keys) < 2:
        return None
    rnd = random.Random(seed)
    vals = []
    for _ in range(n_boot):
        idx = [i for _ in keys for i in by[keys[rnd.randrange(len(keys))]]]
        v = stat(idx)
        if v is not None:
            vals.append(v)
    if len(vals) < 20:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[min(int(0.975 * len(vals)), len(vals) - 1)]
