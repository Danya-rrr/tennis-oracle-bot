"""Перевірка гіпотези Core Engine на історії (навчання / підбір порогів / тест).
Ознаки — лише з результатів, відомих до можливого початку матчу (known); перед підбором і тестом — розрив EMBARGO."""
import argparse, math, sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from .backtests import load_history
from .config import CAT_NAMES, CF_NAMES, CORE_LINES, NO, NS, ODDS_HI, ODDS_LO, PRIO_DAYS, TENDENCY_K
from .core.distributions import (
    LM_EVAL_U, LM_GAIN, _cls, _core_fit, _lm_compare, _lm_fit, _lm_rows, _lo_step,
    core_bins_build, core_dist, core_market,
)
from .core.scoring import core_total
from .core.state import _date_shift, _lin, _me
from .known import EMBARGO, KnownCollector, train_hi, walk
from .util import _ll

VARIANTS = (("тільки Elo", (0, 1)), ("тільки PSR", (2, 3, 4, 14, 15)), ("Elo + PSR", (0, 1, 2, 3, 4, 14, 15)),
            ("усі ознаки", None))                                   # None = усі K ознак

# (корзини, мітка кешу, сила фаворитки, клас) -> ринки
Market = Callable[[list, int, float, int], dict | None]


@dataclass
class Setup:
    """Навчена частина: збирач ознак, межі періодів і ваги кожного варіанта моделі."""
    col: KnownCollector
    d1: int                                                          # початок підбору порогів
    d2: int                                                          # початок незалежного тесту
    itf_only: bool
    weights: dict[str, list[float] | None]

    @property
    def train_hi(self) -> int:
        return train_hi(self.d1)

    @property
    def tune_hi(self) -> int:
        """Результат матчу підбору має бути відомий до тесту."""
        return train_hi(self.d2)

    @property
    def full(self) -> list[float]:
        return self.weights["усі ознаки"]

    @property
    def elo(self) -> list[float]:
        return self.weights["тільки Elo"]


@dataclass
class Row:
    """Пара «сильна проти слабкої» після d1 з оцінкою за методологією."""
    test: bool
    share: float
    score: float
    excl: int                                                        # біти причин виключення
    total: float
    market: dict
    market_low: dict                                                 # песимістична оцінка
    stage: int
    weekday: int                                                     # -1 = точна дата невідома
    subs: list[float | None]


@dataclass
class Collected:
    rows: list[Row]
    calib: dict                                                      # (лінія, десяток) -> [n, сума прогнозів, факт]
    logloss: dict                                                    # (лінія, 0 = усі ознаки / 1 = Elo) -> сума
    n_logloss: int
    inconsistent: int


# ---------- перевірка гіпотези на історії: навчання / підбір порогів / незалежний тест ----------
def backtest_core_cmd(a: argparse.Namespace) -> None:
    setup = _prepare(a)
    _print_header(setup)
    _print_share_errors(setup, *_share_errors(setup))
    bins = core_bins_build(setup.col, setup.full, hi=setup.train_hi)
    elo_bins = core_bins_build(setup.col, setup.elo, hi=setup.train_hi)
    data = _collect(setup, bins, elo_bins, _market_cache())
    _print_logloss(data)
    tested = [r for r in data.rows if r.test]
    search = [r for r in tested if r.excl == 0 and r.share >= a.min_share]
    _print_calibration(data.calib)
    _print_selected(search, [r for r in search if r.score >= a.min_score], a)
    _print_by_share(tested)
    _print_by_score(search)
    _print_by_stage(search)
    _print_categories(search)
    _print_exclusions(tested, a.min_share, data.inconsistent)
    _print_threshold(data.rows, search, a)
    _print_line_models(setup, bins)
    _print_footer()


