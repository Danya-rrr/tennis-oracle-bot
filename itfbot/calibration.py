"""Поправка вероятностей «меньше L геймов» по реальным результатам ITF 2026 (решение владельца 24.11.2026) и строки прогноза.

Это слой вывода и решение о ставке. Модель, распределения, оценка 0–100 и отбор (вердикты до КАНДИДАТ)
считаются по сырой P и не меняются. По P с поправкой считаются числа, которые бот показывает как прогноз (список
auto/core, Telegram, карточка card, журнал predictions.csv), и — по решению владельца 09.12.2026 — решение о ставке
в core_match: вердикт СТАВКА, EV, порог «от» в ev["lines"] и ev["bets"] (через need), ¼ Келли по пессимистичной P
с поправкой. Пороги правила те же. Ставкой становится только «меньше» на линиях .5 из CORE_LINES, кроме
NO_ADVICE_LINES: у форы, счёта 1-го сета и целых линий поправки нет, они показываются, но ok=False. В ev["lines"]
и ev["bets"] p/pl остаются сырыми (поправленные — bets "pc"/"plc"): вывод сам вызывает under/need на сырых p,
и поправка не применяется дважды. Текст строк — на русском.

Таблица KNOTS: изотонная регрессия факта «меньше L» на сырую вероятность модели (корзины по 0.05, стягивание к диагонали весом
20 наблюдений, кусочно-линейная между узлами). Данные: 2 330 пар «матч × линия 13.5–18.5», 1 116 матчей ITF Women
01–11.2026 (tools/odds_backtest.py --dump; модель без утечки — срез до дня матча).
Проверка без подгонки (подбор на 01–06.2026, тест на 07–11.2026), вероятности модели ≥ 60 %: средний прогноз 70.0 % ->
61.3 % при факте 61.8 %, Brier 0.2349 -> 0.2289; на всех парах Brier 0.2330 -> 0.2324.
Переподбор, когда накопится журнал predictions.csv: python3 tools/calib_fit.py predictions.csv
"""
import bisect, math

from . import market_ref as _ref

CAL_ID = "iso-2026-11-24"
KNOTS = ((0.000, 0.000), (0.071, 0.059), (0.125, 0.134), (0.184, 0.257), (0.229, 0.301), (0.280, 0.339), (0.326, 0.382),
         (0.377, 0.415), (0.425, 0.442), (0.476, 0.482), (0.524, 0.494), (0.596, 0.534), (0.695, 0.598), (0.774, 0.681),
         (0.840, 0.773), (0.921, 0.877), (0.968, 0.935), (1.000, 1.000))
_KX = [x for x, _ in KNOTS]
TABLE_LINES = (14.5, 15.5, 16.5, 17.5)   # линии таблицы; 13.5 не показывается: мало данных и расхождение большое
TABLE_MAX_ODDS = 5.0
LIVE_SCORES = ((0, 0), (1, 0), (0, 1), (2, 0), (1, 1), (0, 2), (2, 1), (1, 2), (3, 0), (0, 3))
NO_ADVICE_LINES = (18.5,)    # не советовать (в таблице вывода — с пометкой «ненадёжна», без ★; 29.11.2026) до проверки на журнале (решение владельца 26.11.2026): у кандидатов отбора на истории
                             # 01–11.2026 «меньше 18.5» заходило на 11 п.п. реже прогноза (106 матчей); отдельная поправка проверку
                             # по времени не прошла. В журнале predictions.csv линия остаётся (u18.5/m18.5/k18.5) для сравнения.


def under(p, knots=None):
    """Сырая P(меньше L) модели -> P с поправкой. None -> None."""
    if p is None:
        return None
    kn = knots or KNOTS
    kx = _KX if knots is None else [x for x, _ in kn]
    p = min(max(float(p), 0.0), 1.0)
    i = min(max(bisect.bisect_right(kx, p) - 1, 0), len(kn) - 2)
    (x0, y0), (x1, y1) = kn[i], kn[i + 1]
    return y0 + (p - x0) / (x1 - x0) * (y1 - y0) if x1 > x0 else y0


