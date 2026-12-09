"""Повний розклад ринків матчу (T-027): переможниця, рахунок за сетами, кількість сетів, переможниця кожного сету, точний рахунок
1-го і 2-го сету, фори за геймами, тотал 1-го сету, індивідуальні тотали.

Джерело — ті самі розподіли «схожих матчів з історії», що й тотали (core_dist): частота події серед матчів з близькою очікуваною
часткою геймів фаворитки. Це шар показу: відбір, оцінка, поради на «менше» і поправка calibration не змінюються;
ставкою ці ринки не стають (рішення власника 09.12.2026: СТАВКА лише на «менше» з поправкою calibration,
core/match._no_cal).
Сирі частоти завищували перевагу сильної в 2026 на 3–4.5 п.п. (tools/audit_calibration.py, T-027), тому core_match бере розподіл
при частці геймів u − config.FULL_SHIFT (T-028; підбір 01–06.2026, перевірка 07–11.2026 — tools/markets_calib.py).
Усі ймовірності — з боку фаворитки моделі (F) або слабшої (D)."""
from ..config import CORE_MIN_EDGE

HCP_LINES = tuple(h + 0.5 for h in range(0, 12))          # фора фаворитки −0.5 … −11.5 геймів
S1_TOT_LINES = (6.5, 7.5, 8.5, 9.5, 10.5, 11.5, 12.5)     # тотал геймів 1-го сету (тайбрейк 7:6 = 13 геймів)
IND_LINES = tuple(L + 0.5 for L in range(0, 16))          # індивідуальні тотали 0.5 … 15.5
SHOW_LO, SHOW_HI = 0.15, 0.85                              # лінії, де обидві сторони мають сенс; решта — майже певні або майже неможливі


def _won(score):
    """'6-2' -> True (сет фаворитки), '4-6' -> False."""
    a, _, b = score.partition("-")
    return int(a) > int(b)


def _under(h, L):
    return sum(v for k, v in h.items() if k < L)


def _pmf(h: dict) -> dict[int, float]:
    """Копія гістограми розподілу: ціле число геймів -> імовірність (не посилання на словник core_dist)."""
    return {int(k): float(v) for k, v in h.items()}


def compute(d):
    """Розподіл core_dist -> числа всіх ринків з боку фаворитки, або None (модель без гістограм сетів: зібрана до T-027).
    Крім ринків, повертає самі розподіли (копії, ключі — цілі числа геймів): "T" — тотал геймів матчу, "M" — різниця
    геймів фаворитки мінус слабшої, "GF" і "GD" — гейми фаворитки і слабшої (медіана й найвужчий проміжок для показу)."""
    if not d or "P" not in d:
        return None
    P, S1, S2, M = d["P"], d["S"], d["S2"], d["M"]
    sets = {k: P.get(k, 0.0) for k in ("2-0", "2-1", "1-2", "0-2")}
    p3 = sets["2-1"] + sets["1-2"]
    SQ = d.get("SQ")
    # 1-й сет / матч (T-029): F = фаворитка, D = слабша; потрібна послідовність сетів, у моделі T-027 її немає -> None
    combo = None if SQ is None else {"FF": SQ.get("WW", 0.0) + SQ.get("WLW", 0.0), "FD": SQ.get("WLL", 0.0),
                                     "DF": SQ.get("LWW", 0.0), "DD": SQ.get("LL", 0.0) + SQ.get("LWL", 0.0)}
    s1tot = {}
    for L in S1_TOT_LINES:
        s1tot[L] = sum(v for k, v in S1.items() if sum(map(int, k.split("-"))) < L)
    return {
        "n": d["n"], "pw": d["pw"], "sets": sets, "p3": p3, "combo": combo,
        "even": sum(v for t, v in d["T"].items() if t % 2 == 0),          # тотал геймів парний (матч-тайбрейк = 1 гейм, як у букмекерів)
        "fav_set": 1.0 - sets["0-2"], "dog_set": 1.0 - sets["2-0"],       # гравчиня візьме хоча б один сет
        "set_w": (sum(v for k, v in S1.items() if _won(k)), sum(v for k, v in S2.items() if _won(k)),
                  sets["2-1"] / p3 if p3 > 0 else None),            # 3-й сет — за умови, що він буде
        "s1": sorted(S1.items(), key=lambda t: -t[1]), "s2": sorted(S2.items(), key=lambda t: -t[1]),
        "hcp": {h: sum(v for m_, v in M.items() if m_ > h) for h in HCP_LINES},
        "s1tot": s1tot,
        "gf": {L: _under(d["GF"], L) for L in IND_LINES}, "gd": {L: _under(d["GD"], L) for L in IND_LINES},
        "T": _pmf(d["T"]), "M": _pmf(M), "GF": _pmf(d["GF"]), "GD": _pmf(d["GD"]),
    }