def _prepare(a: argparse.Namespace) -> Setup:
    """База -> ознаки -> ваги всіх варіантів з навчальної частини (результати, відомі до d1)."""
    wo = []
    matches = load_history(wo)
    nw = sum(1 for m in matches if m["tour"] == "W")
    if nw < 5000:
        sys.exit(f"Замало жіночих матчів у data/ ({nw}; потрібно від 5 000). Спершу: {_me()} download")
    dmax = matches[-1]["date"]
    d2 = a.eval_from or _date_shift(dmax, -365)
    d1 = a.tune_from or _date_shift(d2, -365)
    if not d1 < d2 <= dmax:
        sys.exit("Дати мають іти так: --tune-from < --eval-from <= остання дата в базі")
    itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
    col = KnownCollector(fit_before=train_hi(d1), with_scores=True, wo=wo, itf_only=itf_only)
    walk(matches, col.hook, k=TENDENCY_K, scale=1.0)
    weights = {nm: _core_fit(col.XtX, col.Xty, list(idx or range(col.K))) for nm, idx in VARIANTS}
    if weights["усі ознаки"] is None or weights["тільки Elo"] is None or col.nfit < 3000:
        sys.exit("Замало матчів до --tune-from, щоб навчити модель")
    return Setup(col, d1, d2, itf_only, weights)


def _share_errors(setup: Setup) -> tuple[dict[str, float], int]:
    """Сума квадратів похибки частки геймів на тесті для кожного варіанта і кількість матчів."""
    col, K = setup.col, setup.col.K
    se = {nm: 0.0 for nm, _ in VARIANTS}
    nt = 0
    for i in range(len(col.D)):
        if col.D[i] < setup.d2:
            continue
        xs = col.X[i * K:i * K + K]
        y = col.Y[i]
        nt += 1
        for nm, _ in VARIANTS:
            w = setup.weights[nm]
            if w:
                se[nm] += (min(max(sum(wk * xk for wk, xk in zip(w, xs)), -0.47), 0.47) - y) ** 2
    if nt < 300:
        sys.exit("У тестовому періоді замало матчів")
    return se, nt


def _print_header(setup: Setup) -> None:
    col, d1, d2 = setup.col, setup.d1, setup.d2
    print(f"Перевірка Core Engine на історії{' (лише ITF-рівень)' if setup.itf_only else ''}. Рядків: {len(col.D)}")
    print(f"  навчання: до {d1} ({col.nfit} матчів), фактично дати рядків раніше {setup.train_hi} | "
          f"підбір порогів: {d1}–{d2}, фактично раніше {setup.tune_hi} | незалежний тест: від {d2}")
    print(f"  Останні {EMBARGO} днів перед підбором і перед тестом пропущено: результати тих рядків могли бути ще невідомі.")
    print("  Модель і розподіли беруться ТІЛЬКИ з навчальної частини. Тест вона не бачила.")
    print("  Ознаки матчу — лише з результатів, відомих до його можливого початку "
          "(ранні раунди того ж тижня не входять).\n")


def _print_share_errors(setup: Setup, se: dict[str, float], nt: int) -> None:
    print(f"1) Чи додає щось PSR і профілі? Похибка прогнозу частки геймів на тесті "
          f"({nt} матчів), у п.п. (менше = краще):")
    for nm, _ in VARIANTS:
        print(f"     {nm:<12} {100 * math.sqrt(se[nm] / nt):.2f}")
    weights = ", ".join(f"{CF_NAMES[i]} {setup.full[i]:+.2f}" for i in range(setup.col.K))
    print("   Вага ознак у повній моделі: " + weights)


def _market_cache() -> Market:
    """Ринки зі схожих матчів із кешем за (мітка корзин, сила з кроком 0.005, клас)."""
    cache = {}

    def market(bins: list, tag: int, u: float, c: int) -> dict | None:
        key = (tag, int(u * 200 + 0.5), c)
        if key not in cache:
            d = core_dist(bins, key[1] / 200.0, c)
            cache[key] = core_market(d) if d else None
        return cache[key]

    return market


def _collect(setup: Setup, bins: list, elo_bins: list, market: Market) -> Collected:
    """Один прохід по матчах від d1: калібровка й log loss на тесті, оцінка пар «сильна проти слабкої»."""
    col, K = setup.col, setup.col.K
    out = Collected(rows=[], calib=defaultdict(lambda: [0, 0.0, 0]), logloss=defaultdict(float),
                    n_logloss=0, inconsistent=0)
    tune_hi = setup.tune_hi
    for i in range(len(col.D)):
        if col.D[i] < setup.d1 or tune_hi <= col.D[i] < setup.d2:
            continue
        xs = col.X[i * K:i * K + K]
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(setup.full, xs)), 0.03), 0.97)
        tot, gw, gl, w1, l1, na, nb, stg, itf, wd = col.O[i * NO:i * NO + NO]
        fav_w = s >= 0.5
        u = s if fav_w else 1.0 - s
        nf, nd = (na, nb) if fav_w else (nb, na)
        c = _cls(nf, nd)
        m_ = market(bins, 0, u, c)
        if m_ is None:
            continue
        test = col.D[i] >= setup.d2
        if test:
            sbk = 0.5 + sum(wk * xk for wk, xk in zip(setup.elo, xs))
            _score_probabilities(out, m_, market(elo_bins, 1, min(max(sbk, 1.0 - sbk), 0.95), 9), tot)
        sc = col.SC[i * NS:i * NS + NS]
        if not sc[0] or m_["sh"] < 0.58:
            continue
        if bool(sc[1]) != fav_w:
            out.inconsistent += 1
            continue
        ml = _lo_step(lambda v: market(bins, 0, v, c), u, (sc[9] / 100.0) ** 2, 0.0, m_["sh"]) or m_
        subs = _subscores(m_, sc)
        out.rows.append(Row(test, m_["sh"], core_total(subs), sc[10], tot, m_, ml, stg, wd, subs))
    return out


