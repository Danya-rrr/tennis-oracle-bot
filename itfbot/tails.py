"""backtest-tails: P(победа фаворитки) на хвостах «сильная против малоизвестной», Elo против Glicko-2, перекалибровка по
сегменту, признак разницы опыта, отбор по нижней границе разрыва (LCB) и риск снятия/неявки. Только измерение: модель,
вердикты и журналы не меняются.

Защита от утечки. Результат матча известен с known_by: точная дата — в день матча, ручная неделя ITF — через 13 дней;
строка Sackmann
(дата = понедельник недели турнира) — через 6 дней, у «Шлемов» и PM (две недели) — через 13; W/O — через 27, как в
cutoff.keep_wo. Прогноз — по состоянию только из матчей с known_by < start (start — самый ранний возможный день матча;
квалификация с датой недели — за 2 дня до даты строки). Ранние круги той же недели Sackmann в прогноз поздних кругов
не входят: это строже рабочего запуска. Каждый прогноз проверяется check_snapshot (snapshot_at < start),
нарушение — исключение.
Оговорка: known_by — правило по уровню, а не классы cutoff.CLASS_L (даты TML не по понедельникам, турниры с несколькими
датами); «будущий» результат мог бы войти только из матча того же турнира той же игроки — почти невозможно.

Разбиение: перекалибровка и признак опыта учатся только на [fit_from, eval_from), проверка — на [eval_from, …):
отрезки не пересекаются. Из проверки убираются пары, которые владелец уже видел (predictions.csv, core_log.csv): день
журнала ±3 против [start, known_by] матча; имена сравниваются точно (сырое имя журнала до слияния копий не совпадёт).
W/O в списке load_matches без уровня и круга: все считаются ITF основной сетки (смещает только раздел риска снятий).
"""
import argparse
import csv
import datetime
import heapq
import math
import os
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from . import reliability as rl
from . import config
from .cutoff import CLASS_L, import_class
from .dataquality import QUAL_ROUNDS
from .journals import predictions as _pred
from .glicko import RET_W, SCALE, Glicko2
from .ratings import Elo

EDGES = (0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00)
RET_K = 20.0              # сглаживание частоты снятий игрока к базовой (в матчах), не подбиралось
SACK_LAG, SACK_LAG_2W, WO_LAG, QUAL_EARLY = 6, 13, 27, 2   # дни до известного результата (см. выше)


class LeakageError(AssertionError):
    pass


def check_snapshot(snapshot_at: int, start: int) -> None:
    """Признаки матча с началом start (день) можно считать только по результатам, известным до него."""
    if snapshot_at >= start:
        raise LeakageError(f"snapshot_at {snapshot_at} >= start {start}")


