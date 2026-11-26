"""Перевірка гіпотези Core Engine на історії (навчання / підбір порогів / тест)."""
import math, sys
from collections import defaultdict

from .config import CAT_NAMES, CF_NAMES, CORE_LINES, NO, NS, ODDS_HI, ODDS_LO, PRIO_DAYS, TENDENCY_K
from .core.distributions import (
    CoreCollector, LM_EVAL_U, LM_GAIN, _cls, _core_fit, _lm_compare, _lm_fit, _lm_rows, _lo_step,
    core_bins_build, core_dist, core_market,
)
from .core.scoring import core_total
from .core.state import _date_shift, _lin, _me
from .data import load_matches
from .ratings import walk
from .util import _ll


# ---------- перевірка гіпотези на історії: навчання / підбір порогів / незалежний тест ----------
def backtest_core_cmd(a):
    wo = []
    matches = load_matches(wo_out=wo)
    nw = sum(1 for m in matches if m["tour"] == "W")
    if nw < 5000:
        sys.exit(f"Замало жіночих матчів у data/ ({nw}; потрібно від 5 000). Спершу: {_me()} download")
    dmax = matches[-1]["date"]
    d2 = a.eval_from or _date_shift(dmax, -365)
    d1 = a.tune_from or _date_shift(d2, -365)
    if not d1 < d2 <= dmax:
        sys.exit("Дати мають іти так: --tune-from < --eval-from <= остання дата в базі")
    itf_only = sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000
    col = CoreCollector(fit_before=d1, with_scores=True, wo=wo, itf_only=itf_only)
    walk(matches, col.hook, k=TENDENCY_K, scale=1.0)
    K, n = col.K, len(col.D)
    variants = [("тільки Elo", [0, 1]), ("тільки PSR", [2, 3, 4, 14, 15]), ("Elo + PSR", [0, 1, 2, 3, 4, 14, 15]), ("усі ознаки", list(range(K)))]
    W = {nm: _core_fit(col.XtX, col.Xty, idx) for nm, idx in variants}
    wf, wb = W["усі ознаки"], W["тільки Elo"]
    if wf is None or wb is None or col.nfit < 3000:
        sys.exit("Замало матчів до --tune-from, щоб навчити модель")
    print(f"Перевірка Core Engine на історії{' (лише ITF-рівень)' if itf_only else ''}. Рядків: {n}")
    print(f"  навчання: до {d1} ({col.nfit} матчів) | підбір порогів: {d1}–{d2} | незалежний тест: від {d2}")
    print("  Модель і розподіли беруться ТІЛЬКИ з навчальної частини. Тест вона не бачила.\n")
    se = {nm: 0.0 for nm, _ in variants}
    nt = 0
    for i in range(n):
        if col.D[i] < d2:
            continue
        b = i * K
        xs = col.X[b:b + K]
        y = col.Y[i]
        nt += 1
        for nm, _ in variants:
            w = W[nm]
            if w:
                se[nm] += (min(max(sum(wk * xk for wk, xk in zip(w, xs)), -0.47), 0.47) - y) ** 2
    if nt < 300:
        sys.exit("У тестовому періоді замало матчів")
    print(f"1) Чи додає щось PSR і профілі? Похибка прогнозу частки геймів на тесті ({nt} матчів), у п.п. (менше = краще):")
    for nm, _ in variants:
        print(f"     {nm:<12} {100 * math.sqrt(se[nm] / nt):.2f}")
    print("   Вага ознак у повній моделі: " + ", ".join(f"{CF_NAMES[i]} {wf[i]:+.2f}" for i in range(K)))
    bins = core_bins_build(col, wf, hi=d1)
    bbook = core_bins_build(col, wb, hi=d1)
    cache = {}

    def mk_(bn, tag, u, c):
        key = (tag, int(u * 200 + 0.5), c)
        if key not in cache:
            d = core_dist(bn, key[1] / 200.0, c)
            cache[key] = core_market(d) if d else None
        return cache[key]

    cal = defaultdict(lambda: [0, 0.0, 0])
    ll = defaultdict(float)
    nll = incons = 0
    R = []
    for i in range(n):
        if col.D[i] < d1:
            continue
        b = i * K
        xs = col.X[b:b + K]
        s = min(max(0.5 + sum(wk * xk for wk, xk in zip(wf, xs)), 0.03), 0.97)
        o = i * NO
        tot, gw, gl, w1, l1, na, nb, stg, itf, wd = col.O[o:o + NO]
        fav_w = s >= 0.5
        u = s if fav_w else 1.0 - s
        nf, nd = (na, nb) if fav_w else (nb, na)
        c = _cls(nf, nd)
        m_ = mk_(bins, 0, u, c)
        if m_ is None:
            continue
        test = col.D[i] >= d2
        if test:
            sbk = 0.5 + sum(wk * xk for wk, xk in zip(wb, xs))
            mb = mk_(bbook, 1, min(max(sbk, 1.0 - sbk), 0.95), 9)
            nll += 1
            for L in (15.5, 16.5):
                p, yv = m_["pu"][L], 1 if tot < L else 0
                cc = cal[(L, min(int(p * 10), 9))]
                cc[0] += 1
                cc[1] += p
                cc[2] += yv
                ll[(L, 0)] += _ll(p, yv)
                ll[(L, 1)] += _ll(mb["pu"][L] if mb else 0.5, yv)
        j = i * NS
        sc = col.SC[j:j + NS]
        if not sc[0] or m_["sh"] < 0.58:
            continue
        if bool(sc[1]) != fav_w:
            incons += 1
            continue
        ml = _lo_step(lambda v: mk_(bins, 0, v, c), u, (sc[9] / 100.0) ** 2, 0.0, m_["sh"]) or m_
        subs = [_lin(m_["sh"], 0.58, 0.76), sc[2] / 100.0, sc[3] / 100.0, sc[4] / 100.0, None if sc[5] == 255 else sc[5] / 100.0,
                sc[6] / 100.0, None if sc[7] == 255 else sc[7] / 100.0, None, _lin(m_["pu"][16.5], 0.35, 0.65), sc[8] / 100.0]
        R.append((test, m_["sh"], core_total(subs), sc[10], tot, m_, ml, stg, wd, subs))
    if nll:
        print("   Те саме для самої ставки (log loss на тесті; 0.6931 = монетка, менше = краще):")
        for L in (15.5, 16.5):
            print(f"     менше {L:g}: тільки Elo {ll[(L, 1)] / nll:.4f} | усі ознаки {ll[(L, 0)] / nll:.4f}")
    msh, msc = a.min_share, a.min_score

    def stat(sub, L):
        k = len(sub)
        p = sum(r[5]["pu"][L] for r in sub) / k
        y = sum(1 for r in sub if r[4] < L) / k
        return p, y, math.sqrt(max(y * (1.0 - y), 1e-9) / k)

    def line(title, sub, L=16.5):
        if len(sub) < 30:
            print(f"     {title:<30} {len(sub):>6} | замало матчів")
            return
        p, y, se_ = stat(sub, L)
        print(f"     {title:<30} {len(sub):>6} | прогноз {p:.1%} → факт {y:.1%} ±{1.96 * se_:.1%} | у середньому {sum(r[4] for r in sub) / len(sub):.1f} геймів")

    print("\n2) Калібровка на тесті, усі матчі (якщо «прогноз» ≈ «факт», частотам можна вірити):")
    for L in (15.5, 16.5):
        print(f"   менше {L:g}:")
        for kk in range(10):
            cc = cal.get((L, kk))
            if cc and cc[0] >= 100:
                print(f"     прогноз {kk * 10:>2}–{kk * 10 + 10:<3}%: {cc[1] / cc[0]:.1%} → факт {cc[2] / cc[0]:.1%}  (n={cc[0]})")
    T = [r for r in R if r[0]]
    search = [r for r in T if r[3] == 0 and r[1] >= msh]
    sel = [r for r in search if r[2] >= msc]
    print(f"\n3) Тест, пари «сильна проти слабкої» (фаворитка бере від {msh:.0%} геймів, без виключених): {len(search)}; з оцінкою від {msc:.0f}: {len(sel)}")
    if len(sel) >= 30:
        print("   По лініях для відібраних. «Беззбитковий кеф» = нижче нього ставка мінусова навіть при такій частоті:")
        for L in CORE_LINES:
            p, y, _ = stat(sel, L)
            pl = sum(min(r[6]["pu"][L], r[5]["pu"][L]) for r in sel) / len(sel)
            print(f"     менше {L:g}: прогноз {p:.1%} (песимістично {pl:.1%}) → факт {y:.1%} | беззбитковий кеф після податку {a.tax:.0%}: {1 / max(y * (1 - a.tax), 1e-9):.2f}")
        p_hi, p_lo = 1.0 / (ODDS_LO * (1.0 - a.tax)), 1.0 / (ODDS_HI * (1.0 - a.tax))
        okl = [f"менше {L:g}" for L in CORE_LINES if stat(sel, L)[1] > p_lo]
        print(f"   Пріоритетний кеф ставки {ODDS_LO:.2f}–{ODDS_HI:.2f}: щоб вийти в нуль, при кефі {ODDS_HI:.2f} лінія має заходити в {p_lo:.0%} випадків, "
              f"при {ODDS_LO:.2f} в {p_hi:.0%}.")
        print("   Серед відібраних матчів нижню планку беруть: " + (", ".join(okl) if okl else "жодна лінія. За кефами цього діапазону плюсу на таких матчах немає")
              + ". Це середнє по відбору: для окремого матчу дивись картку.")
    print("   За розміром розриву (менше 16.5), щоб свідомо вибрати --min-share:")
    for lo, hi in ((0.58, 0.62), (0.62, 0.66), (0.66, 0.70), (0.70, 0.74), (0.74, 0.80), (0.80, 1.01)):
        line(f"частка геймів {lo:.0%}–{min(hi, 1.0):.0%}", [r for r in T if r[3] == 0 and lo <= r[1] < hi])
    print("\n4) Чи вища оцінка означає більше низьких тоталів? (тест, менше 16.5)")
    for lo, hi in ((0, 50), (50, 60), (60, 70), (70, 80), (80, 101)):
        line(f"оцінка {lo}–{min(hi, 100)}", [r for r in search if lo <= r[2] < hi])
    print("\n5) Дні тижня. У базі Sackmann є лише тиждень турніру, тому замість днів беремо стадію:")
    print("   кваліфікація і 1-й раунд ≈ неділя–середа, пізніші раунди ≈ четвер–неділя.")
    for code, nm in ((0, "кваліфікація"), (1, "1-й раунд основи"), (2, "пізніші раунди"), (3, "стадія невідома")):
        line(nm, [r for r in search if r[7] == code])
    wdr = [r for r in search if r[8] >= 0]
    if len(wdr) >= 60:
        line("точні дати: Нд–Ср", [r for r in wdr if r[8] in PRIO_DAYS])
        line("точні дати: Чт–Сб", [r for r in wdr if r[8] not in PRIO_DAYS])
    print("\n6) Які категорії оцінки несуть сигнал понад модель? Різниця «факт − прогноз» (менше 16.5) у нижній і верхній третині:")
    for ci in (1, 2, 3, 4, 5, 6, 9):
        vals = sorted(((r[9][ci], r) for r in search if r[9][ci] is not None), key=lambda t: t[0])
        if len(vals) < 150:
            continue
        k3 = len(vals) // 3
        res = []
        for part in (vals[:k3], vals[-k3:]):
            res.append(sum(1 for _, r in part if r[4] < 16.5) / len(part) - sum(r[5]["pu"][16.5] for _, r in part) / len(part))
        print(f"     {CAT_NAMES[ci]:<22} нижня третина {100 * res[0]:+.1f} п.п. | верхня третина {100 * res[1]:+.1f} п.п.")
    print("   Якщо у верхній третині плюс, а в нижній мінус, категорія додає інформацію. Якщо обидва біля нуля, вона вже врахована в моделі.")
    print("\n7) Що відсікають причини виключення (тест, менше 16.5):")
    for bi, nm in enumerate(("фаворитка майже невідома", "фаворитка не грала понад рік", "слабка не грала понад рік")):
        line(nm, [r for r in T if r[3] & (1 << bi) and r[1] >= msh])
    print(f"   рядків, де фаворитка за PSR і за повною моделлю різна (не оцінюються): {incons}")
    print("\n8) Поріг оцінки. Шукаємо на середньому відрізку, де модель починає завищувати частоту, і перевіряємо на тесті.")
    U = [r for r in R if not r[0] and r[3] == 0 and r[1] >= msh]
    edges = (0, 40, 50, 60, 70, 80, 101)
    pick = 0
    for lo, hi in zip(edges[:-1], edges[1:]):
        sub = [r for r in U if lo <= r[2] < hi]
        if len(sub) < 100:
            print(f"     підбір, оцінка {lo}–{min(hi, 100)}: {len(sub)} матчів, замало")
            continue
        bad = False
        txt = []
        for L in (15.5, 16.5):
            p, y, se_ = stat(sub, L)
            txt.append(f"менше {L:g}: {p:.1%} → {y:.1%}")
            bad = bad or (y - p < -0.02 and y - p < -1.3 * se_)
        if bad:
            pick = hi
        print(f"     підбір, оцінка {lo}–{min(hi, 100)}: {len(sub):>5} | " + " | ".join(txt) + ("   ← модель завищує" if bad else ""))
    pick = min(pick, 80)
    print(f"   Найнижчий поріг, вище якого завищення на підборі не видно: {pick}. Перевірка на незалежному тесті:")
    for title, sc_ in ((f"оцінка від {pick} (з підбору)", pick),) + (((f"оцінка від {msc:.0f} (зараз)", msc),) if pick != msc else ()):
        sub = [r for r in search if r[2] >= sc_]
        if len(sub) >= 30:
            parts = []
            for L in (15.5, 16.5):
                p, y, se_ = stat(sub, L)
                parts.append(f"менше {L:g}: {p:.1%} → {y:.1%} ±{1.96 * se_:.1%}")
            print(f"     {title:<28} {len(sub):>5} | " + " | ".join(parts))
    if pick != msc:
        print(f"   Щоб застосувати: додай до auto / core / card  --min-score {pick}")
    tr9, te9 = _lm_rows(col, wf, hi=d1), _lm_rows(col, wf, lo=d2, cap=0)
    b9 = _lm_fit(tr9)
    print(f"\n9) Окрема модель на кожну лінію проти частоти в схожих матчах (тест, пари з очікуваною часткою від {LM_EVAL_U:.0%}).")
    if b9 is None or not te9:
        print("   замало матчів, щоб навчити моделі ліній")
    else:
        for L, (n, l0, l1, p0, p1, y) in _lm_compare(te9, b9, bins).items():
            print(f"     менше {L:g}: log loss {l0:.4f} → {l1:.4f} ({'модель лінії точніша' if l1 < l0 - LM_GAIN else 'різниці немає' if abs(l1 - l0) <= LM_GAIN else 'базовий метод точніший'})"
                  f" | прогноз {p0:.1%} / {p1:.1%} → факт {y:.1%} (n={n})")
        print(f"   Бот вмикає модель лінії лише там, де вона точніша щонайменше на {LM_GAIN} (це вирішує build на останньому році бази).")
        print("   Пункти 2–8 пораховано базовим методом.")
    print("\nЩо з цього можна стверджувати: пункти 2–4 показують, чи модель чесно оцінює частоту низьких тоталів на даних, яких не бачила.")
    print("Чого НЕ можна: історичних кефів ITF у базі немає, тому прибуток тут не перевіряється. Про діапазон 1.43–2.00 є лише планка з пункту 3.")
    print(f"Їх перевіряє лише журнал реальних матчів з кефами: {_me()} core-review.")
