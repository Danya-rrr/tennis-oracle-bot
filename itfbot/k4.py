"""K4: примітиви однозначного зіставлення факту (план §3.3, §3.7). Ревізія 5 реалізує лише те, що потрібне класифікації
імпорту (M7): токени назви турніру, клас рядка, вікно дат, ключ пари, перевірка «рядок — кандидат для прогнозу».
Читання CSV, зіставник (правила 1–7) і відсічка until — модуль k4match.py (вищий шар: він читає data/identity,
а цей модуль імпортує expguard, тож тут лише примітиви без залежностей угору).

Чому класифікація імпорту спирається на ЗАФІКСОВАНІ факти, а не на будь-який перетин з базою (рішення ревізії 5, M7):
на історії ITF 2024–2026 1.9 % рядків — законні різні матчі тієї самої пари в межах 11 днів (кваліфікація й основа
сусідніх тижнів одного міста: Monastir, Sharm El Sheikh). Правило «будь-який перетин = перезапис» обривало б основний
сегмент у перший же тиждень. Перезапис для експерименту — це рядок, що змінює вже зафіксований факт (кандидат для
розрахованого прогнозу); перетини з рештою бази показуються лічильником якості даних."""
import datetime, re, unicodedata

from .util import norm_name

STOP = frozenset("itf wta atp women womens ladies singles doubles open indoor outdoor cup trophy challenger international "
                 "championships tennis tournament grand prix the de del la le di el h".split())
_ITF_TOK = re.compile(r"^(w\d+|m\d+|125k)$")

# Вікно для дня старту S відносно дати рядка (днів): S − date ∈ [lo, hi]. План §3.7.
CLASS_WINDOW = {"X": (-1, 1), "W1": (-3, 8), "W2": (-8, 15), "D": (-8, 27)}


def tourn_tokens(s):
    s = "".join(c for c in unicodedata.normalize("NFKD", str(s or "")) if not unicodedata.combining(c)).lower()
    out = set()
    for t in re.sub(r"[^a-z0-9]+", " ", s).split():
        if t.isdigit() or _ITF_TOK.match(t) or t in STOP or len(t) < 3:
            continue
        out.add(t)
    return frozenset(out)


def names_relation(a, b):
    """'compatible' | 'unknown' | 'conflict' для двох множин токенів."""
    if not a or not b:
        return "unknown"
    return "compatible" if a & b else "conflict"


def src_kind(fname):
    f = fname.lower()
    if "_fs_" in f:
        return "fs"
    if "_cp_" in f:
        return "cp"
    if re.match(r"^wta_matches_(qual_itf_)?\d{4}\.csv$", f):
        return "sackmann"
    return "other"


def _date(d):
    d = int(d)
    return datetime.date(d // 10000, d // 100 % 100, d % 100)


def row_class(kind, level, draw, tourney_date, tid_multi_dates=False, has_tid=True):
    """Клас рядка §3.3: X / W1 / W2 / D. Сумнівне -> D (найширше вікно)."""
    if kind == "fs":
        return "X"
    if kind != "sackmann" or tid_multi_dates or not has_tid:
        return "D"
    try:
        wd = _date(tourney_date).weekday()          # 0 = понеділок
    except (ValueError, TypeError):
        return "D"
    lv = str(level or "").strip()
    try:
        dr = int(float(draw)) if str(draw or "").strip() else None
    except ValueError:
        dr = None
    if lv in ("G", "PM") or (dr is not None and dr >= 96):
        return "W2"
    if lv[:1].isdigit():
        if dr is not None and dr > 64:
            return "D"
        return "W1" if wd == 0 else "D"
    if lv in ("C", "I", "P"):
        if wd in (0, 1):
            return "W1"
        if wd == 6:
            return "W2"
    return "D"


def s_window(cls, tourney_date):
    """-> (перший, останній) день старту S (ordinal), для якого рядок може бути кандидатом."""
    d = _date(tourney_date).toordinal()
    lo, hi = CLASS_WINDOW[cls]
    return d + lo, d + hi


def pair_key(a, b):
    return frozenset((norm_name(a), norm_name(b)))


def is_candidate(row, fact):
    """row: {w, l, tourney_date, cls, tokens}; fact: {pair (frozenset), S (ordinal), tokens}.
    Кандидат = та сама невпорядкована пара, S у вікні класу рядка, назва турніру не конфліктує (§3.7, правила 1–2)."""
    if pair_key(row["w"], row["l"]) != fact["pair"]:
        return False
    lo, hi = s_window(row["cls"], row["tourney_date"])
    if not lo <= fact["S"] <= hi:
        return False
    return names_relation(row["tokens"], fact["tokens"]) != "conflict"


def window_overlap(r1, r2):
    """Два рядки однієї пари можуть бути кандидатами для одного S і не конфліктують назвою."""
    if pair_key(r1["w"], r1["l"]) != pair_key(r2["w"], r2["l"]):
        return False
    a1, b1 = s_window(r1["cls"], r1["tourney_date"])
    a2, b2 = s_window(r2["cls"], r2["tourney_date"])
    return a1 <= b2 and a2 <= b1 and names_relation(r1["tokens"], r2["tokens"]) != "conflict"