def fair(p):
    """Честный кэф без маржи и налога: 1/p."""
    return 1.0 / p if p and p > 0 else None


def need(p, pl, tax, edge=None):
    """Минимальный кэф для ставки «меньше» по правилу бота (config.CORE_MIN_EDGE: ожидаемо ≥ +10 % и не в минус по
    пессимистичной оценке), но с вероятностями с поправкой. Пороги правила те же, меняется только P. Тот же порог
    core_match кладёт в ev["lines"] и ev["bets"] и по нему решает СТАВКУ (09.12.2026). p, pl — сырые P модели.
    -> кэф или None."""
    from .config import CORE_MIN_EDGE
    e = CORE_MIN_EDGE if edge is None else edge
    pc, plc = under(p), under(min(pl, p))
    if not pc or not plc or plc <= 0.02:
        return None
    return max((1.0 + e) / (pc * (1.0 - tax)), 1.0 / (plc * (1.0 - tax)))


def over(p):
    """Сырая P(меньше L) -> P(больше L) с поправкой: то же событие с другой стороны (линии .5, возврата нет). None -> None."""
    return None if p is None else 1.0 - under(p)


def need_over(p, pl, tax):
    """Минимальный кэф для «больше» по тому же правилу, что need. p, pl — сырые P(меньше L) модели и песимистичная.
    Песимистичной оценки «больше» модель не считает: берётся тот же запас неопределённости в другую сторону (p + (p − pl)).
    ЭКСПЕРИМЕНТАЛЬНО: на реальных кэфах 01–11.2026 правило набрало лишь 7 ставок (выиграли 2) — не подтверждено."""
    from .config import CORE_MIN_EDGE
    pc, plc = over(p), over(min(1.0, p + (p - min(pl, p))))
    if not pc or not plc or plc <= 0.02:
        return None
    return max((1.0 + CORE_MIN_EDGE) / (pc * (1.0 - tax)), 1.0 / (plc * (1.0 - tax)))


def table(ev, tax):
    """Обе стороны по линиям TABLE_LINES и NO_ADVICE_LINES (решение владельца 29.11.2026): какую бы линию ни давала контора,
    видно, с какого кэфа её брать. -> [(линия, P меньше, мин. кэф или None, P больше, мин. кэф или None)], P с поправкой.
    Только показ: отбор, метки, экспрессы и лайв считаются по entries (сторона «меньше»)."""
    return [(L, under(p), need(p, pl, tax), over(p), need_over(p, pl, tax))
            for L, p, pl, _need in ev["lines"] if p is not None and pl is not None and L in TABLE_LINES + NO_ADVICE_LINES]


def real_price(ev: dict, L: float, k: float, tax: float) -> float | None:
    """Кэф из real_quote без налога конторы."""
    got = real_quote(ev, L, k, tax)
    return got[0] if got else None


def real_quote(ev: dict, L: float, k: float, tax: float) -> tuple[float, float] | None:
    """Фактический кэф «меньше L», который не ниже порога k (порог посчитан для налога tax). Источники: ev["bets"]
    (OddsPapi, --lines, --odds) и ev["real"] = [(линия, кэф, налог конторы)] — --quote в card; кэф конторы с другим
    налогом сравнивается после налога. -> (кэф конторы, её налог) или None."""
    got = [(b["odds"], tax) for b in ev.get("bets", ()) if b.get("kind") == "U" and b.get("key") == L and b.get("odds")]
    got += [(odds, t) for line, odds, t in ev.get("real", ()) if line == L]
    ok = [(odds * (1.0 - t), odds, t) for odds, t in got if odds * (1.0 - t) >= k * (1.0 - tax) - 1e-9]
    return max(ok)[1:] if ok else None