def _score_probabilities(out: Collected, full: dict, elo: dict | None, total: float) -> None:
    out.n_logloss += 1
    for L in (15.5, 16.5):
        p, yv = full["pu"][L], 1 if total < L else 0
        cc = out.calib[(L, min(int(p * 10), 9))]
        cc[0] += 1
        cc[1] += p
        cc[2] += yv
        out.logloss[(L, 0)] += _ll(p, yv)
        out.logloss[(L, 1)] += _ll(elo["pu"][L] if elo else 0.5, yv)


def _subscores(market: dict, sc: list[int]) -> list[float | None]:
    """Підоцінки категорій у порядку core_total; 255 = немає даних."""
    return [_lin(market["sh"], 0.58, 0.76), sc[2] / 100.0, sc[3] / 100.0, sc[4] / 100.0,
            None if sc[5] == 255 else sc[5] / 100.0, sc[6] / 100.0, None if sc[7] == 255 else sc[7] / 100.0, None,
            _lin(market["pu"][16.5], 0.35, 0.65), sc[8] / 100.0]


def _print_logloss(data: Collected) -> None:
    if data.n_logloss:
        print("   Те саме для самої ставки (log loss на тесті; 0.6931 = монетка, менше = краще):")
        for L in (15.5, 16.5):
            print(f"     менше {L:g}: тільки Elo {data.logloss[(L, 1)] / data.n_logloss:.4f} | "
                  f"усі ознаки {data.logloss[(L, 0)] / data.n_logloss:.4f}")


def _stat(rows: list[Row], L: float) -> tuple[float, float, float]:
    """(середній прогноз «менше L», фактична частка, стандартна похибка частки)."""
    k = len(rows)
    p = sum(r.market["pu"][L] for r in rows) / k
    y = sum(1 for r in rows if r.total < L) / k
    return p, y, math.sqrt(max(y * (1.0 - y), 1e-9) / k)


def _line(title: str, rows: list[Row], L: float = 16.5) -> None:
    if len(rows) < 30:
        print(f"     {title:<30} {len(rows):>6} | замало матчів")
        return
    p, y, se_ = _stat(rows, L)
    print(f"     {title:<30} {len(rows):>6} | прогноз {p:.1%} → факт {y:.1%} ±{1.96 * se_:.1%} | "
          f"у середньому {sum(r.total for r in rows) / len(rows):.1f} геймів")


def _print_calibration(calib: dict) -> None:
    print("\n2) Калібровка на тесті, усі матчі (якщо «прогноз» ≈ «факт», частотам можна вірити):")
    for L in (15.5, 16.5):
        print(f"   менше {L:g}:")
        for kk in range(10):
            cc = calib.get((L, kk))
            if cc and cc[0] >= 100:
                print(f"     прогноз {kk * 10:>2}–{kk * 10 + 10:<3}%: {cc[1] / cc[0]:.1%} "
                      f"→ факт {cc[2] / cc[0]:.1%}  (n={cc[0]})")