def _ord(ymd: int) -> int:
    return datetime.date(ymd // 10000, ymd // 100 % 100, ymd % 100).toordinal()


@dataclass
class Event:
    start: int          # самый ранний возможный день матча (ординал)
    known_by: int       # день, когда результат точно известен
    w: str
    l: str
    surface: str
    ret: bool
    wo: bool
    qual: bool
    itf: bool
    week: str


@dataclass
class Row:
    """Оцененный матч; p* — P(победит та, что выиграла на деле)."""
    start: int
    week: str
    qual: bool
    ret: bool
    wo: bool
    pe: float
    pg: float
    gap: float          # μ победительницы − μ проигравшей (Glicko, внутренняя шкала)
    sd: float           # √(φw² + φl²)
    n_w: int
    n_l: int
    yrs_w: float
    yrs_l: float
    bad_w: int          # прежних снятий и неявок
    bad_l: int
    m_w: int            # прежних матчей, включая неявки
    m_l: int


def span(m: dict) -> tuple[int, int]:
    """(самый ранний день матча, день, когда результат точно известен), ординалы; правило — в начале модуля."""
    d = _ord(m["date"])
    if m["fs"]:
        cls = import_class(m.get("src", ""), m.get("date_precision"))
        lag = 0 if cls == "X" else CLASS_L[cls]
    else:
        lag = SACK_LAG_2W if m.get("lvl") in ("G", "PM") else SACK_LAG
    return d - (QUAL_EARLY if lag and m.get("rd") in QUAL_ROUNDS else 0), d + lag


def events(ms: Iterable[dict], wo: Iterable[tuple]) -> list[Event]:
    out = []
    for m in ms:
        if m["tour"] != "W":
            continue
        start, known_by = span(m)
        out.append(Event(start, known_by, m["w"], m["l"], m["surface"], bool(m["ret"]), False,
                         m.get("rd") in QUAL_ROUNDS, bool(m.get("itf")), _week(_ord(m["date"]))))
    for date, w, l, tour in wo:
        if tour == "W":
            d = _ord(int(date))
            out.append(Event(d, d + WO_LAG, w, l, "", False, True, False, True, _week(d)))
    out.sort(key=lambda e: e.start)
    return out


def _week(day: int) -> str:
    y, w, _ = datetime.date.fromordinal(day).isocalendar()
    return f"{y}-{w:02d}"


class State:
    """Elo, Glicko-2 и счётчики игроков; обновляется только через apply_known."""

    def __init__(self) -> None:
        self.elo, self.gl = Elo(), Glicko2()
        self.n: dict[str, int] = defaultdict(int)
        self.m: dict[str, int] = defaultdict(int)
        self.bad: dict[str, int] = defaultdict(int)
        self.first: dict[str, int] = {}
        self.snapshot_at = -1
        self._pending: list[tuple[int, int, Event]] = []
        self._seq = 0

    def push(self, e: Event) -> None:
        heapq.heappush(self._pending, (e.known_by, self._seq, e))
        self._seq += 1

    def apply_known(self, before: int) -> None:
        """Применить все результаты с known_by < before."""
        while self._pending and self._pending[0][0] < before:
            kb, _, e = heapq.heappop(self._pending)
            self.snapshot_at = max(self.snapshot_at, kb)
            self.m[e.w] += 1
            self.m[e.l] += 1
            if e.wo or e.ret:
                self.bad[e.l] += 1
            if e.wo:
                continue
            for p in (e.w, e.l):
                self.n[p] += 1
                self.first[p] = min(self.first.get(p, e.start), e.start)
            self.elo.update(e.w, e.l, e.surface, e.ret)
            self.gl.update(e.w, e.l, e.start, RET_W if e.ret else 1.0)

    def row(self, e: Event) -> Row:
        check_snapshot(self.snapshot_at, e.start)
        pe = self.elo.prob(e.w, e.l, e.surface)
        gap, lcb = self.gl.gap(e.w, e.l, e.start)
        yrs = {p: (e.start - self.first[p]) / 365.0 if p in self.first else 0.0 for p in (e.w, e.l)}
        return Row(e.start, e.week, e.qual, e.ret, e.wo, pe, self.gl.prob(e.w, e.l, e.start), gap, gap - lcb,
                   self.n[e.w], self.n[e.l], yrs[e.w], yrs[e.l], self.bad[e.w], self.bad[e.l], self.m[e.w], self.m[e.l])


def walk(evs: list[Event], keep: Callable[[Event], bool]) -> list[Row]:
    """Хронологический проход: по дням начала сначала применяются известные результаты, потом считаются прогнозы."""
    st, rows = State(), []
    i = 0
    while i < len(evs):
        day = evs[i].start
        st.apply_known(day)
        j = i
        while j < len(evs) and evs[j].start == day:
            if keep(evs[j]):
                rows.append(st.row(evs[j]))
            j += 1
        for e in evs[i:j]:
            st.push(e)
        i = j
    return rows


# ---------- ориентация на фаворитку ----------
@dataclass
class Fav:
    p: float            # P(фаворитка победит)
    y: int              # победила ли фаворитка
    n_fav: int
    n_dog: int
    yrs_fav: float
    yrs_dog: float
    lcb: float          # нижняя граница разрыва в пользу фаворитки (Glicko), внутренняя шкала
    gap: float
    week: str


def orient(r: Row, model: str, z: float = 1.0) -> Fav | None:
    p = r.pe if model == "elo" else r.pg
    if abs(p - 0.5) < 1e-9:
        return None
    if p > 0.5:
        return Fav(p, 1, r.n_w, r.n_l, r.yrs_w, r.yrs_l, r.gap - z * r.sd, r.gap, r.week)
    return Fav(1 - p, 0, r.n_l, r.n_w, r.yrs_l, r.yrs_w, -r.gap - z * r.sd, -r.gap, r.week)


def is_tail(f: Fav, tail_p: float, tail_n: int) -> bool:
    return f.p >= tail_p and f.n_dog < tail_n and f.n_fav >= tail_n


def exp_features(f: Fav, tail_n: int = 10) -> list[float]:
    """Логит P модели и разница опыта: log-матчей, дебютантка, 1–9 матчей, годы в туре (до 10)."""
    return [rl.logit(f.p), (math.log1p(min(f.n_fav, 200)) - math.log1p(min(f.n_dog, 200))) / 5.0,
            float(f.n_dog == 0), float(1 <= f.n_dog < tail_n), (min(f.yrs_fav, 10.0) - min(f.yrs_dog, 10.0)) / 10.0]


# ---------- риск снятия / неявки ----------
def ret_risk(bad_a: int, m_a: int, bad_b: int, m_b: int, base: float, k: float = RET_K) -> float:
    """P(матч не доигран: снятие или неявка любой из двух).
    Частота игрока сглажена к половине базовой частоты сегмента."""
    half = 1.0 - math.sqrt(max(1.0 - base, 0.0))
    ra = (bad_a + k * half) / (m_a + k)
    rb = (bad_b + k * half) / (m_b + k)
    return 1.0 - (1.0 - ra) * (1.0 - rb)


# ---------- журналы владельца (то, что уже видели) ----------
def was_seen(e: Event, seen: set[tuple[int, frozenset]]) -> bool:
    """Пара есть в журналах в любой день от начала матча до known_by (строка Sackmann датирована понедельником)."""
    pair = frozenset((e.w, e.l))
    return any((d, pair) in seen for d in range(e.start, max(e.known_by, e.start) + 1))


def seen_pairs(paths: Iterable[str] | None = None) -> set[tuple[int, frozenset]]:
    out = set()
    for path in paths if paths is not None else (_pred.PRED_LOG, config.CORE_LOG):
        if not os.path.exists(path):
            continue
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                try:
                    d = datetime.date.fromisoformat(r.get("match_day", "")).toordinal()
                except ValueError:
                    continue
                pair = frozenset((r.get("p1", ""), r.get("p2", "")))
                for k in range(-3, 4):
                    out.add((d + k, pair))
    return out


# ---------- отчёт ----------
def _pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:.1f}"