def advisable(ev: dict, L: float, p: float, k: float, tax: float) -> bool:
    """Можно ли советовать «меньше L» с порогом k: False — по таблице market_ref такого кэфа почти не бывает (выше p90)
    и фактического кэфа не ниже порога нет. Нет данных о рынке — советовать можно (с пометкой). p — сырая P модели."""
    return _ref.reachable(L, p, k) is not False or real_price(ev, L, k, tax) is not None


def market_note(ev: dict, L: float, p: float, k: float, tax: float, share: bool = False) -> str:
    """Что дают конторы на «меньше L» рядом с порогом k: «обычно p50, до p90» или «нет данных о рынке»
    (share=True добавляет долю матчей, где линию давали; в Telegram процентов нет — T-029)."""
    got = _ref.lookup(L, p)
    if got is None:
        part = _ref.LINE_SHARE.get(L) if share else None
        return "нет данных о рынке" + (f"; линия в {part:.0%} матчей" if part is not None else "")
    txt = f"обычно {got[0]:.2f}, до {got[1]:.2f}"
    real = real_quote(ev, L, k, tax) if _ref.reachable(L, p, k) is False else None
    if not real:
        return txt
    other = f" при налоге {real[1]:.0%}" if abs(real[1] - tax) > 1e-9 else ""      # иначе кэф ниже порога выглядит ошибкой
    return f"{txt}; сейчас есть @{real[0]:.2f}{other}"


def table_text(ev, tax):
    """Строки таблицы для консоли. «—»: такого кэфа не бывает (> TABLE_MAX_ODDS). У «меньше» с порогом — что обычно дают
    конторы (market_note); порог, которого почти не бывает, помечен словами и без ★."""
    from .config import ODDS_HI, ODDS_LO

    def side(name: str, p: float, k: float | None, bad: bool) -> str:
        if not k or k > TABLE_MAX_ODDS:
            return f"{name} {p:.0%} —"
        return f"{name} {p:.0%} от {k:.2f}{'★' if ODDS_LO <= k <= ODDS_HI and not bad else ''}"   # ★ на ненадёжной линии выглядела бы советом

    def under_side(L: float, pu: float, k: float | None, bad: bool) -> str:
        if not k or k > TABLE_MAX_ODDS:
            return side("меньше", pu, k, bad)
        note = market_note(ev, L, raw[L], k, tax, share=True)
        if advisable(ev, L, raw[L], k, tax):
            return f"{side('меньше', pu, k, bad)} ({note})"
        return f"{side('меньше', pu, k, True)} (такого кэфа почти не бывает: {note})"

    raw = {L: p for L, p, _pl, _n in ev["lines"]}
    out = []
    for L, pu, ku, po, ko in table(ev, tax):
        bad = L in NO_ADVICE_LINES
        head = f"{L:g}{' (ненадёжна)' if bad else ''}"
        out.append(f"{head}: {under_side(L, pu, ku, bad)} · {side('больше', po, ko, bad)}")
    return out


def entries(ev, tax, max_odds=5.0):
    """[(линия, минимальный кэф)] для строки «СТАВИТЬ»: только линии, где такой кэф реально бывает (≤ max_odds
    и advisable: не выше p90 рынка либо уже есть у конторы), самый низкий первым. NO_ADVICE_LINES не советуются."""
    out = []
    for L, p, pl, _need in ev["lines"]:
        if p is None or pl is None or L in NO_ADVICE_LINES:
            continue
        k = need(p, pl, tax)
        if k and k <= max_odds and under(p) >= 0.20 and advisable(ev, L, p, k, tax):
            out.append((L, k))
    return sorted(out, key=lambda t: t[1])