def _print_selected(search: list[Row], sel: list[Row], a: argparse.Namespace) -> None:
    print(f"\n3) Тест, пари «сильна проти слабкої» (фаворитка бере від {a.min_share:.0%} геймів, "
          f"без виключених): {len(search)}; з оцінкою від {a.min_score:.0f}: {len(sel)}")
    if len(sel) < 30:
        return
    print("   По лініях для відібраних. «Беззбитковий кеф» = нижче нього ставка мінусова навіть при такій частоті:")
    for L in CORE_LINES:
        p, y, _ = _stat(sel, L)
        pl = sum(min(r.market_low["pu"][L], r.market["pu"][L]) for r in sel) / len(sel)
        print(f"     менше {L:g}: прогноз {p:.1%} (песимістично {pl:.1%}) → факт {y:.1%} | "
              f"беззбитковий кеф після податку {a.tax:.0%}: {1 / max(y * (1 - a.tax), 1e-9):.2f}")
    p_hi, p_lo = 1.0 / (ODDS_LO * (1.0 - a.tax)), 1.0 / (ODDS_HI * (1.0 - a.tax))
    okl = [f"менше {L:g}" for L in CORE_LINES if _stat(sel, L)[1] > p_lo]
    print(f"   Пріоритетний кеф ставки {ODDS_LO:.2f}–{ODDS_HI:.2f}: щоб вийти в нуль, "
          f"при кефі {ODDS_HI:.2f} лінія має заходити в {p_lo:.0%} випадків, "
          f"при {ODDS_LO:.2f} в {p_hi:.0%}.")
    none = "жодна лінія. За кефами цього діапазону плюсу на таких матчах немає"
    print("   Серед відібраних матчів нижню планку беруть: " + (", ".join(okl) if okl else none)
          + ". Це середнє по відбору: для окремого матчу дивись картку.")


def _print_by_share(tested: list[Row]) -> None:
    print("   За розміром розриву (менше 16.5), щоб свідомо вибрати --min-share:")
    for lo, hi in ((0.58, 0.62), (0.62, 0.66), (0.66, 0.70), (0.70, 0.74), (0.74, 0.80), (0.80, 1.01)):
        _line(f"частка геймів {lo:.0%}–{min(hi, 1.0):.0%}", [r for r in tested if r.excl == 0 and lo <= r.share < hi])


def _print_by_score(search: list[Row]) -> None:
    print("\n4) Чи вища оцінка означає більше низьких тоталів? (тест, менше 16.5)")
    for lo, hi in ((0, 50), (50, 60), (60, 70), (70, 80), (80, 101)):
        _line(f"оцінка {lo}–{min(hi, 100)}", [r for r in search if lo <= r.score < hi])


def _print_by_stage(search: list[Row]) -> None:
    print("\n5) Дні тижня. У базі Sackmann є лише тиждень турніру, тому замість днів беремо стадію:")
    print("   кваліфікація і 1-й раунд ≈ неділя–середа, пізніші раунди ≈ четвер–неділя.")
    for code, nm in ((0, "кваліфікація"), (1, "1-й раунд основи"), (2, "пізніші раунди"), (3, "стадія невідома")):
        _line(nm, [r for r in search if r.stage == code])
    dated = [r for r in search if r.weekday >= 0]
    if len(dated) >= 60:
        _line("точні дати: Нд–Ср", [r for r in dated if r.weekday in PRIO_DAYS])
        _line("точні дати: Чт–Сб", [r for r in dated if r.weekday not in PRIO_DAYS])


def _print_categories(search: list[Row]) -> None:
    print("\n6) Які категорії оцінки несуть сигнал понад модель? Різниця «факт − прогноз» "
          "(менше 16.5) у нижній і верхній третині:")
    for ci in (1, 2, 3, 4, 5, 6, 9):
        vals = sorted(((r.subs[ci], r) for r in search if r.subs[ci] is not None), key=lambda t: t[0])
        if len(vals) < 150:
            continue
        k3 = len(vals) // 3
        res = []
        for part in (vals[:k3], vals[-k3:]):
            fact = sum(1 for _, r in part if r.total < 16.5) / len(part)
            res.append(fact - sum(r.market["pu"][16.5] for _, r in part) / len(part))
        print(f"     {CAT_NAMES[ci]:<22} нижня третина {100 * res[0]:+.1f} п.п. | "
              f"верхня третина {100 * res[1]:+.1f} п.п.")
    print("   Якщо у верхній третині плюс, а в нижній мінус, категорія додає інформацію. "
          "Якщо обидва біля нуля, вона вже врахована в моделі.")


