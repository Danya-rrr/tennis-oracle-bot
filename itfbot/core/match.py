"""Core Engine: оцінка одного матчу, друк картки, зіставлення імен."""
import datetime, hashlib, json, math, os, re, sys

from .. import calibration as _cal, config as _config, model, name_links as _nl
from ..config import (
    CAT_NAMES, CAT_W, CF_NAMES, CORE_HCP, CORE_LINES, CORE_MIN_EDGE, CORE_MIN_SCORE, CORE_MIN_SHARE, DAY_UA,
    DEFAULT_TAX, FAV_MIN_N, FULL_SHIFT, MAX_STAKE_PCT, ODDS_HI, ODDS_LO, PRIO_DAYS, PUSH_REFUND_FULL, STALE_DAYS, SURFACES, WIN_TAX_FROM,
)
from . import distributions as _dist
from .distributions import (
    LM_UMIN, _cls, _lm_p, _lm_z, _lo_step, _mkt_name, _mkt_p, _mkt_push, _u_lo, core_dist_prior, core_market,
)
from . import markets as _markets
from .scoring import _ftxt, core_score, core_total
from .state import Core, NoCore, NoPrior, P_LAST, P_N, _dstr, _me, _side_full, core_x
from ..integrations.flashscore import _fs_cands, _fs_index, _fs_parse_name, _name_words, slug_pick, swap_order
from ..model import load_model
from ..players import load_aliases
from ..util import _truthy, level_group, translit_match


def core_ctx(model_path=None, dq_path=None):
    """Без аргументів — робоча модель (model.json, dq.json). З явними шляхами (зрізи бектесту) — читання без зміни глобального
    стану модуля model."""
    if model_path is None and dq_path is None:
        elo, tot, pt = load_model()
        return _ctx_from(model._CORE_RAW, model._DQ_RAW, elo, tot, pt)
    elo, tot, pt, d = model.read_model(model_path)
    with open(dq_path) as f:
        dq_raw = json.load(f)
    if d.get("generation") != dq_raw.get("generation"):
        raise ValueError("model.json і dq.json з різних збірок")
    return _ctx_from(d.get("core"), dq_raw, elo, tot, pt)


def _bins_from(raw_bins: dict) -> dict:
    """Корзини з model.json ('клас|біна' -> список) назад у ключі й числові гістограми core_dist."""
    bins = {}
    for k, bn in raw_bins.items():
        c, j = k.split("|")
        bins[(int(c), int(j))] = [bn[0], bn[1], {int(t): v for t, v in bn[2].items()},
                                  {int(t): v for t, v in bn[3].items()}, bn[4], bn[5]] + (
            [bn[6], bn[7], {int(t): v for t, v in bn[8].items()}, {int(t): v for t, v in bn[9].items()}] + bn[10:11] if len(bn) >= 10 else [])
    return bins


def _prior_from(raw: dict) -> dict | None:
    """Клітинки пріора малознаної слабкої; None = перемикач вимкнено. Увімкнений перемикач і модель без блоку або з
    іншою версією — NoPrior: мовчки рахувати без пріора не можна."""
    if not _dist.DOG_PRIOR:
        return None
    block = raw.get("dog_prior")
    if not block:
        raise NoPrior("У model.json немає пріора малознаної слабкої (модель зібрана без нього).")
    if block.get("id") != _dist.DP_ID:
        raise NoPrior(f"Пріор малознаної слабкої в model.json іншої версії ({block.get('id')}, потрібна {_dist.DP_ID}).")
    return {key: _bins_from(b) for key, b in block["bins"].items()}


def _elo_check(elo) -> None:
    """Модель, зібрана з іншим значенням config.ELO_ROOKIE, мовчки не застосовується: NoPrior (auto перебудує сам,
    решта команд попросить build). Стара модель без поля rookie_on — зібрана без навченого старту."""
    built = bool(getattr(elo, "rookie_on", False))
    if built != bool(_config.ELO_ROOKIE):
        raise NoPrior("Elo в model.json зібрано " + ("з" if built else "без") + " навченого старту новачка, а перемикач "
                      "ELO_ROOKIE " + ("вимкнено" if built else "увімкнено") + ".")


def _ctx_from(raw, dq_raw, elo, tot, pt):
    if not raw or raw.get("names") != CF_NAMES:
        raise NoCore()
    _elo_check(elo)
    bins = _bins_from(raw["bins"])
    C = Core.load(raw["state"])
    from ..dataquality import Live
    dq = Live(dq_raw) if dq_raw else None
    generation = (dq_raw or {}).get("generation")
    mid = hashlib.sha256(json.dumps(generation, sort_keys=True).encode()).hexdigest() if generation else None
    return {"dq": dq, "elo": elo, "tot": tot, "pt": pt, "C": C, "w": raw["w"], "bins": bins, "day": raw["state"]["day"], "n": raw.get("n", 0),
            "dog_prior": _prior_from(raw), "model_id": mid,
            "months": {int(k): v for k, v in (raw.get("months") or {}).items()},
            "merged": {k.lower(): v for k, v in (raw.get("merged") or {}).items()},
            "lm": {"b": {float(k): v for k, v in raw["lm"]["b"].items()}, "use": {float(k): v for k, v in raw["lm"]["use"].items()}}
            if raw.get("lm") else None}


