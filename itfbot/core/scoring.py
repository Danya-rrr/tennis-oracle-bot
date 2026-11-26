"""Core Engine: оцінка матчу 0-100 за 10 категоріями."""
import math

from ..config import CAT_W, DEAD_DAYS, FAV_MIN_N, FLAG_TXT, ODDS_HI, ODDS_LO, STALE_DAYS, SURFACES
from .state import _c01, _lin


# ---------- оцінка матчу за 10 категоріями ----------
def core_score(F, D, surf, share=None, pu=None, pw=None, odds=None, ident=1.0, n_eff=None, ex=False, tot=None):
    """F = фаворитка, D = слабша (з _side_full). Кожна категорія 0..1 або None, якщо даних немає.
    Повертає (subs, why, pos, neg, data, excl): оцінки, пояснення і чотири групи факторів
    (сильні позитивні, негативні, ознаки нестачі даних, причини повного виключення)."""
    subs, why = [None] * 10, [""] * 10
    pos, neg, data, excl = [], [], [], []
    nf, nd = F["n"], D["n"]
    pen = 0.0
    # 1. різниця в рівні
    if share is not None:
        subs[0] = _lin(share, 0.58, 0.76)
        if share >= 0.72:
            pos.append(("gap", (share,)))
    # 2. статистика слабкої (усі частки згладжені, щоб 1-2 матчі не давали крайніх значень)
    dcm = D["cm"]
    wr = (D["w"] + 1.5) / (nd + 3.0)
    hlr = (D["hl"] + 0.6) / (dcm + 4.0)
    ush = (D["ug"] + 8.0) / (D["ut"] + 24.0)
    u16 = (D["u16"] + 1.05) / (dcm + 3.0)
    subs[1] = ((1.0 - _lin(wr, 0.20, 0.50)) + _lin(hlr, 0.10, 0.45) + (1.0 - _lin(ush, 0.25, 0.42)) + _lin(u16, 0.25, 0.60)) / 4.0
    if dcm >= 8 and D["hl"] >= 0.40 * dcm:
        pos.append(("weak_hl", (D["hl"], dcm)))
    if nd >= 10 and D["w"] <= 0.25 * nd:
        pos.append(("weak_wr", (D["w"], nd)))
    if dcm >= 8 and D["u16"] >= 0.5 * dcm:
        pos.append(("weak_u16", (D["u16"], dcm)))
    # 3. сила фаворитки (не за кефом, а за результатами)
    fcm = F["cm"]
    wrf = (F["w"] + 1.5) / (nf + 3.0)
    bwr = (F["bw"] + 0.6) / (fcm + 4.0)
    fwr = (F["fw"] + 1.5) / (F["fn"] + 2.0)
    subs[2] = (_lin(wrf, 0.50, 0.75) + _lin(bwr, 0.08, 0.35) + _lin(fwr, 0.65, 0.90)) / 3.0
    if fcm >= 15 and F["bw"] >= 0.25 * fcm:
        pos.append(("fav_bw", (F["bw"], fcm)))
    if F["fn"] >= 10 and F["fw"] >= 0.85 * F["fn"]:
        pos.append(("fav_solid", (F["fw"], F["fn"])))
    # 4. остання форма (гра проти очікувань з урахуванням сили суперниць)
    v = 0.5 + 2.5 * (F["form"] - D["form"])
    if (F["fk"] >= 3 and F["form"] <= -0.06) or (F["k5"] >= 4 and F["k5"] - F["w5"] >= 3):
        v -= 0.2
        pen += 0.20
        neg.append(("fav_form", (F["w5"], F["k5"])))
    if (D["fk"] >= 3 and D["form"] >= 0.06) or (D["k5"] >= 4 and D["w5"] >= 3):
        v -= 0.2
        pen += 0.20
        neg.append(("dog_rise", (D["w5"], D["k5"])))
    subs[3] = _c01(v)
    # 5. покриття
    if surf in SURFACES:
        same = (not F["lsurf"]) or F["lsurf"] == surf[:1]
        subs[4] = (_lin(F["sn"], 0, 10) + _c01(0.5 + 2.0 * F["off"]) + _c01(0.5 - 2.0 * D["off"]) + (1.0 if same else 0.4)) / 4.0
        if not same and F["sn"] < 5:
            pen += 0.15
            neg.append(("surf_switch", (F["sn"],)))
    else:
        data.append(("no_surf", ()))
    # 6. якість вибірки
    fd = F["days"] if F["days"] is not None else 9999
    dd = D["days"] if D["days"] is not None else 0
    qf = 1.0 - _lin(math.sqrt(F["var"]), 0.18, 0.60)
    qd = 1.0 - _lin(math.sqrt(D["var"]), 0.18, 0.60)
    age = max(F["age"] or 0, D["age"] or 0)
    subs[5] = 0.4 * qf + 0.3 * qd + 0.2 * (1.0 - _lin(age, 30, 365)) + 0.1 * ident
    # 7. ігрове навантаження фаворитки
    if nf:
        v = 1.0 if fd <= 21 else (1.0 - 0.5 * _lin(fd, 21, 60)) if fd <= 60 else 0.3
        if F["m7"] >= 6 or F["m14"] >= 9 or F["sets14"] >= 22:
            v -= 0.4
            pen += 0.15
            neg.append(("fav_tired", (F["m7"], F["sets14"])))
        subs[6] = _c01(v)
        if 45 < fd <= DEAD_DAYS:
            pen += 0.40 if fd > 120 else 0.20
            neg.append(("fav_break", (fd,)))
    # 8. відповідність кефа. Пріоритетний діапазон 1.43-2.00 стосується кефа самої ставки на тотал (tot = [(лінія, кеф)]).
    #    Це початковий фільтр пошуку, а не доказ переваги: чи є запас, рахується окремо для кожної лінії.
    tin = None
    if tot:
        tin = [(L, o) for L, o in tot if ODDS_LO <= o <= ODDS_HI]
        if tin:
            subs[7] = 1.0
            pos.append(("odds_in", (", ".join(f"менше {L:g} @{o:.2f}" for L, o in tin),)))
        else:
            subs[7] = max(0.0, 1.0 - min((ODDS_LO - o) if o < ODDS_LO else (o - ODDS_HI) for L, o in tot) / 0.30)
            neg.append(("odds_out", ()))
    #    Кеф на перемогу в оцінку не входить, але показує, чи база не суперечить ринку.
    pb = None
    if odds and odds[0]:
        of, od = odds
        pb = (1.0 / of) / (1.0 / of + 1.0 / od) if od else min(1.0, 1.0 / of)
        if pb < 0.5:                     # букмекер вважає фавориткою суперницю
            excl.append(("book_against", (pb,)))
        elif pw is not None and pw - pb >= 0.25:
            neg.append(("odds_gap", (pb, min(pw, 0.99))))
    # 9. імовірність низького тоталу
    if pu is not None:
        subs[8] = _lin(pu, 0.35, 0.65)
        if pu >= 0.55:
            pos.append(("pu", (pu,)))
    # 10. ризики та невизначеність
    if F["ret2"]:
        pen += 0.30
        neg.append(("fav_ret", ()))
    if F["fn"] >= 8 and F["fw"] < 0.70 * F["fn"]:
        pen += 0.20
        neg.append(("fav_upset", (F["fw"], F["fn"])))
    if F["wo_days"] is not None and F["wo_days"] <= 30:
        pen += 0.20
        neg.append(("fav_wo", (F["wo_days"],)))
    if nd < 3:
        pen += 0.15
        neg.append(("dog_unsure", ()))
    subs[9] = _c01(1.0 - pen)
    # ознаки нестачі даних
    if nd == 0:
        data.append(("dog_new", ()))
    elif nd < 10:
        data.append(("dog_few", (nd,)))
    if FAV_MIN_N <= nf < 20:
        data.append(("fav_few", (nf,)))
    if nd and STALE_DAYS < dd <= DEAD_DAYS:
        data.append(("dog_stale", (dd,)))
    if nf and STALE_DAYS < fd <= DEAD_DAYS:
        data.append(("fav_stale", (fd,)))
    if ident < 1.0:
        data.append(("ident", ()))
    if n_eff is not None and n_eff < 300:
        data.append(("few_similar", (n_eff,)))
    if F["nosc"] + D["nosc"] >= 2:
        data.append(("nosc", (F["nosc"] + D["nosc"],)))
    # причини повного виключення
    if nf < FAV_MIN_N:
        excl.append(("fav_unknown", (nf, FAV_MIN_N)))
    elif fd > DEAD_DAYS:
        excl.append(("fav_dead", (fd,)))
    if nd and dd > DEAD_DAYS:
        excl.append(("dog_dead", (dd,)))
    if ex:
        why[0] = f"у цьому матчі очікувано ≈{share:.0%} геймів у фаворитки" if share is not None else ""
        why[1] = f"виграла {D['w']} з {nd}; розгромних поразок {D['hl']} з {dcm}; матчів до 16 геймів {D['u16']}" if nd else "статистики немає"
        why[2] = f"виграла {F['w']} з {nf}; розгромних перемог {F['bw']} з {fcm}; проти слабших {F['fw']} з {F['fn']}" if nf else "статистики немає"
        why[3] = (f"фаворитка виграла {F['w5']} з останніх {F['k5']}, гра проти очікувань {100 * F['form']:+.0f} п.п.; "
                  f"слабка {D['w5']} з {D['k5']}, {100 * D['form']:+.0f} п.п.")
        why[4] = f"на цьому покритті фаворитка виграла {F['sw']} з {F['sn']}, слабка {D['sw']} з {D['sn']}" if surf in SURFACES else "покриття невідоме"
        why[5] = f"матчів у базі {nf} і {nd}; від останнього матчу {F['age'] if nf else '—'} і {D['age'] if nd else '—'} дн."
        why[6] = (f"від останнього матчу {fd} дн.{' (до кінця бази)' if F['rel'] else ''}; за 7 днів матчів {F['m7']}, "
                  f"за 14 днів {F['m14']} (сетів {F['sets14']})") if nf else "даних немає"
        if tin:
            why[7] = "кеф ставки в діапазоні 1.43–2.00: " + ", ".join(f"менше {L:g} @{o:.2f}" for L, o in tin)
        elif tot:
            why[7] = "кефи на тотали поза діапазоном 1.43–2.00: " + ", ".join(f"менше {L:g} @{o:.2f}" for L, o in tot)
        else:
            why[7] = "кефи на тотали не введено"
        why[8] = f"менше 16.5 геймів у схожих матчах: {pu:.0%}" if pu is not None else ""
        why[9] = "ризиків не видно" if pen == 0 else f"знято {min(pen, 1.0):.0%} за негативні фактори"
    return subs, why, pos, neg, data, excl


def core_total(subs):
    num = den = 0.0
    for wgt, s in zip(CAT_W, subs):
        if s is not None:
            num += wgt * s
            den += wgt
    return 100.0 * num / den if den else 0.0


def _ftxt(fl):
    return FLAG_TXT[fl[0]].format(*fl[1])