def _summary(p: list[float], y: list[int], weeks: list[str], edges: tuple[float, ...] = EDGES) -> str:
    if not p:
        return "нет данных"
    bins = rl.reliability(p, y, edges)
    ci = rl.block_bootstrap(weeks, lambda ix: sum(p[i] - y[i] for i in ix) / len(ix))
    ci_txt = f" [{_pct(ci[0])}; {_pct(ci[1])}]" if ci else ""
    return (f"n={len(p)}  прогноз {_pct(sum(p) / len(p))} %  факт {_pct(sum(y) / len(y))} %  смещение "
            f"{_pct((sum(p) - sum(y)) / len(p))} п.п.{ci_txt}  log loss {rl.log_loss(p, y):.4f}  "
            f"Brier {rl.brier(p, y):.4f}  "
            f"ECE {_pct(rl.ece(bins))} п.п.")


def _print_bins(p: list[float], y: list[int]) -> None:
    print("    корзина      n   прогноз   факт  [95 %]")
    for b in rl.reliability(p, y, EDGES):
        print(f"    {b.lo:.2f}–{b.hi:.2f} {b.n:6d}   {_pct(b.mean_p):>6}  {_pct(b.freq):>6}  "
              f"[{_pct(b.ci_lo)}; {_pct(b.ci_hi)}]")