def _print_exclusions(tested: list[Row], min_share: float, inconsistent: int) -> None:
    print("\n7) Що відсікають причини виключення (тест, менше 16.5):")
    for bi, nm in enumerate(("фаворитка майже невідома", "фаворитка не грала понад рік", "слабка не грала понад рік")):
        _line(nm, [r for r in tested if r.excl & (1 << bi) and r.share >= min_share])
    print(f"   рядків, де фаворитка за PSR і за повною моделлю різна (не оцінюються): {inconsistent}")


def _pick_threshold(tune: list[Row]) -> int:
    """Найнижчий поріг оцінки, вище якого на відрізку підбору не видно завищення; друкує кожен відрізок."""
    edges = (0, 40, 50, 60, 70, 80, 101)
    pick = 0
    for lo, hi in zip(edges[:-1], edges[1:]):
        sub = [r for r in tune if lo <= r.score < hi]
        if len(sub) < 100:
            print(f"     підбір, оцінка {lo}–{min(hi, 100)}: {len(sub)} матчів, замало")
            continue
        bad = False
        txt = []
        for L in (15.5, 16.5):
            p, y, se_ = _stat(sub, L)
            txt.append(f"менше {L:g}: {p:.1%} → {y:.1%}")
            bad = bad or (y - p < -0.02 and y - p < -1.3 * se_)
        if bad:
            pick = hi
        mark = "   ← модель завищує" if bad else ""
        print(f"     підбір, оцінка {lo}–{min(hi, 100)}: {len(sub):>5} | " + " | ".join(txt) + mark)
    return min(pick, 80)


def _print_threshold(rows: list[Row], search: list[Row], a: argparse.Namespace) -> None:
    print("\n8) Поріг оцінки. Шукаємо на середньому відрізку, "
          "де модель починає завищувати частоту, і перевіряємо на тесті.")
    pick = _pick_threshold([r for r in rows if not r.test and r.excl == 0 and r.share >= a.min_share])
    msc = a.min_score
    print(f"   Найнижчий поріг, вище якого завищення на підборі не видно: {pick}. Перевірка на незалежному тесті:")
    checks = [(f"оцінка від {pick} (з підбору)", pick)]
    if pick != msc:
        checks.append((f"оцінка від {msc:.0f} (зараз)", msc))
    for title, sc_ in checks:
        sub = [r for r in search if r.score >= sc_]
        if len(sub) >= 30:
            parts = []
            for L in (15.5, 16.5):
                p, y, se_ = _stat(sub, L)
                parts.append(f"менше {L:g}: {p:.1%} → {y:.1%} ±{1.96 * se_:.1%}")
            print(f"     {title:<28} {len(sub):>5} | " + " | ".join(parts))
    if pick != msc:
        print(f"   Щоб застосувати: додай до auto / core / card  --min-score {pick}")


def _print_line_models(setup: Setup, bins: list) -> None:
    tr9 = _lm_rows(setup.col, setup.full, hi=setup.train_hi)
    te9 = _lm_rows(setup.col, setup.full, lo=setup.d2, cap=0)
    b9 = _lm_fit(tr9)
    print(f"\n9) Окрема модель на кожну лінію проти частоти в схожих матчах "
          f"(тест, пари з очікуваною часткою від {LM_EVAL_U:.0%}).")
    if b9 is None or not te9:
        print("   замало матчів, щоб навчити моделі ліній")
        return
    for L, (n, l0, l1, p0, p1, y) in _lm_compare(te9, b9, bins).items():
        if l1 < l0 - LM_GAIN:
            verdict = "модель лінії точніша"
        else:
            verdict = "різниці немає" if abs(l1 - l0) <= LM_GAIN else "базовий метод точніший"
        print(f"     менше {L:g}: log loss {l0:.4f} → {l1:.4f} ({verdict})"
              f" | прогноз {p0:.1%} / {p1:.1%} → факт {y:.1%} (n={n})")
    print(f"   Бот вмикає модель лінії лише там, де вона точніша щонайменше на {LM_GAIN} "
          "(це вирішує build на останньому році бази).")
    print("   Пункти 2–8 пораховано базовим методом.")


def _print_footer() -> None:
    print("\nЩо з цього можна стверджувати: пункти 2–4 показують, чи модель чесно оцінює частоту низьких тоталів "
          "на даних, яких не бачила.")
    print("Чого НЕ можна: історичних кефів ITF у базі немає, тому прибуток тут не перевіряється. "
          "Про діапазон 1.43–2.00 є лише планка з пункту 3.")
    print(f"Їх перевіряє лише журнал реальних матчів з кефами: {_me()} core-review.")
