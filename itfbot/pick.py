"""Прогноз без кэфов для Telegram (решение владельца 08.12.2026): главный выбор, рейтинг надёжности данных пары,
медиана по распределениям core/markets.compute.

Только слой показа: отбор, оценка 0–100, вердикты и правило ставки не меняются. Рейтинг — надёжность ДАННЫХ о паре
(сколько матчей, насколько свежие, точно ли найдены имена), а не вероятность захода и не оценка ev["score"].
Пороги и веса — в config (PICK_*, REL_*). Тексты — на русском."""
from . import calibration as _cal
from .config import (
    PICK_HCP_MIN, PICK_HIGH_LINES, PICK_LOW_LINES, PICK_P, PICK_TOP_MASS, REL_BLUE_DOG_N, REL_BLUE_W, REL_FRESH_DAYS,
    REL_GREEN, REL_N_FULL, REL_NEFF_FULL, REL_PENALTY, REL_YELLOW,
)
from .junior import adult_dog_n

GREEN, YELLOW, BLUE, RED = "🟢", "🟡", "🔵", "🔴"
COLORS = (GREEN, YELLOW, BLUE, RED)          # порядок груп: в Telegram при избытке, в pred-review
_PARTICLES = ("de", "el", "da", "di", "van", "von", "le", "la", "dos", "del", "du")
_EPS = 1e-12


def short(name: str) -> str:
    """'Katarina Zavatska' -> 'Zavatska'; 'Kraljevic N. W.' -> 'Kraljevic'; 'Noemy De Bessa' -> 'De Bessa'."""
    t = str(name).split()
    if not t:
        return str(name)
    if any(x.endswith(".") for x in t):
        return t[0]
    if len(t) > 2 and t[-2].lower() in _PARTICLES:
        return " ".join(t[-2:])
    return t[-1]


# ---------- медиана и самый узкий отрезок ----------
def _items(h: dict) -> list[tuple[int, float]]:
    items = sorted((int(k), float(v)) for k, v in h.items() if v > 0)
    if not items:
        raise ValueError("пустое распределение")
    return items


def median(h: dict[int, float]) -> int:
    """Медиана распределения {целое: вероятность}: наименьшее k, где накопленная масса ≥ половины всей массы."""
    items = _items(h)
    half = sum(v for _k, v in items) / 2.0
    acc = 0.0
    for k, v in items:
        acc += v
        if acc >= half - _EPS:
            return k
    return items[-1][0]


def top_range(h: dict[int, float], mass: float = PICK_TOP_MASS) -> tuple[int, int]:
    """Самый узкий отрезок целых [a, b], содержащий медиану, с долей массы ≥ mass. При равной ширине — с большей
    массой, затем ближе к медиане, затем левее. Концы — значения с ненулевой вероятностью."""
    items = _items(h)
    need = min(max(mass, 0.0), 1.0) * sum(v for _k, v in items) - _EPS
    med = median(h)
    best = None
    for i in range(len(items)):
        if items[i][0] > med:
            break
        acc = 0.0
        for j in range(i, len(items)):
            acc += items[j][1]
            if items[j][0] >= med and acc >= need:   # первый такой j — самый узкий отрезок от items[i] с медианой
                a, b = items[i][0], items[j][0]
                key = (b - a, -acc, abs(a + b - 2 * med), a)
                if best is None or key < best[0]:
                    best = (key, a, b)
                break
    return best[1], best[2]


# ---------- главный выбор ----------
def _total_under(ev: dict, L: float) -> float | None:
    """Сырая P(тотал < L) по основному распределению тоталов (mk["d"]["T"]) или None."""
    T = ((ev.get("mk") or {}).get("d") or {}).get("T")
    if not T:
        return None
    return sum(v for t, v in T.items() if int(t) < L)


def _under_pick(L: float, p: float | None) -> tuple[str, str, float] | None:
    """«Меньше L» по сырой P с поправкой calibration, если набран PICK_P; линии NO_ADVICE_LINES не берутся."""
    if p is None or L in _cal.NO_ADVICE_LINES or _cal.under(p) < PICK_P:
        return None
    return f"U{L:g}", f"меньше {L:g}", _cal.under(p)