def _ll_diff(pa: list[float], pb: list[float], y: list[int], weeks: list[str]) -> str:
    """Разница log loss (b − a) с 95 % блочным bootstrap по неделям; < 0 — b лучше."""
    def stat(ix: list[int]) -> float:
        return (rl.log_loss([pb[i] for i in ix], [y[i] for i in ix])
                - rl.log_loss([pa[i] for i in ix], [y[i] for i in ix]))
    d = rl.log_loss(pb, y) - rl.log_loss(pa, y)
    ci = rl.block_bootstrap(weeks, stat)
    return f"{d:+.4f}" + (f" [{ci[0]:+.4f}; {ci[1]:+.4f}]" if ci else "")


def _favs(rows: list[Row], model: str) -> list[Fav]:
    return [f for f in (orient(r, model) for r in rows if not r.wo and not r.ret) if f is not None]


def section_calibration(fit: list[Row], ev: list[Row], a: argparse.Namespace) -> None:
    print("\n=== 1. Калибровка P(победа фаворитки): Elo (рабочий) и Glicko-2 ===")
    done = [r for r in ev if not r.wo and not r.ret]
    tail_e = [r for r in done if (f := orient(r, "elo")) is not None and is_tail(f, a.tail_p, a.tail_n)]
    for name, rs in (("все матчи проверки", done), ("хвост по Elo", tail_e)):
        if rs:
            print(f"  Glicko-2 против Elo, {name}: Δ log loss P(победительница) "
                  f"{_ll_diff([r.pe for r in rs], [r.pg for r in rs], [1] * len(rs), [r.week for r in rs])} "
                  "(< 0 — Glicko лучше)")
    for model in ("elo", "glicko"):
        fs = _favs(ev, model)
        tail = [f for f in fs if is_tail(f, a.tail_p, a.tail_n)]
        summ = _summary([f.p for f in fs], [f.y for f in fs], [f.week for f in fs])
        print(f"\n  {model}: все матчи проверки   {summ}")
        print(f"  {model}: хвост (P ≥ {a.tail_p:.2f}, у слабой < {a.tail_n}, у фаворитки ≥ {a.tail_n})")
        print(f"    {_summary([f.p for f in tail], [f.y for f in tail], [f.week for f in tail])}")
        _print_bins([f.p for f in tail], [f.y for f in tail])
        _recalibrate(_favs(fit, model), tail, a)


def _recalibrate(fit_all: list[Fav], tail: list[Fav], a: argparse.Namespace) -> None:
    fit_tail = [f for f in fit_all if is_tail(f, a.tail_p, a.tail_n)]
    if len(fit_tail) < 200 or not tail:
        print(f"    перекалибровка: мало данных (обучение {len(fit_tail)})")
        return
    fp, fy = [f.p for f in fit_tail], [f.y for f in fit_tail]
    iso = rl.pav_fit(fp, fy)
    platt = rl.platt_fit(fp, fy)
    platt_all = rl.platt_fit([f.p for f in fit_all], [f.y for f in fit_all])
    p0, y, wk = [f.p for f in tail], [f.y for f in tail], [f.week for f in tail]
    print(f"    перекалибровка, обучение на хвосте отрезка подбора: n={len(fit_tail)}; Platt a={platt[0]:+.3f} "
          f"b={platt[1]:.3f}; глобальный Platt (все матчи подбора) a={platt_all[0]:+.3f} b={platt_all[1]:.3f}")
    for name, fn in (("изотонная (сегмент)", lambda q: rl.iso_apply(iso, q)),
                     ("Platt (сегмент)", lambda q: rl.platt_apply(platt, q)),
                     ("Platt (глобальный)", lambda q: rl.platt_apply(platt_all, q))):
        p1 = [fn(q) for q in p0]
        print(f"    после: {name:20s} {_summary(p1, y, wk)}")
        print(f"      Δ log loss к исходной {_ll_diff(p0, p1, y, wk)}")
        if name.startswith("изотонная"):
            _print_bins(p1, y)