def _lg(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _sg(z):
    return 1.0 / (1.0 + math.exp(-z))


def live_needs(ev, tax, L, scores=LIVE_SCORES):
    """Минимальный кэф «меньше L» на ранних счетах 1-го сета (геймы фаворитки : соперницы).
    0:0 = предматчевый прогноз с поправкой; остальные счета — сдвиг в логит-шкале на столько, на сколько счёт меняет P(меньше L)
    в модели независимых геймов с вероятностью гейма = ожидаемая доля геймов фаворитки (dominance._p_under), отдельно для
    обычной и пессимистичной доли. Не проверено на данных по ходу сета (в базе только итоговые счета сетов). -> [(счёт, кэф|None)]."""
    from .config import CORE_MIN_EDGE
    from .dominance import _p_under
    row = next(((p, pl) for x, p, pl, _n in ev["lines"] if x == L and p is not None and pl is not None), None)
    if row is None:
        return []
    p0, pl0 = row
    sh, shl = ev["share"], min(ev.get("share_lo") or ev["share"], ev["share"])
    base, base_l = _p_under(sh, 0, 0, 0, 0, 0, L), _p_under(shl, 0, 0, 0, 0, 0, L)
    zc, zl = _lg(under(p0)), _lg(under(min(pl0, p0)))
    out = []
    for a, b in scores:
        pc = _sg(zc + _lg(_p_under(sh, 0, 0, 0, a, b, L)) - _lg(base))
        plc = _sg(zl + _lg(_p_under(shl, 0, 0, 0, a, b, L)) - _lg(base_l))
        k = max((1.0 + CORE_MIN_EDGE) / (pc * (1.0 - tax)), 1.0 / (plc * (1.0 - tax))) if plc > 0.02 else None
        out.append((f"{a}:{b}", k))
    return out


def live_line(ev, tax):
    """Линия для лайв-таблицы: первая «СТАВИТЬ» из диапазона 1.43–2.00, иначе ближайшая к 65 % среди линий, чей
    предматчевый порог не выше TABLE_MAX_ODDS и в конторах бывает (advisable). Таких нет — None."""
    from .config import ODDS_HI, ODDS_LO
    en = entries(ev, tax)
    pri = [L for L, k in en if ODDS_LO <= k <= ODDS_HI]
    if pri:
        return max(pri)
    rest = {}
    for L, p, pl, _n in ev["lines"]:
        if p is None or pl is None or L in NO_ADVICE_LINES:
            continue
        k = need(p, pl, tax)
        if k and k <= TABLE_MAX_ODDS and advisable(ev, L, p, k, tax):
            rest[L] = under(p)
    return main_line(rest)


def brief(ev, tax):
    """Строки прогноза для консоли: таблица «меньше / больше» (шанс и с какого кэфа ставить), лайв,
    кэфы конторы (если есть) с ожидаемым результатом после налога по исправленной вероятности."""
    rows = table_text(ev, tax)
    if not rows:
        return ["прогноза на тотал нет"]
    out = ["тотал — шанс и с какого кэфа ставить (кэф ниже порога — не ставить; «больше» на истории не проверено; "
           "«обычно X, до Y» — кэфы «меньше» в конторах: половина и 9 из 10 матчей не выше):"]
    out += ["  " + ln for ln in rows]
    L = live_line(ev, tax)
    lv = [(s, k) for s, k in live_needs(ev, tax, L) if k and k <= 5.0] if L is not None and "share" in ev else []
    if len(lv) > 1:
        out.append(f"ЛАЙВ <{L:g} (счёт 1-го сета фаворитка:соперница): " + " · ".join(f"{s} от {k:.2f}" for s, k in lv))
    pc_by = {L: pc for L, _p, pc in ((L, p, under(p)) for L, p, _pl, _n in ev["lines"] if p is not None)}
    qs = [b for b in ev.get("bets", []) if b["kind"] == "U" and b["key"] in pc_by]
    if qs:
        src = (ev.get("meta") or {}).get("src") or "контора"
        out.append(f"кэфы {src}: " + " · ".join(f"<{b['key']:g} @{b['odds']:.2f} → {100 * (pc_by[b['key']] * b['odds'] * (1 - tax) - 1):+.0f}%"
                                               for b in qs) + f" (после налога {tax:.0%})")
    return out


def main_line(row_p):
    """{линия: p с поправкой} -> линия, ближайшая к 65 % (главная для разбора «зашло / не зашло»)."""
    if not row_p:
        return None
    return min(row_p, key=lambda L: (abs(row_p[L] - 0.65), L))