def _low_under(ev: dict) -> tuple[str, str, float] | None:
    """Самое низкое «меньше L» из PICK_LOW_LINES."""
    raw = {L: p for L, p, _pl, _n in ev.get("lines") or () if p is not None}
    return next((pk for L in PICK_LOW_LINES if (pk := _under_pick(L, raw.get(L)))), None)


def _high_under(ev: dict) -> tuple[str, str, float] | None:
    """Самое низкое «меньше L» из PICK_HIGH_LINES (сырая P из распределения тоталов)."""
    return next((pk for L in PICK_HIGH_LINES if (pk := _under_pick(L, _total_under(ev, L)))), None)


def handicap_pick(ev: dict) -> tuple[str, str, float] | None:
    """Самая большая фора фаворитки от PICK_HCP_MIN с P ≥ PICK_P (расклад ev["full"], без calibration)."""
    full = ev.get("full")
    if not full:
        return None
    hcp, fav = full[0]["hcp"], short(ev.get("fav", ""))
    return next(((f"H{h:g}", f"{fav} −{h:g} по геймам", hcp[h])
                 for h in sorted((h for h in hcp if h >= PICK_HCP_MIN), reverse=True) if hcp[h] >= PICK_P), None)


def _win_pick(ev: dict) -> tuple[str, str, float] | None:
    full = ev.get("full")
    pw = full[0]["pw"] if full else (ev.get("mk") or {}).get("pw")
    if pw is None or min(pw, 0.99) < PICK_P:
        return None
    return "W", f"победа {short(ev.get('fav', ''))}", min(pw, 0.99)


def main_pick(ev: dict) -> tuple[str, str, float] | None:
    """(код, текст, P) первого рынка с P ≥ PICK_P, по порядку: самое низкое «меньше L» из PICK_LOW_LINES; фора
    фаворитки (handicap_pick); самое низкое «меньше L» из PICK_HIGH_LINES; победа фаворитки. Ничего не набрало порога —
    None. Именно этот выбор пишется в журнал."""
    return _low_under(ev) or handicap_pick(ev) or _high_under(ev) or _win_pick(ev)


def shown_picks(ev: dict) -> list[tuple[str, str, float]]:
    """Главный выбор для чата: фора и низкое «меньше» (что из них набрало PICK_P); нет ни того ни другого — выбор
    журнала (высокое «меньше» или победа). Выбор журнала (main_pick) всегда среди показанных."""
    got = [pk for pk in (handicap_pick(ev), _low_under(ev)) if pk]
    only = None if got else main_pick(ev)
    return got or ([only] if only else [])


def code_text(code: str) -> str:
    """Код главного выбора из журнала -> текст без имён: 'U19.5' -> 'меньше 19.5', 'H4.5' -> 'фора −4.5',
    'W' -> 'победа фаворитки'."""
    if code.startswith("U"):
        return f"меньше {code[1:]}"
    if code.startswith("H"):
        return f"фора −{code[1:]}"
    return "победа фаворитки" if code == "W" else code


# ---------- что идёт в чат ----------
def chat_ok(score: float, col: str, has_choice: bool, p20: float | None) -> bool:
    """Достаточно ли надёжен прогноз для Telegram (решение владельца 12.12.2026): 🟢 или 🔵 с рейтингом от REL_GREEN,
    есть главный выбор и 2:0 не менее вероятен, чем нет (p20 = None — расклада по сетам нет, не проверяется).
    🟡 ниже REL_GREEN по определению, 🔴 не идёт."""
    return col in (GREEN, BLUE) and score >= REL_GREEN and has_choice and (p20 is None or p20 >= 0.5)