def section_experience(fit: list[Row], ev: list[Row], a: argparse.Namespace) -> None:
    print("\n=== 2. Признак разницы опыта поверх Elo (логистическая регрессия на отрезке подбора, P ≥ 0.60) ===")
    fit_f = [f for f in _favs(fit, "elo") if f.p >= 0.60]
    tail = [f for f in _favs(ev, "elo") if is_tail(f, a.tail_p, a.tail_n)]
    if len(fit_f) < 500 or not tail:
        print("  мало данных")
        return
    beta = rl.logit_fit([exp_features(f, a.tail_n) for f in fit_f], [f.y for f in fit_f], l2=1.0)
    base = rl.logit_fit([[rl.logit(f.p)] for f in fit_f], [f.y for f in fit_f], l2=1.0)
    names = ("своб.", "logit P", "Δlog матчей", "слабая 0", "слабая 1–9", "Δлет в туре")
    print("  коэффициенты: " + ", ".join(f"{n} {b:+.3f}" for n, b in zip(names, beta)))
    y, wk = [f.y for f in tail], [f.week for f in tail]
    p_base = [rl.logit_predict(base, [rl.logit(f.p)]) for f in tail]
    p_exp = [rl.logit_predict(beta, exp_features(f, a.tail_n)) for f in tail]
    print(f"  хвост проверки, Elo + Platt по всем:  {_summary(p_base, y, wk)}")
    print(f"  хвост проверки, Elo + опыт:           {_summary(p_exp, y, wk)}")
    print(f"  Δ log loss (опыт − без опыта) {_ll_diff(p_base, p_exp, y, wk)}  (< 0 — признак помогает)")


def _paired_top_diff(fs: list[Fav], a_set: set[int], b_set: set[int]) -> str:
    """Заход в наборе a минус в наборе b; наборы почти совпадают, поэтому интервал — парный блочный bootstrap по неделям
    (недели пересэмплируются вместе для обоих наборов), а не два независимых интервала."""
    def stat(ix: list[int]) -> float | None:
        ya = [fs[i].y for i in ix if i in a_set]
        yb = [fs[i].y for i in ix if i in b_set]
        return sum(ya) / len(ya) - sum(yb) / len(yb) if ya and yb else None
    d = stat(list(range(len(fs))))
    ci = rl.block_bootstrap([f.week for f in fs], stat)
    common = len(a_set & b_set)
    return (f"разница захода (нижняя граница − точечный), парный bootstrap: {_pct(d)} п.п."
            + (f" [{_pct(ci[0])}; {_pct(ci[1])}]" if ci else "") + f"; общих пар {common} из {len(a_set)}")