def pess(p, p_lo):
    """Песимістична ймовірність події: мінус та сама відстань, на яку подію зсуває песимістичний розподіл (у будь-який бік).
    Так однаково для подій фаворитки (песимістичний розподіл їх зменшує) і слабшої (збільшує)."""
    if p is None or p_lo is None:
        return None
    return max(p - abs(p_lo - p), 0.0)


def need(p, pl, tax):
    """Мінімально прийнятний кеф за правилом бота: очікуваний результат від +CORE_MIN_EDGE і не мінус
    у песимістичній оцінці. Лише показ: ринки розкладу ставкою не стають (поправки calibration немає,
    рішення власника 09.12.2026)."""
    if not p or pl is None or pl <= 0.02:
        return None
    return max((1.0 + CORE_MIN_EDGE) / (p * (1.0 - tax)), 1.0 / (pl * (1.0 - tax)))


def _pick(lines, f, k=3):
    """Лінії, де ймовірність f(L) між SHOW_LO і SHOW_HI; не більше k, ближчі до 50 % першими, у порядку лінії."""
    ok = [L for L in lines if SHOW_LO <= f(L) <= SHOW_HI]
    return sorted(sorted(ok, key=lambda L: abs(f(L) - 0.5))[:k])


def outcomes(fm, fl, fav, dog):
    """Усі показувані результати: [(група, назва, p, песимістична p)]. fm — compute(основний розподіл), fl — compute(песимістичний).
    Назви — українською з іменами гравчинь."""
    out = []

    def add(g, name, p, p_lo):
        out.append((g, name, p, pess(p, p_lo)))

    add("winner", fav, fm["pw"], fl["pw"])
    add("winner", dog, 1.0 - fm["pw"], 1.0 - fl["pw"])
    for k in ("2-0", "2-1", "1-2", "0-2"):
        add("sets", f"{fav} {k.replace('-', ':')}", fm["sets"][k], fl["sets"][k])
    add("nsets", "2 сети", 1.0 - fm["p3"], 1.0 - fl["p3"])
    add("nsets", "3 сети", fm["p3"], fl["p3"])
    add("sethcp", f"{fav} −1.5 сету", fm["sets"]["2-0"], fl["sets"]["2-0"])
    add("sethcp", f"{dog} +1.5 сету", 1.0 - fm["sets"]["2-0"], 1.0 - fl["sets"]["2-0"])
    add("sethcp", f"{dog} −1.5 сету", fm["sets"]["0-2"], fl["sets"]["0-2"])
    add("sethcp", f"{fav} +1.5 сету", 1.0 - fm["sets"]["0-2"], 1.0 - fl["sets"]["0-2"])
    add("anyset", f"{dog} візьме сет: так", fm["dog_set"], fl["dog_set"])
    add("anyset", f"{dog} візьме сет: ні", 1.0 - fm["dog_set"], 1.0 - fl["dog_set"])
    if fm["combo"] and fl["combo"]:
        nm = {"F": fav, "D": dog}
        for k in ("FF", "FD", "DF", "DD"):
            add("combo", f"{nm[k[0]]} / {nm[k[1]]}", fm["combo"][k], fl["combo"][k])
    add("parity", "парний", fm["even"], fl["even"])
    add("parity", "непарний", 1.0 - fm["even"], 1.0 - fl["even"])
    for i, (pm, pl_) in enumerate(zip(fm["set_w"], fl["set_w"])):
        if pm is None:
            continue
        add(f"set{i + 1}", fav, pm, pl_)
        add(f"set{i + 1}", dog, 1.0 - pm, None if pl_ is None else 1.0 - pl_)
    for h in _pick(HCP_LINES, lambda h: fm["hcp"][h], 4):
        add("hcp", f"{fav} −{h:g}", fm["hcp"][h], fl["hcp"][h])
        add("hcp", f"{dog} +{h:g}", 1.0 - fm["hcp"][h], 1.0 - fl["hcp"][h])
    for L in _pick(S1_TOT_LINES, lambda L: fm["s1tot"][L], 2):
        add("s1tot", f"1-й сет менше {L:g}", fm["s1tot"][L], fl["s1tot"][L])
        add("s1tot", f"1-й сет більше {L:g}", 1.0 - fm["s1tot"][L], 1.0 - fl["s1tot"][L])
    for key, who in (("gf", fav), ("gd", dog)):
        for L in _pick(IND_LINES, lambda L: fm[key][L], 2):
            add(key, f"{who} менше {L:g}", fm[key][L], fl[key][L])
            add(key, f"{who} більше {L:g}", 1.0 - fm[key][L], 1.0 - fl[key][L])
    lo1, lo2 = dict(fl["s1"]), dict(fl["s2"])
    for g, rows, lo in (("s1score", fm["s1"], lo1), ("s2score", fm["s2"], lo2)):
        for k, p in rows[:6]:
            a, _, b = k.partition("-")
            add(g, f"{fav} {a}:{b}" if _won(k) else f"{dog} {b}:{a}", p, lo.get(k, 0.0))
    return out