# ---------- рейтинг надёжности данных ----------
def _side(S: dict, n_full: int = REL_N_FULL) -> tuple[float, list[str]]:
    """Надёжность данных об одной гравчине 0–1 и причины снижения: 0.6 — объём истории (полный от n_full матчей),
    0.4 — свежесть."""
    n, age, nm = S.get("n") or 0, S.get("age"), short(S.get("name", ""))
    if n <= 0:
        return 0.0, [f"{nm}: нет в базе"]
    lo, hi = REL_FRESH_DAYS
    fresh = 0.0 if age is None else 1.0 if age <= lo else max(0.0, (hi - age) / (hi - lo))
    why = [f"мало матчей у {nm}: {n}"] if n < n_full else []
    if fresh < 1.0:
        why.append(f"{nm} давно не играла: {age} дн." if age is not None else f"{nm}: дата последнего матча неизвестна")
    return 0.6 * min(n / n_full, 1.0) + 0.4 * fresh, why


def _penalties(ev: dict, st: tuple) -> list[tuple[str, str]]:
    """[(код штрафа REL_PENALTY, причина словами)]."""
    out = []
    if "heur" in st:
        out.append(("heur", "имя угадано среди тёзок"))
    if any(c == "odds_gap" for c, _a in ev.get("neg") or ()):
        out.append(("odds_gap", "рынок сильно расходится с моделью"))
    if any(c == "db_old" for c, _a in ev.get("data") or ()):
        out.append(("db_old", "база устарела"))
    if ev.get("junior"):
        out.append(("junior", "учтены юниорские матчи"))
    return out


def reliability(ev: dict) -> tuple[int, str, list[str]]:
    """Рейтинг надёжности данных пары 0–100, цвет и причины снижения словами.
    Обычно: 80·(0.7·хуже + 0.3·лучше из двух гравчинь) + 10·полнота похожих матчей (mk["n_eff"]) + 10, если оба имени
    найдены точно (ev["meta"]["st"]; нет поля — точно), минус REL_PENALTY; 🟢/🟡/🔴 по порогам.
    У слабой меньше REL_BLUE_DOG_N ВЗРОСЛЫХ матчей (junior.adult_dog_n) — 🔵 и своя схема (решение владельца 08.12.2026):
    REL_BLUE_W · (фаворитка, слабая с полнотой от REL_BLUE_DOG_N матчей вместе с юниорскими, выборка, имена), те же
    штрафы. Имя неоднозначно (amb) — всегда 🔴, по обычной схеме."""
    F, D = dict(ev.get("F") or {}), dict(ev.get("D") or {})
    F.setdefault("name", ev.get("fav", ""))
    D.setdefault("name", ev.get("dog", ""))
    mk = ev.get("mk") or {}
    neff = mk.get("n_eff", mk.get("n")) or 0
    st = tuple((ev.get("meta") or {}).get("st") or ("ok", "ok"))
    exact = all(s == "ok" for s in st)
    amb = "amb" in st or any(c == "amb" for c, _a in ev.get("excl") or ())
    blue = not amb and adult_dog_n(ev) < REL_BLUE_DOG_N
    sF, wF = _side(F)
    sD, wD = _side(D, REL_BLUE_DOG_N if blue else REL_N_FULL)
    full = min(neff / REL_NEFF_FULL, 1.0)
    if blue:
        w = REL_BLUE_W
        s = w[0] * sF + w[1] * sD + w[2] * full + (w[3] if exact else 0)
    else:
        s = 80 * (0.7 * min(sF, sD) + 0.3 * max(sF, sD)) + 10 * full + (10 if exact else 0)
    why = wF + wD + ([f"мало похожих матчей: {neff:.0f}"] if neff < REL_NEFF_FULL else [])
    for code, txt in _penalties(ev, st):
        s -= REL_PENALTY[code]
        why.append(txt)
    score = int(round(min(max(s, 0.0), 100.0)))
    if amb:
        score = min(score, REL_YELLOW - 1)
        why.append("имя неоднозначно: несколько тёзок в базе")
    return score, BLUE if blue else color(score), why


def color(score: float) -> str:
    """Цвет рейтинга по обычной схеме: 🟢 от REL_GREEN, 🟡 от REL_YELLOW, иначе 🔴 (🔵 по числу не определить)."""
    return GREEN if score >= REL_GREEN else YELLOW if score >= REL_YELLOW else RED