def section_lcb(ev: list[Row], a: argparse.Namespace) -> None:
    print(f"\n=== 3. Отбор по нижней границе разрыва (Glicko-2, z = {a.z:g}) среди пар с P ≥ {a.tail_p:.2f} ===")
    fs = [f for f in (orient(r, "glicko", a.z) for r in ev if not r.wo and not r.ret) if f and f.p >= a.tail_p]
    if len(fs) < 50:
        print("  мало данных")
        return
    k = max(len(fs) // 5, 1)
    tops = {}
    for name, key in (("точечный разрыв", lambda f: f.gap), ("нижняя граница", lambda f: f.lcb)):
        order = sorted(range(len(fs)), key=lambda i: key(fs[i]), reverse=True)
        tops[name] = set(order[:k])
        top = [fs[i] for i in order[:k]]
        wins = sum(f.y for f in top)
        print(f"  верхние 20 % по «{name}»: n={len(top)}  прогноз {_pct(sum(f.p for f in top) / len(top))} %  "
              f"факт {_pct(wins / len(top))} %  у слабой < {a.tail_n} матчей: "
              f"{_pct(sum(f.n_dog < a.tail_n for f in top) / len(top))} %")
    print(f"  {_paired_top_diff(fs, tops['нижняя граница'], tops['точечный разрыв'])}")
    print("  порог нижней границы (пункты Glicko) -> пар, прогноз, факт [95 %]:")
    for thr in (0, 100, 200, 300, 400, 500):
        sel = [f for f in fs if f.lcb * SCALE >= thr]
        if sel:
            w = sum(f.y for f in sel)
            lo, hi = rl.wilson(w, len(sel))
            mean_p = _pct(sum(f.p for f in sel) / len(sel))
            print(f"    ≥ {thr:3d}: {len(sel):6d}  {mean_p:>5} %  {_pct(w / len(sel)):>5} %  "
                  f"[{_pct(lo)}; {_pct(hi)}]")


def section_ret(fit: list[Row], ev: list[Row]) -> None:
    print("\n=== 4. Риск снятия или неявки (матч не доигран) ===")
    base = {}
    for q in (False, True):
        rs = [r for r in fit if r.qual == q]
        base[q] = sum(r.ret or r.wo for r in rs) / len(rs) if rs else 0.0
    print(f"  базовая частота на отрезке подбора: основная сетка {_pct(base[False])} %, "
          f"квалификация {_pct(base[True])} %")
    if not ev:
        return
    p = [ret_risk(r.bad_w, r.m_w, r.bad_l, r.m_l, base[r.qual]) for r in ev]
    y = [int(r.ret or r.wo) for r in ev]
    p0 = [base[r.qual] for r in ev]
    wk = [r.week for r in ev]
    print(f"  проверка: {_summary(p, y, wk, (0.0, 0.02, 0.04, 0.06, 0.08, 0.10, 0.15, 1.0))}")
    print(f"  Δ log loss (риск игроков − только база) {_ll_diff(p0, p, y, wk)}")
    order = sorted(range(len(p)), key=lambda i: p[i])
    k10 = max(len(order) // 10, 1)
    groups = [(f"дециль {i + 1:2d}", order[i * k10:(i + 1) * k10 if i < 9 else len(order)]) for i in range(10)]
    for name, ix in (g for g in groups if g[1]):
        k = sum(y[i] for i in ix)
        lo, hi = rl.wilson(k, len(ix))
        print(f"  {name}: n={len(ix)}  прогноз {_pct(sum(p[i] for i in ix) / len(ix))} %  факт {_pct(k / len(ix))} % "
              f"[{_pct(lo)}; {_pct(hi)}]")


def backtest_tails_cmd(a: argparse.Namespace) -> None:
    from .data import load_training
    wo: list = []
    ms = load_training(wo_out=wo)
    evs = events(ms, wo)
    del ms
    fit_from, eval_from = _ord(a.fit_from), _ord(a.eval_from)
    seen = set() if a.keep_seen else seen_pairs()
    dropped = [0]

    def keep(e: Event) -> bool:
        if e.start < fit_from or not e.itf:
            return False
        # На границе отрезков исход ещё неизвестен для подбора. В историю он попадёт через apply_known.
        if e.start < eval_from <= e.known_by:
            return False
        if e.start >= eval_from and was_seen(e, seen):
            dropped[0] += 1
            return False
        return True
    rows = walk(evs, keep)
    fit = [r for r in rows if r.start < eval_from]
    ev = [r for r in rows if r.start >= eval_from]
    print(f"backtest-tails: ITF women, подбор {a.fit_from}–{a.eval_from} (n={len(fit)}), проверка с {a.eval_from} "
          f"(n={len(ev)}); убрано виденных владельцем пар: {dropped[0]}. База: {config.HERE}")
    print("Прогноз — по результатам, известным до начала матча (check_snapshot). Это измерение, не прибыльность.")
    section_calibration(fit, ev, a)
    section_experience(fit, ev, a)
    section_lcb(ev, a)
    section_ret(fit, ev)