GROUPS = (("winner", "Переможниця матчу"), ("sets", "Рахунок за сетами"), ("nsets", "Кількість сетів"), ("sethcp", "Фора за сетами"),
          ("anyset", "Слабка візьме сет"), ("combo", "1-й сет / матч"), ("parity", "Тотал геймів парний / непарний"),
          ("set1", "Переможниця 1-го сету"), ("set2", "Переможниця 2-го сету"), ("set3", "Переможниця 3-го сету (якщо до нього дійде)"),
          ("hcp", "Фора за геймами"), ("s1tot", "Тотал геймів 1-го сету"), ("gf", "Індивідуальний тотал сильної"),
          ("gd", "Індивідуальний тотал слабкої"), ("s1score", "Точний рахунок 1-го сету"), ("s2score", "Точний рахунок 2-го сету"))


PAIRED = ("winner", "nsets", "sethcp", "anyset", "parity", "set1", "set2", "set3", "hcp", "s1tot", "gf", "gd")     # результати йдуть парами «сторона | протилежна»


def card_lines(ev):
    """Рядки розділу «ПОВНИЙ РОЗКЛАД» для картки card. ev["full"] = (compute основного, compute песимістичного)
    або None. «Мінімально прийнятний» тут лише показ: ставкою ці ринки не стають (поправки calibration немає,
    09.12.2026)."""
    if not ev.get("full"):
        return ["\nПОВНИЙ РОЗКЛАД: модель зібрана до T-027, у ній немає сетів. Перебудуй: build (auto робить це сам)."]
    fm, fl = ev["full"]
    tax = ev["tax"]
    src = f"суміш з пріором слабкої ({fm['n']:.0f} схожих матчів і вужчі вибірки)" if ev.get("dog_prior") \
        else f"частота в {fm['n']:.0f} схожих матчах з історії"
    out = [f"\nПОВНИЙ РОЗКЛАД: {src}, з поправкою на 2026 (перевагу сильної знижено, T-028).",
           "   Поправка перевірена на 07–11.2026 (2:0 79% → 76% при факті 74%), але всередині однакового розриву модель майже не",
           "   розрізняє матчі: це оцінка схожих матчів, а не доведена перевага над конторою.",
           f"   у дужках: справедливий кеф (1/імовірність) / мінімально прийнятний з податком {tax:.0%} і запасом "
           f"+{CORE_MIN_EDGE:.0%} («—»: такого кефа не буває)",
           "   Лише показ: поправки calibration для цих ринків немає, ставкою вони не стають "
           "(рішення власника 09.12.2026)."]
    rows = outcomes(fm, fl, ev["fav"], ev["dog"])
    for g, title in GROUPS:
        items = [(name, p, pl) for gg, name, p, pl in rows if gg == g]
        if not items:
            continue
        txt = []
        for name, p, pl in items:
            k = need(p, pl, tax)
            fair = f"{1.0 / p:.2f}" if p > 0.02 else "—"
            txt.append(f"{name} {p:.0%} ({fair}/{f'{k:.2f}' if k and k < 15 else '—'})")
        step = 2 if g in PAIRED else 4 if g == "sets" else 3
        if len(txt) <= step:
            out.append(f"   {title}: " + " · ".join(txt))
            continue
        out.append(f"   {title}:")
        for i in range(0, len(txt), step):
            out.append("      " + (" | " if g in PAIRED else " · ").join(txt[i:i + step]))
    out.append("   Ринки одного матчу пов'язані: фора, 2:0 і «менше» виграють і програють разом, це не окремі ставки.")
    return out
