"""Повний розклад ринків матчу (T-027): переможниця, рахунок за сетами, кількість сетів, переможниця кожного сету, точний рахунок
1-го і 2-го сету, фори за геймами, тотал 1-го сету, індивідуальні тотали.

Джерело — ті самі розподіли «схожих матчів з історії», що й тотали (core_dist): частота події серед матчів з близькою очікуваною
часткою геймів фаворитки. Це шар показу: відбір, оцінка, поради на «менше» і поправка calibration не змінюються.
Поправки на 2026 (як для «менше», calibration.KNOTS) для цих ринків немає: числа сирі. Перевірка без підгонки
(tools/audit_calibration.py --test-from 20260101, пари з розривом, n=3414): перевагу сильної завищено на 3–4.5 п.п. на всіх
ринках (2:0 79.1 → 74.8 %, фора −5.5 71.1 → 67.0 %, 1-й сет 86.8 → 83.5 %, 3 сети 15.9 → 18.2 %); див. docs/CHANGELOG.md, T-027.
Усі ймовірності — з боку фаворитки моделі (F) або слабшої (D)."""
from ..config import CORE_MIN_EDGE

HCP_LINES = tuple(h + 0.5 for h in range(1, 12))          # фора фаворитки −1.5 … −11.5 геймів
S1_TOT_LINES = (6.5, 7.5, 8.5, 9.5, 10.5, 11.5, 12.5)     # тотал геймів 1-го сету (тайбрейк 7:6 = 13 геймів)
IND_LINES = tuple(L + 0.5 for L in range(0, 16))          # індивідуальні тотали 0.5 … 15.5
SHOW_LO, SHOW_HI = 0.15, 0.85                              # лінії, де обидві сторони мають сенс; решта — майже певні або майже неможливі


def _won(score):
    """'6-2' -> True (сет фаворитки), '4-6' -> False."""
    a, _, b = score.partition("-")
    return int(a) > int(b)


def _under(h, L):
    return sum(v for k, v in h.items() if k < L)


def compute(d):
    """Розподіл core_dist -> числа всіх ринків з боку фаворитки, або None (модель без гістограм сетів: зібрана до T-027)."""
    if not d or "P" not in d:
        return None
    P, S1, S2, M = d["P"], d["S"], d["S2"], d["M"]
    sets = {k: P.get(k, 0.0) for k in ("2-0", "2-1", "1-2", "0-2")}
    p3 = sets["2-1"] + sets["1-2"]
    s1tot = {}
    for L in S1_TOT_LINES:
        s1tot[L] = sum(v for k, v in S1.items() if sum(map(int, k.split("-"))) < L)
    return {
        "n": d["n"], "pw": d["pw"], "sets": sets, "p3": p3,
        "set_w": (sum(v for k, v in S1.items() if _won(k)), sum(v for k, v in S2.items() if _won(k)),
                  sets["2-1"] / p3 if p3 > 0 else None),            # 3-й сет — за умови, що він буде
        "s1": sorted(S1.items(), key=lambda t: -t[1]), "s2": sorted(S2.items(), key=lambda t: -t[1]),
        "hcp": {h: sum(v for m_, v in M.items() if m_ > h) for h in HCP_LINES},
        "s1tot": s1tot,
        "gf": {L: _under(d["GF"], L) for L in IND_LINES}, "gd": {L: _under(d["GD"], L) for L in IND_LINES},
    }


def pess(p, p_lo):
    """Песимістична ймовірність події: мінус та сама відстань, на яку подію зсуває песимістичний розподіл (у будь-який бік).
    Так однаково для подій фаворитки (песимістичний розподіл їх зменшує) і слабшої (збільшує)."""
    if p is None or p_lo is None:
        return None
    return max(p - abs(p_lo - p), 0.0)


def need(p, pl, tax):
    """Мінімально прийнятний кеф за правилом бота: очікуваний результат від +CORE_MIN_EDGE і не мінус у песимістичній оцінці."""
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
          ("set1", "Переможниця 1-го сету"), ("set2", "Переможниця 2-го сету"), ("set3", "Переможниця 3-го сету (якщо до нього дійде)"),
          ("hcp", "Фора за геймами"), ("s1tot", "Тотал геймів 1-го сету"), ("gf", "Індивідуальний тотал сильної"),
          ("gd", "Індивідуальний тотал слабкої"), ("s1score", "Точний рахунок 1-го сету"), ("s2score", "Точний рахунок 2-го сету"))


PAIRED = ("winner", "nsets", "sethcp", "set1", "set2", "set3", "hcp", "s1tot", "gf", "gd")     # результати йдуть парами «сторона | протилежна»


def card_lines(ev):
    """Рядки розділу «ПОВНИЙ РОЗКЛАД» для картки card. ev["full"] = (compute основного, compute песимістичного) або None."""
    if not ev.get("full"):
        return ["\nПОВНИЙ РОЗКЛАД: модель зібрана до T-027, у ній немає сетів. Перебудуй: build (auto робить це сам)."]
    fm, fl = ev["full"]
    tax = ev["tax"]
    out = [f"\nПОВНИЙ РОЗКЛАД: частота в {fm['n']:.0f} схожих матчах з історії, без поправки (на «менше» поправка є, тут ні).",
           "   ⚠ Перевірка на 2026 без підгонки (tools/audit_calibration.py): у парах з розривом ці частоти завищували перевагу сильної",
           "     на 3–4 п.п. (2:0 79% → факт 75%, фора −5.5 71% → 67%, 3 сети 16% → 18%), а всередині однакового розриву майже не",
           "     розрізняли матчі. Це опис схожих матчів, а не перевірена перевага; «від» нижче рахується з цих сирих чисел.",
           f"   у дужках: справедливий кеф (1/імовірність) / мінімально прийнятний з податком {tax:.0%} і запасом +{CORE_MIN_EDGE:.0%}"
           " («—»: такого кефа не буває)"]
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