def _db_gaps(ctx):
    """Прогалини всередині бази: місяці за останній рік до її кінця, де матчів менше чверті від звичного.
    Повертає текст на кшталт '07.2026–10.2026' або ''. (Те, що база закінчилась давно, показує окреме попередження.)"""
    months = ctx.get("months") or {}
    if len(months) < 12:
        return ""
    vals = sorted(months.values())
    usual = vals[len(vals) // 2]
    end = datetime.date.fromordinal(ctx["day"])
    y, mo, keys = end.year, end.month, []
    for _ in range(12):
        mo -= 1
        if mo == 0:
            y, mo = y - 1, 12
        keys.append(y * 100 + mo)
    bad = sorted(k for k in keys if months.get(k, 0) < 0.25 * usual)
    if not bad:
        return ""
    runs, a_, b_ = [], bad[0], bad[0]
    for k in bad[1:]:
        nxt = b_ + 1 if b_ % 100 < 12 else (b_ // 100 + 1) * 100 + 1
        if k == nxt:
            b_ = k
        else:
            runs.append((a_, b_))
            a_ = b_ = k
    runs.append((a_, b_))
    f = lambda k: f"{k % 100:02d}.{k // 100}"
    return ", ".join(f(x) if x == z else f"{f(x)}–{f(z)}" for x, z in runs)


def _db_warn(ctx, day, scan=False):
    """Попередження про свіжість бази перед звітом (day = день матчу або сьогодні для розкладу)."""
    late = day - ctx["day"]
    if late > 10 and scan:
        print(f"⚠ База закінчується {_dstr(ctx['day'])} ({late} дн. тому). Форма, навантаження і нові гравчині після цієї дати моделі невідомі. "
              f"Поповнити: auto або {_me()} fill (без --yes лише кошторис)")
    elif late > 10:
        print(f"⚠ База закінчується {_dstr(ctx['day'])}, за {late} дн. до матчу. Свіжішу форму і нових гравчинь модель не бачить: онови через auto.")
    gaps = _db_gaps(ctx)
    if gaps:
        print(f"⚠ У базі майже немає матчів за {gaps}. Хто грав лише тоді, виглядає так, ніби мав перерву, а нові гравчині здаються дебютантками. "
              f"Свіжі матчі гравчинь-кандидаток: auto --fill-usd 1 або {_me()} fill (без --yes лише кошторис).")


def _core_ctx_or_exit():
    try:
        return core_ctx()
    except NoCore as e:
        sys.exit(f"{e} Запусти один раз: {_me()} build")


def item_stage(it: dict) -> tuple[bool, bool]:
    """Матч розкладу -> (кваліфікація, чи відома стадія). Стадія невідома, коли немає ні isQualification, ні
    tournamentStage, а також у запасному розкладі OddsPapi без «qualif» у назві (там False означає лише «не сказано»).
    Невідома стадія важить тільки для пріора слабкої: ознаки моделі й журнали бачать False, як і раніше."""
    stage = str(it.get("tournamentStage") or "").strip()
    flag = it.get("isQualification")
    if _truthy(flag) or "qualif" in stage.lower():
        return True, True
    if str(it.get("source") or "") == "oddspapi":
        return False, bool(stage)
    return False, flag not in (None, "") or bool(stage)


# поля оцінки без пріора, які core_match кладе в ev["no_prior"] для analyze (там береться суворіша з двох)
NO_PRIOR_KEYS = ("mk", "ml", "share", "share_lo", "score", "verdict", "lines", "bets", "excl", "neg", "data", "conf")


def _no_cal(kind: str, key: float | str, pu: dict) -> str:
    """Чому ринок не стає ставкою ('' — стає, якщо пройде правило). Рішення власника 09.12.2026: ставка лише там, де є
    поправка calibration, — «менше» на лініях .5 з CORE_LINES (mk["pu"]), крім calibration.NO_ADVICE_LINES."""
    if kind == "U" and key in pu and key not in _cal.NO_ADVICE_LINES:
        return ""
    if kind == "H":
        return "фора: поправки calibration немає"
    if kind == "S":
        return "рахунок 1-го сету: поправки calibration немає"
    if kind == "U" and key in _cal.NO_ADVICE_LINES:
        return f"лінія {key:g} ненадійна (рішення власника 26.11.2026)"
    if kind == "U" and float(key) % 1 == 0:
        return "ціла лінія з поверненням: поправки calibration немає"
    return f"поза лініями {CORE_LINES[0]:g}–{CORE_LINES[-1]:g}: поправки calibration немає"


def _bet_row(kind: str, key: float | str, o: float, p: float, pl: float, pp: float, ppl: float, tax: float,
             r_push: float, why: str) -> dict:
    """Кеф -> запис ev["bets"]. p, pl, pp, ppl — сирі P моделі: виграш і повернення, основна й песимістична (pl ≤ p).
    Рішення власника 09.12.2026: на ринку з поправкою (why == '') EV, поріг «від», ok і q рахуються за pc = under(p),
    plc = under(pl), як calibration.need; пороги правила ті самі. Решта ринків — сирі числа лише для показу,
    ok=False."""
    eff = o * (1.0 - tax)
    if why:
        pc = plc = None
        wp, wpl = p, pl
        need = max((1.0 + CORE_MIN_EDGE - pp * r_push) / (p * (1.0 - tax)),
                   (1.0 - ppl * r_push) / (pl * (1.0 - tax))) if pl > 0.02 else None
    else:
        pc, plc = _cal.under(p), _cal.under(pl)
        wp, wpl = pc, plc
        need = _cal.need(p, pl, tax)
    e, el = wp * eff + pp * r_push - 1.0, wpl * eff + ppl * r_push - 1.0      # EV на 1 zł: виграш·eff + повернення − 1
    el = min(el, e)                                       # песимістичний EV не вищий за основний і на цілій лінії
    b = eff - 1.0
    return {"kind": kind, "key": key, "odds": o, "p": p, "pl": pl, "pc": pc, "plc": plc, "pp": pp, "ppl": ppl,
            "be": (1.0 - pp * r_push) / eff, "e": e, "el": el, "need": need, "cal": not why, "cal_why": why,
            "ok": not why and e >= CORE_MIN_EDGE and el >= 0.0, "q": (el * abs(el) / b) if b > 0 else -9.0}


def core_match(ctx, n1, n2, surf, day, qual=False, st1="ok", st2="ok", odds12=None, quoted=None, tax=DEFAULT_TAX,
               bankroll=None, min_share=CORE_MIN_SHARE, min_score=CORE_MIN_SCORE, meta=None, manual=False, lvl=None,
               stage_known: bool = True):
    """Повна оцінка матчу n1 - n2. odds12 = (кеф на n1, кеф на n2); quoted = [(тип, ключ, кеф)], тип U/H/S.
    lvl — рівень турніру ('W15 Antalya', 25); без нього береться назва турніру з meta["t"], якщо є.
    qual: True = кваліфікація, False = основна сітка. stage_known=False (або qual=None) — стадія невідома: пріор
    слабкої бере клітинки «будь-яка стадія», решта (ознаки, ev["qual"]) бачить qual як є.
    Нічого не друкує: повертає словник для показу і журналу. Якщо пріор щось домішав, у ["no_prior"] лежить та сама
    оцінка без нього (NO_PRIOR_KEYS); решта полів — з пріором.
    Відбір (оцінка, частка, вердикти до КАНДИДАТ) — за сирою моделлю. Рішення про ставку (СТАВКА, розмір, поріг «від» у
    lines і bets) — за P з поправкою calibration (рішення власника 09.12.2026); у lines і bets p/pl лишаються сирими,
    поправлені — bets[i]["pc"/"plc"]. Ринки без поправки (_no_cal) показуються, але ok=False."""
    C, elo = ctx["C"], ctx["elo"]
    # Якщо база свіжа, дні рахуємо до дня матчу. Якщо стара, то перерву й навантаження міряємо до кінця бази:
    # інакше всі гравчині виглядали б так, ніби давно не грають, хоча база просто не знає їхніх свіжих матчів.
    dref = day if day - ctx["day"] <= 10 else ctx["day"] + 3
    if lvl is None and meta:
        lvl = meta.get("t")
    x, _, _ = core_x(C, elo, n1, n2, surf, day, qual, dref, lvl)
    s = min(max(0.5 + sum(wk * xk for wk, xk in zip(ctx["w"], x)), 0.03), 0.97)
    fav1 = s >= 0.5
    fav, dog = (n1, n2) if fav1 else (n2, n1)
    u = max(s, 1.0 - s)
    F, D = _side_full(C, fav, surf, day, dref), _side_full(C, dog, surf, day, dref)
    cls = _cls(F["n"], D["n"])
    prior = ctx.get("dog_prior") if cls == 1 else None
    level = level_group(lvl)
    stage_known = stage_known and qual is not None

    def get(v):
        return core_dist_prior(ctx["bins"], prior, v, cls, qual if stage_known else None, D["n"], level)

    dm = get(u)
    dl = _lo_step(get, u, F["var"], D["var"], dm["sh"]) if dm else None
    if dm is None or dl is None:
        sys.exit(f"У моделі немає розподілів з історії (замало матчів у базі). Спершу: {_me()} download, потім build")
    mk, ml = core_market(dm), core_market(dl)
    mixed = "n_eff" in dm                    # пріор справді домішано в основний розподіл цієї пари
    touched = mixed or "n_eff" in dl         # ... або хоча б у песимістичний
    no_prior = None
    if touched:
        base = core_match(dict(ctx, dog_prior=None), n1, n2, surf, day, qual, st1, st2, odds12, quoted, tax, bankroll,
                          min_share, min_score, meta, manual, lvl, stage_known)
        no_prior = {k: base[k] for k in NO_PRIOR_KEYS}
    lm, lm_used = ctx.get("lm"), []
    # моделі ліній вчились без пріора: де він діє, усі лінії беруться з одного (змішаного) розподілу
    if lm and not touched and cls != 2 and u >= LM_UMIN and any(lm["use"].values()):
        sg = 1.0 if fav1 else -1.0
        ulo = _u_lo(u, F["var"], D["var"])
        pu, pul = dict(mk["pu"]), dict(ml["pu"])
        for L in CORE_LINES:
            if lm["use"].get(L):
                pu[L] = _lm_p(lm["b"][L], _lm_z(u, cls, qual, sg * x[5], sg * x[10], sg * x[11]))
                pul[L] = _lm_p(lm["b"][L], _lm_z(ulo, cls, qual, sg * x[5], sg * x[10], sg * x[11]))
                lm_used.append(L)
        hi_p = hi_l = 0.0
        for L in CORE_LINES:                 # імовірність не може спадати з ростом лінії; песимістична не вища за основну
            hi_p = pu[L] = max(pu[L], hi_p)
            hi_l = pul[L] = min(max(pul[L], hi_l), pu[L])
        mk, ml = dict(mk, pu=pu), dict(ml, pu=pul)
    of = od = None
    if odds12 and (odds12[0] or odds12[1]):
        of, od = (odds12[0], odds12[1]) if fav1 else (odds12[1], odds12[0])
        if not of:                       # кеф дали лише на одну, і це не фаворитка моделі
            of, od = None, None
    ident = 0.5 if "heur" in (st1, st2) or "amb" in (st1, st2) else 1.0
    subs, why, pos, neg, data, excl = core_score(F, D, surf, mk["sh"], mk["pu"][16.5], mk["pw"], (of, od) if of else None,
                                                 ident, mk["n"], True, [(k, o) for kind, k, o in (quoted or []) if kind == "U"])
    if "amb" in (st1, st2):
        excl = [("amb", ())]
    if manual:
        data.append(("manual", ()))
    if day - ctx["day"] > 10:
        data.append(("db_old", (_dstr(ctx["day"]), day - ctx["day"])))
    score = core_total(subs)
    share = mk["sh"]
    if excl:
        verdict = "ВИКЛЮЧЕНО"
    elif share < min_share:
        verdict = "НЕ ПРОЙШОВ"
    elif score < min_score:
        verdict = "СЛАБКИЙ"
    else:
        verdict = "КАНДИДАТ"
    # lines: (лінія, сира P, сира песимістична, поріг «від» з поправкою calibration — як рішення про ставку, 09.12.2026)
    lines = []
    for L in CORE_LINES:
        p = mk["pu"][L]
        pl = min(ml["pu"][L], p)
        lines.append((L, p, pl, _cal.need(p, pl, tax)))
    bets, best, stake, cap = [], None, None, None
    r_push = 1.0 if PUSH_REFUND_FULL else 1.0 - tax          # скільки повертається при push (ціла лінія): частка від ставки
    for kind, key, o in (quoted or []):
        if kind == "U" and key in mk["pu"]:
            p, pl = mk["pu"][key], min(ml["pu"][key], mk["pu"][key])
            pp = ppl = 0.0                                    # лінії .5: повернення неможливе
        else:
            p, pl = _mkt_p(dm, kind, key), _mkt_p(dl, kind, key)
            pp, ppl = _mkt_push(dm, kind, key), _mkt_push(dl, kind, key)
            if pl >= p:                                       # песимістичний розподіл тут оптимістичніший: беремо основний
                pl, ppl = p, pp                               # цілком, разом із поверненням (рішення власника 09.12.2026)
        bets.append(_bet_row(kind, key, o, p, pl, pp, ppl, tax, r_push, _no_cal(kind, key, mk["pu"])))
    if verdict == "КАНДИДАТ" and bets:
        good = [b for b in bets if b["ok"]]
        if good and D["n"] == 0:
            verdict = "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ"      # про слабку база не знає нічого: ставку без перевірки не радимо
        elif good:
            # серед ліній із запасом спершу беремо тотал з кефом у пріоритетному діапазоні; якщо такого немає, найкращу з решти
            pri = [b for b in good if b["kind"] == "U" and ODDS_LO <= b["odds"] <= ODDS_HI]
            best = max(pri or good, key=lambda b: b["q"])
            best["pri"] = bool(pri)
            verdict = "СТАВКА"
            eff = best["odds"] * (1.0 - tax)
            # Стеля ставки вдвічі нижча, коли оцінка тримається на слабкій опорі: про слабшу майже нічого не відомо,
            # букмекер бачить матч зовсім інакше, ніж база (тоді помиляється радше база, ніж ринок), або база застаріла.
            half = "про слабку майже немає даних" if D["n"] < 3 else \
                "букмекер оцінює матч зовсім інакше, ніж база" if any(c == "odds_gap" for c, _ in neg) else \
                f"база закінчується за {day - ctx['day']} дн. до матчу" if day - ctx["day"] > 45 else \
                "в однієї з гравчинь давно немає свіжих матчів у базі" if (F["days"] or 0) > 120 or (D["days"] or 0) > STALE_DAYS else ""
            cap_pct = MAX_STAKE_PCT * (0.5 if half else 1.0)
            f = min(0.25 * best["el"] / (eff - 1.0), cap_pct)    # ¼ Келлі за песимістичним EV з поправкою (plc)
            best["cap_pct"], best["cap_why"] = cap_pct, half
            cap = math.floor(WIN_TAX_FROM / eff)
            best["f"] = f
            if bankroll:
                stake = min(f * bankroll, cap)
        else:
            verdict = "КАНДИДАТ БЕЗ ЦІНИ"
    # повний розклад (T-027) з поправкою T-028: ті самі схожі матчі, але при частці геймів, нижчій на FULL_SHIFT
    get_s = lambda v: get(max(v - FULL_SHIFT, 0.5))
    dms = get_s(u)
    dls = _lo_step(get_s, u, F["var"], D["var"], dms["sh"]) if dms else None
    fm, fl = _markets.compute(dms), _markets.compute(dls)
    q6 = min(subs[5] if subs[5] is not None else 0.0, 0.44 if D["n"] < 3 else 0.69 if D["n"] < 10 else 1.0)
    # достовірність окремо від оцінки й імовірності: кількість матчів, свіжість, впізнавання гравчині, невизначеність рейтингу
    nodata = D["n"] == 0 or F["n"] < FAV_MIN_N or any(c in ("fav_unknown", "fav_dead", "dog_dead", "amb") for c, _ in excl)
    return {"n1": n1, "n2": n2, "fav": fav, "dog": dog, "F": F, "D": D, "surf": surf, "day": day, "qual": qual,
            "wd": datetime.date.fromordinal(day).weekday(), "share": share, "share_lo": min(ml["sh"], share), "mk": mk, "ml": ml,
            "subs": subs, "why": why, "pos": pos, "neg": neg, "data": data, "excl": excl, "score": score, "verdict": verdict,
            "conf": "даних недостатньо" if nodata else "висока" if q6 >= 0.70 else "середня" if q6 >= 0.45 else "низька",
            "of": of, "od": od, "pb": ((1.0 / of) / (1.0 / of + 1.0 / od) if od else None) if of else None,
            "lines": lines, "bets": bets, "best": best, "stake": stake, "cap": cap, "tax": tax, "bankroll": bankroll,
            "min_share": min_share, "min_score": min_score, "meta": meta or {},
            "psr_f": C.psr(F["r"]), "psr_d": C.psr(D["r"]), "lm_used": lm_used, "full": (fm, fl) if fm and fl else None,
            "dog_prior": _dist.DP_ID if mixed else None, "no_prior": no_prior, "stage_known": stage_known}


def _is_sel(v):
    return v == "СТАВКА" or v.startswith("КАНДИДАТ")


def _hist_item(C, e):
    return f"{'В' if e[2] else 'П'} {e[10]} (PSR {C.psr(e[7]):.0f})"


def _side_lines(C, S, role, surf):
    out = []
    if S["n"] == 0:
        out.append(f"{role}  {S['name']} · у базі немає матчів; модель вважає її дебютанткою (PSR ≈{C.psr(S['r']):.0f} ±{C.psr_pm(S['var']):.0f})")
        return out
    n, cm = S["n"], S["cm"]
    out.append(f"{role}  {S['name']} · PSR {C.psr(S['r']):.0f} ±{C.psr_pm(S['var']):.0f} · виграла {S['w']} з {n} матчів ({S['w'] / n:.0%})")
    l2 = []
    if S["gsh"] is not None:
        l2.append(f"за всі матчі в базі взяла {S['gsh']:.0%} геймів" + (f" (проти явно слабших {S['fg'] / S['ft']:.0%})" if role == "СИЛЬНА" and S["ft"] else ""))
    if role == "СИЛЬНА":
        l2.append(f"розгромні перемоги {S['bw']} з {cm}")
        if S["fn"]:
            l2.append(f"проти явно слабших виграла {S['fw']} з {S['fn']}")
        if S["beat"] is not None:
            l2.append(f"середній PSR переможених {C.psr(S['beat']):.0f}")
    else:
        l2.append(f"розгромні поразки {S['hl']} з {cm}")
        l2.append(f"матчі до 16 геймів {S['u16']} з {cm}")
        if S["ut"]:
            l2.append(f"проти явно сильніших бере {S['ug'] / S['ut']:.0%} геймів (матчів: {S['un']})")
    if surf in SURFACES:
        l2.append(f"на {surf}: виграла {S['sw']} з {S['sn']}")
    out.append("        " + " | ".join(l2))
    l3 = (f"        останній матч у базі {_dstr(S['last'])} ({S['age']} дн. до матчу) | "
          f"{'перед кінцем бази' if S['rel'] else 'перед матчем'} за 7 днів матчів: {S['m7']}, за 14 днів: {S['m14']} (сетів: {S['sets14']})")
    if S["ret"]:
        l3 += f" | знялась під час матчу: {S['ret']}"
    if S["wo"]:
        l3 += f" | не вийшла на матч: {S['wo']}"
    out.append(l3)
    if S["h"]:
        st = S["streak"]
        ser = f"серія: {abs(st)} {'перемог' if st > 0 else 'поразок'} поспіль" if abs(st) >= 5 else \
              f"серія: {abs(st)} {'перемоги' if st > 0 else 'поразки'} поспіль" if abs(st) >= 2 else ""
        out.append(f"        останні {S['k10']}: виграла {S['w10']}" + (f" | {ser}" if ser else "") +
                   f" | гра проти очікувань за 5 матчів: {100 * S['form']:+.0f} п.п.")
        out.append("        " + " · ".join(_hist_item(C, e) for e in reversed(S["h"][-5:])))
    return out


def _conf_txt(c):
    return c if c == "даних недостатньо" else "достовірність " + c


def core_print(ev, C, full=True):
    m, F, D, mk = ev["meta"], ev["F"], ev["D"], ev["mk"]
    tax = ev["tax"]
    print("─" * 92)
    head = [m.get("when") or DAY_UA[ev["wd"]] + " " + _dstr(ev["day"])[:5]]
    if ev["wd"] in PRIO_DAYS:
        head[0] += " ★"
    if m.get("t"):
        head.append(str(m["t"]))
    if ev["qual"]:
        head.append("КВАЛ")
    head.append(ev["surf"] or "покриття невідоме")
    print(" | ".join(head))
    print(f"{ev['n1']} — {ev['n2']}")
    print(f"ВЕРДИКТ: {ev['verdict']} | оцінка {ev['score']:.0f}/100 | {_conf_txt(ev['conf'])}")
    for fl in ev["excl"]:
        print("   ✘ причина виключення: " + _ftxt(fl))
    if ev["verdict"] == "НЕ ПРОЙШОВ":
        print(f"   обов'язкова умова не виконана: очікувано ≈{ev['share']:.0%} геймів у фаворитки, а треба від {ev['min_share']:.0%}")
    elif ev["verdict"] == "СЛАБКИЙ":
        print(f"   розрив у рівні є, але оцінка нижча за поріг {ev['min_score']:.0f}: матч збережено в журналі для перевірки фільтрів")
    print(f"Фаворитка за базою: {ev['fav']} · у цьому матчі очікувано ≈{ev['share']:.0%} геймів (песимістично {ev['share_lo']:.0%}) · "
          f"виграє матч ≈{min(mk['pw'], 0.99):.0%} · у середньому {mk['mean']:.1f} геймів")
    if ev["pb"] is not None:
        print(f"Кеф на перемогу: {ev['of']:.2f} / {ev['od']:.2f} · букмекер дає фаворитці {ev['pb']:.0%}, модель {min(mk['pw'], 0.99):.0%} "
              f"(різниця {100 * (mk['pw'] - ev['pb']):+.0f} п.п.)")
    if full:
        print("   Три різні числа: частка геймів гравчині за минулі матчі (у профілі), очікувана частка в цьому матчі (рядок вище),")
        print("   імовірність кожної лінії тоталу (таблиця нижче). Оцінка 0–100 не є ймовірністю: це відповідність гіпотезі.")
        print()
        for ln in _side_lines(C, F, "СИЛЬНА", ev["surf"]) + _side_lines(C, D, "СЛАБКА", ev["surf"]):
            print(ln)
        print("\nОЦІНКА ПО КАТЕГОРІЯХ (скільки балів з можливих і чому):")
        for i in range(10):
            s = ev["subs"][i]
            pts = f"{CAT_W[i] * s:>4.1f}/{CAT_W[i]:<2}" if s is not None else "   —   "
            print(f"   {pts} {CAT_NAMES[i]}: {ev['why'][i] or 'немає даних'}")
        if ev["pos"] or ev["neg"] or ev["data"]:
            print("ФАКТОРИ:")
            for sign, grp in (("+", ev["pos"]), ("−", ev["neg"]), ("?", ev["data"])):
                for fl in grp:
                    print(f"   {sign} {_ftxt(fl)}")
    src = "усіх типів пар" if mk["pooled"] else "того ж типу"
    if ev.get("dog_prior"):
        print(f"\nТОТАЛИ: суміш частот: {mk['n']:.0f} схожих матчів {src} з історії і вужчі вибірки пріора; ефективна вибірка "
              f"≈{mk['n_eff']:.0f}. Три кефи на кожну лінію (податок {tax:.0%}):")
        same = "тієї ж стадії, досвіду слабкої і рівня" if ev["stage_known"] else "з тим самим досвідом слабкої і рівнем (стадія невідома)"
        print(f"   пріор малознаної слабкої ({ev['dog_prior']}): домішано матчі {same}")
    else:
        print(f"\nТОТАЛИ: частота в {mk['n']:.0f} схожих матчах {src} з історії. Три кефи на кожну лінію (податок {tax:.0%}):")
    print("   модель → з поправкою calibration (за нею кефи й рішення про ставку);")
    print("   справедливий = 1 / імовірність з поправкою; беззбитковий = той самий з податком;")
    print(f"   «від» = мінімально прийнятний: очікуваний результат від +{CORE_MIN_EDGE:.0%} на ставку")
    print("   і не мінус у песимістичній оцінці з поправкою.")
    if full:
        print("   (у матчі з двох сетів 6:x слабка бере щонайбільше: " + ", ".join(f"менше {L:g} = {int(L - 12.5)}" for L in CORE_LINES) + " геймів)")
    for L, p, pl, need in ev["lines"]:
        pc = _cal.under(p)
        tail = f"від {need:.2f}" if need and need < 15 else "не ставити"
        if L in _cal.NO_ADVICE_LINES:
            tail += " (лінія ненадійна: ставкою не стає)"
        kf = (f"справедливий {1.0 / pc:.2f} · беззбитковий {1.0 / (pc * (1.0 - tax)):.2f} · "
              if pc > 0.02 and 1.0 / pc < 30 else "")
        print(f"   менше {L:g}: {p:>4.0%} → {pc:>4.0%} (песимістично {_cal.under(pl):.0%})  →  {kf}{tail}")
    if ev["lm_used"]:
        print("   окрема модель лінії (на перевірці точніша за частоту в схожих матчах): " + ", ".join(f"менше {L:g}" for L in ev["lm_used"])
              + ("; решта ліній: частота в схожих матчах" if len(ev["lm_used"]) < len(CORE_LINES) else ""))
    fit = [(L, need) for L, p, pl, need in ev["lines"] if need and need <= ODDS_HI and L not in _cal.NO_ADVICE_LINES]
    if fit:
        print(f"   у пріоритетному діапазоні кефів {ODDS_LO:.2f}–{ODDS_HI:.2f} правило можуть пройти ставки на: "
              + ", ".join(f"менше {L:g} (від {max(need, ODDS_LO):.2f})" for L, need in fit))
    else:
        print(f"   у пріоритетному діапазоні кефів {ODDS_LO:.2f}–{ODDS_HI:.2f} правило не пройде жодна лінія: потрібні вищі кефи")
    ml = ev["ml"]
    extra = []
    for h in CORE_HCP:
        p, pl = mk["hc"][h], min(ml["hc"][h], mk["hc"][h])
        if p >= 0.15 and pl > 0.02:
            extra.append(f"фора −{h:g}: {p:.0%} (від {max((1.0 + CORE_MIN_EDGE) / (p * (1.0 - tax)), 1.0 / (pl * (1.0 - tax))):.2f})")
    p60, pl60 = mk["s1"]["6-0"], min(ml["s1"]["6-0"], mk["s1"]["6-0"])
    if p60 >= 0.05 and pl60 > 0.01:
        extra.append(f"1-й сет 6:0: {p60:.0%} (від {max((1.0 + CORE_MIN_EDGE) / (p60 * (1.0 - tax)), 1.0 / (pl60 * (1.0 - tax))):.2f})")
    if extra:
        print("   інші ринки (лише показ: поправки calibration немає, ставкою не стають): " + " · ".join(extra))
    for ln in _markets.card_lines(ev):
        print(ln)
    if ev["bets"]:
        print(f"\nТВОЇ КЕФИ (податок {tax:.0%}; правило: очікуваний результат з поправкою calibration "
              f"від +{CORE_MIN_EDGE:.0%} на ставку і не мінус у песимістичній оцінці; "
              "ставкою стає лише «менше» на лінії .5 з поправкою):")
        for b in ev["bets"]:
            gap = f" | мінімально прийнятний {b['need']:.2f}, твій кеф {'вищий' if b['odds'] >= b['need'] else 'нижчий'} на {abs(b['odds'] - b['need']):.2f}" if b["need"] and b["need"] < 15 else ""
            if b.get("cal"):
                mark = "✔ проходить правило" if b["ok"] else "✘ не проходить"
                prob = f"модель {b['p']:.0%} → з поправкою {b['pc']:.0%} (песимістично {b['plc']:.0%})"
                res = "очікуваний результат з поправкою"
            else:
                mark = f"✘ ставкою не стає: {b.get('cal_why') or 'поправки calibration немає'}"
                prob = f"модель {b['p']:.0%} (песимістично {b['pl']:.0%})"
                res = "очікуваний результат за сирою моделлю"
            print(f"   {_mkt_name(b['kind'], b['key'])} @{b['odds']:.2f}: треба {b['be']:.1%}, {prob} "
                  f"→ {res} {100 * b['e']:+.0f}% на ставку (песимістично {100 * b['el']:+.0f}%){gap}  {mark}")
        b = ev["best"]
        if b:
            txt = f"НАЙКРАЩА ЛІНІЯ: {_mkt_name(b['kind'], b['key'])} @{b['odds']:.2f}" + ("" if b["pri"] else " (кеф поза пріоритетним діапазоном)")
            if b["f"] < 0.001:
                txt += " · ставка символічна (у песимістичній оцінці результат майже нульовий)"
            elif ev["stake"] is not None:
                txt += f" · ставка {ev['stake']:.0f} zł ({ev['stake'] / ev['bankroll']:.1%} банку)"
            else:
                txt += f" · ставка {b['f']:.1%} банку"
            print(txt + f" — це 1/4 Kelly за песимістичною оцінкою з поправкою, стеля {b['cap_pct']:.0%} банку на матч"
                  + (f" (удвічі нижча, бо {b['cap_why']})" if b["cap_why"] else ""))
            print("   Усі лінії одного матчу виграють і програють разом: це один ризик, тож ліміт спільний на весь матч.")
            print(f"   Податок 10%: на купоні з цим кефом тримай ставку до {ev['cap']} zł, інакше виплата перейде 2 280 zł.")
        elif ev["verdict"] == "КАНДИДАТ БЕЗ ЦІНИ" and not any(b.get("cal") for b in ev["bets"]):
            can = [L for L in CORE_LINES if L not in _cal.NO_ADVICE_LINES]
            print("   Матч підходить під гіпотезу, але серед кефів немає «менше» на лінії з поправкою calibration "
                  f"({can[0]:g}–{can[-1]:g}): лише вона може стати ставкою.")
        elif ev["verdict"] == "КАНДИДАТ БЕЗ ЦІНИ":
            print("   Матч підходить під гіпотезу, але за цими кефами правило не проходить: пропустити.")
        elif ev["verdict"] == "КАНДИДАТ, ПЕРЕВІР СУПЕРНИЦЮ":
            print("   За кефом правило проходить, але суперниці немає в базі, тож оцінка тримається на припущенні, що вона дебютантка.")
            print("   Знайди її матчі на Flashscore і додай через --results (рахунки з її боку). Без цього бот ставку не радить.")
        else:
            print("   Матч не пройшов відбір, тому ставку бот не радить, навіть якщо кеф виглядає вигідним.")


# ---------- пошук гравчинь ----------
def _core_index(ctx):
    elo, pt = ctx["elo"], ctx["pt"]
    ctx["idx"] = _fs_index(elo, pt, "W")
    low = {k.lower(): k for k in elo.n if pt.get(k) in (None, "W")}
    for k in ctx["C"].prof:
        low.setdefault(k.lower(), k)
    ctx["low"] = low


def _ctx_links(ctx: dict) -> _nl.Links:
    """Рішення власника (name_links.csv) з кешем у ctx: файл перечитується, лише коли змінився (шлях, mtime, розмір),
    тож name-link, записаний після побудови ctx, діє одразу."""
    p = _config.NAME_LINKS_FILE
    try:
        st = os.stat(p)
        sig = (p, st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (p, None, None)
    if "_links" not in ctx or ctx.get("_links_sig") != sig:
        ctx["_links"] = _nl.load_links_safe(p) if sig[1] is not None else _nl.Links()
        ctx["_links_sig"] = sig
        if ctx["_links"].error:                      # битий файл не зупиняє розбір імен: рішень просто немає
            print(f"⚠ {ctx['_links'].error}", file=sys.stderr)
    return ctx["_links"]


def _owner_same(name: str, ctx: dict) -> str | None:
    """Ім'я бази, яким власник підтвердив name (name-link, рішення same), якщо воно є в базі; інакше None."""
    base = _nl.same_as(name, _ctx_links(ctx))
    return ctx["low"].get(base.strip().lower()) if base else None


def _slug_allows(nm: str, own: str, slug: str | None) -> bool:
    """Чи діє рішення власника для скороченого імені розкладу ('Ivanova M.' same 'Maria Ivanova') при slug Apify: ні,
    якщо slug явно про іншу людину ('ivanova-margarita') — не підходить ні словами (slug_pick), ні іншою
    транслітерацією ('iushchenko-valeriia-2' і 'Valeriya Yushchenko' — та сама). Повне ім'я розкладу slug лише
    повторює, а власник зв'язав саме його (зокрема при зміні прізвища): там рішення діє завжди, як і без slug."""
    if not _fs_parse_name(nm)[1]:
        return True
    sp = slug_pick([own], slug)
    if sp is None or sp[0] or translit_match(" ".join(_name_words(str(slug).replace("-", " "))), own):
        return True
    print(f"⚠ name-link «{nm}» -> «{own}» не застосовано: slug «{slug}» — інша людина", file=sys.stderr)
    return False


def translit_hint(name: str, ctx: dict) -> list[tuple[str, str, int]]:
    """Кандидати з бази для імені в іншій транслітерації ('Daria Volkova' -> 'Darya Volkova'): [(ім'я, 'A'|'B',
    матчів)] — лише показати власнику, рішення він записує через name-link. Ім'я з бази або вже
    підтверджене (same) — без кандидатів, відхилені пари (other) — без них; скорочене ('Kokotukha D.') — за словами
    прізвища (util.translit_short_match). Жіночі імена з лічильниками живуть у ctx
    одним dict: на ньому тримається кеш індексу name_links.hints."""
    counts = ctx.get("_w_counts")
    if counts is None:
        elo, pt = ctx["elo"], ctx["pt"]
        counts = ctx["_w_counts"] = {k: n for k, n in elo.n.items() if pt.get(k) in (None, "W")}
    return _nl.hints(name, counts, cache=ctx, links=_ctx_links(ctx))


def core_resolve_fs(name: str, ctx: dict, slug: str | None = None) -> tuple[str, str]:
    """Ім'я з розкладу Flashscore -> (ім'я в базі, статус). ok = збіг однозначний; heur = найімовірніша з кількох тезок;
    none = у базі немає; amb = кілька тезок, вибрати неможливо.
    slug (Apify homePlayerSlug, 'sharma-anandita') вибирає серед кількох повних тезок (T-023): підходить одна — ok (лише
    вкладенням слів, 'Ji Lee' при 'lee-ji-eun' — heur); жодна — скорочений запис бази ('Sharma A.', heur: туди імпорт писав
    нерозпізнаних), а без нього none (іншої людини в базі немає); кілька — далі звичайний вибір серед них. Одна повна тезка
    зі скороченим записом: slug, що впевнено їй підходить, дає ok, інакше — звичайний вибір; одну тезку slug не відкидає.
    Рішення власника (name-link, same; 11.12.2026) важливіше за все це: його ім'я бази — ok, і для скорочених імен,
    якщо slug не про іншу людину (_slug_allows)."""
    idx, low, prof = ctx["idx"], ctx["low"], ctx["C"].prof
    nm = name.strip()
    own = _owner_same(nm, ctx)
    if own and _slug_allows(nm, own, slug):
        return own, "ok"
    alt = swap_order(nm, low, ctx["elo"].n)          # 'Mushika Mio' -> 'Mio Mushika': інший порядок слів, основна історія
    if alt:
        return alt, "ok"
    to = (ctx.get("merged") or {}).get(nm.lower())  # злите в build (data.merge_copies): 'Mediorreal A. V.' -> повне ім'я
    if to and to.lower() in low and low[to.lower()] != own:   # own тут — рішення, яке slug відхилив: не через злиття
        return low[to.lower()], "ok"
    exact = low.get(nm.lower())
    sur, ini = _fs_parse_name(nm)
    uniq = {}
    if ini:
        cands = _fs_cands(idx, sur, ini)
        if len(ini) > 1:
            c2 = [c for c in cands if len(c[2]) > 2 and c[2][1][0].lower() == ini[1]]
            cands = c2 or cands
        for full, n, _ in cands:
            uniq[full] = n
    if exact is not None:
        if not uniq or exact in uniq:
            return exact, "ok"
        uniq[exact] = ctx["elo"].n.get(exact, 0)     # у базі є і скорочений запис (з імпорту), і повні імена тезок
    if not uniq:
        return nm, "none"
    if len(uniq) == 1:
        return next(iter(uniq)), "ok"
    fulls = [f for f in uniq if not _fs_parse_name(f)[1]]      # скорочені записи бази ('Sharma A.') slug не оцінює
    sp = slug_pick(fulls, slug)
    if len(fulls) == 1:                  # одна повна тезка (і скорочений запис): slug лише підтверджує її, не відкидає
        if sp is not None and sp[1]:
            return fulls[0], "ok"
        sp = None
    if sp is not None:
        hit, sure = sp
        if len(hit) == 1:
            return hit[0], "ok" if sure else "heur"
        keep = hit or [f for f in uniq if f not in fulls]     # жодна повна тезка не підходить: лишаються скорочені записи
        if not keep:
            return nm, "none"
        if len(keep) == 1:
            return keep[0], "heur"
        uniq = {f: uniq[f] for f in keep}
    # кілька тезок: спершу ті, хто грав за останні 2 роки бази; якщо така одна, беремо її (з позначкою "перевір")
    rec = {f: n for f, n in uniq.items() if f in prof and prof[f][P_N] and ctx["day"] - prof[f][P_LAST] <= 730}
    if len(rec) == 1:
        return next(iter(rec)), "heur"
    top = sorted((rec or uniq).items(), key=lambda kv: -kv[1])
    if top[0][1] >= 5 and top[0][1] >= 2 * top[1][1]:
        return top[0][0], "heur"
    return nm, "amb"


def core_resolve_any(q, ctx):
    """Ім'я, введене руками ('Blinkova', 'Anna Blinkova', 'Blinkova A.') -> (ім'я, статус, кандидати)."""
    low = ctx["low"]
    q = q.strip()
    own = _owner_same(q, ctx)                        # рішення власника (name-link, same) — раніше за евристики
    if own:
        return own, "ok", []
    alt = swap_order(q, low, ctx["elo"].n)           # як у розкладі: 'Mushika Mio' -> 'Mio Mushika', а не 4 матчі
    if alt:
        return alt, "ok", []
    if q.lower() in low:
        return low[q.lower()], "ok", []
    al = load_aliases()
    if q.lower() in al and al[q.lower()].lower() in low:
        return low[al[q.lower()].lower()], "ok", []
    full, st = core_resolve_fs(q, ctx)
    if st in ("ok", "heur"):
        return full, st, []
    toks = [t for t in re.sub(r"[^\w\s-]", " ", q.lower()).split() if len(t) > 1]
    hits = [k for lk, k in low.items() if toks and all(t in lk.split() for t in toks)]
    if len(hits) == 1:
        return hits[0], "ok", []
    if len(hits) > 1:
        hits.sort(key=lambda k: -ctx["elo"].n.get(k, 0))
        return q, "amb", hits[:8]
    return q, "none", []
