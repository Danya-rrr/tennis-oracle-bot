"""Аналітичне заключення по матчу: бере оцінку Core Engine і пропозиції контори, повертає структурований висновок.

Нічого не ставить і не пише в журнали. «Немає ставки» — повноцінний результат. Правила суворіші за основний відбір:
ставка допускається, лише якщо виграє і песимістична оцінка, і оцінка з урахуванням похибки вибірки (одностороння межа 95 %
з поправкою на кількість запропонованих ринків), дані достатні, кефи свіжі, а матч ще не стартував.
"""
import datetime, json, math, statistics, sys, time

from .config import CORE_MIN_EDGE, DEFAULT_TAX, MAX_KELLY_FRACTION, MAX_STAKE_PCT, PUSH_REFUND_FULL, WIN_TAX_FROM
from .core.distributions import _cls, _mkt_name
from .core.match import _core_ctx_or_exit, _core_index, core_match, core_resolve_any
from .core.state import _dstr
from .core_cmds import _quoted
from .journals.core_log import _read_core_log
from .util import _surf_norm

MAX_ODDS_AGE_S = 15 * 60          # кефи старші за 15 хв не годяться для рішення
MIN_LEAD_S = 10 * 60              # до старту має лишатися хоча б 10 хв
MIN_EFF_SAMPLE = 150.0            # скільки схожих матчів (з вагами) потрібно, щоб довіряти частотам
CLASS_HAIRCUT = 0.06              # залишок для фаворитки з <10 матчів у базі (рідкісний випадок, вибірки малі). Двигун відбору не змінено.
# Поправка до P(виграш) за кількістю матчів слабшої в базі, а не за стрибком «<10 / ≥10». Дані (пари з розривом, «менше 16.5/15.5», tools/research_calibration.py,
# docs/audit/): навчання до 2025-01; прогноз−факт у 2025-01..08 / у незалежному 2025-09..2026: 0–2 матчі +13..15 / +10..11 п.п.; 3–29: +4.5..6 / +2..2.3;
# 30+: 0 / −1..−2. У 2023-24 зсув був лише при 0 матчів (+5.6). Беруться значення нижчі за тюн (не перекладаємо шум), але не нижчі за незалежний тест.
DOG_HAIRCUT_STEPS = ((3, 0.10), (30, 0.03))      # (менше N матчів слабшої, поправка); від 30 матчів поправки немає


def devig(odds_a, odds_b, method="power"):
    """Чесні імовірності з двох кефів. 'proportional' пропорційно, 'power' степеневий (менше завищує аутсайдера).
    Повертає (p_a, p_b, маржа). Маржа = Σ1/odds − 1."""
    if not odds_a or not odds_b or odds_a <= 1.0 or odds_b <= 1.0:
        raise ValueError("кефи мають бути більші за 1")
    qa, qb = 1.0 / odds_a, 1.0 / odds_b
    s = qa + qb
    if method == "proportional" or abs(s - 1.0) < 1e-12:
        return qa / s, qb / s, s - 1.0
    lo, hi = (1.0, 60.0) if s > 1.0 else (0.01, 1.0)       # qa^k + qb^k = 1: при перевазі маржі k > 1
    for _ in range(200):
        k = (lo + hi) / 2.0
        if qa ** k + qb ** k > 1.0:
            lo = k
        else:
            hi = k
    k = (lo + hi) / 2.0
    return qa ** k, qb ** k, s - 1.0


def data_haircut(nf, nd):
    """Поправка до P(виграш) за повнотою даних про пару (див. DOG_HAIRCUT_STEPS)."""
    h = next((v for lim, v in DOG_HAIRCUT_STEPS if nd < lim), 0.0)
    return max(h, CLASS_HAIRCUT if nf < 10 else 0.0)


def _z_one_sided(m):
    """Критичне z для односторонньої межі 95 % з поправкою Шидака на m запропонованих ринків (найкращий з m завищений)."""
    return statistics.NormalDist().inv_cdf(1.0 - 0.05 / max(m, 1))


LEVEL_HAIRCUT = 0.03              # турніри W50 і вище: аудит 2024 і 2025-26 показав зависоку P(менше) на 3 п.п. в обох періодах (docs/AUDIT.md)
HIGH_LEVELS = (50, 60, 75, 80, 100)


def reliability(ev, now_day=None):
    """-> (рівень 'висока'/'середня'/'низька'/'недостатня', причини)."""
    why = []
    n_eff = ev["mk"]["n"]
    if ev["excl"]:
        return "недостатня", ["виключено: " + ", ".join(c for c, _ in ev["excl"])]
    if ev["D"]["n"] == 0:
        why.append("про слабшу гравчиню в базі нічого немає")
    elif ev["D"]["n"] < 3:
        why.append(f"у слабшої лише {ev['D']['n']} матчів у базі")
    if ev["F"]["n"] < 10:
        why.append(f"у фаворитки лише {ev['F']['n']} матчів у базі")
    if n_eff < MIN_EFF_SAMPLE:
        why.append(f"схожих матчів у історії мало (≈{n_eff:.0f})")
    if ev["mk"]["pooled"]:
        why.append("розподіл взято з усіх класів даних разом")
    if any(c == "db_old" for c, _ in ev["data"]):
        why.append("база закінчується задовго до матчу")
    if any(c in ("odds_gap",) for c, _ in ev["neg"]):
        why.append("ринок і модель сильно розходяться")
    level = ev["conf"]
    if ev["D"]["n"] == 0 or ev["F"]["n"] < 10 or n_eff < MIN_EFF_SAMPLE:
        level = "недостатня"
    elif level == "даних недостатньо":
        level = "недостатня"
    return level, why


MARKET_GAP_PP = 0.12             # попередження, якщо модель оптимістичніша за ринок (без маржі) більш ніж на 12 п.п. на тій самій лінії


def _winner_market(ev):
    """Ринок на переможця без маржі (обидва методи) проти оцінки моделі. None, якщо кефів на перемогу не дано."""
    of, od = ev.get("of"), ev.get("od")
    if not of or not od or of <= 1.0 or od <= 1.0:
        return None
    pp_, _, margin = devig(of, od, "power")
    pr_, _, _ = devig(of, od, "proportional")
    return {"fav_odds": of, "dog_odds": od, "margin": margin, "fav_p_power": pp_, "fav_p_proportional": pr_,
            "fav_p_model": ev["mk"]["pw"], "gap_model_minus_market": ev["mk"]["pw"] - pp_ if ev["mk"].get("pw") is not None else None}


def _market_view(b, over, p, pp, fair=None):
    """Ринкова ймовірність «менше» без маржі для тієї самої лінії. ДЖЕРЕЛО СПРАВЕДЛИВОЇ ЦІНИ (B1): якщо є дані Pinnacle (fair = {лінія: {p_under_power, ...}}),
    береться вона; кеф ставки (Superbet) для справедливої ціни не використовується. Лише коли Pinnacle немає, лишається старий шлях: вручну введений
    кеф «більше» (--over) разом із кефом «менше» цієї ж контори (позначається source='quoted_book_manual')."""
    if b["kind"] != "U":
        return None
    f = (fair or {}).get(float(b["key"]))
    if f and not f.get("push_possible") and f.get("p_under_power") is not None:
        return {"over_odds": f.get("pin_over"), "margin": f.get("margin"), "market_p": f["p_under_power"], "gap_pp": p - f["p_under_power"], "source": "pinnacle"}
    if not over:
        return None
    ov = over.get(float(b["key"]))
    if not ov or ov <= 1.0:
        return None
    pu, po, margin = devig(b["odds"], ov, "power")
    return {"over_odds": ov, "margin": margin, "market_p": pu, "gap_pp": p - pu, "source": "quoted_book_manual"}


def _best_alt(markets, best):
    """Найкращий інший ринок за нижньою межею EV (навіть якщо ставки на ньому немає)."""
    rest = [x for x in markets if x is not best]
    top = max(rest, key=lambda x: x["ev_lower_bound"], default=None)
    return None if top is None else {"market": top["market"], "odds": top["odds"], "ev_lower_bound": top["ev_lower_bound"], "decision": top["decision"]}


def _invalidation(best, markets, start_ts, now, max_age_s, odds_age_s):
    """Умови, за яких рекомендація перестає бути чинною (числа, а не загальні слова)."""
    cond = []
    ref = best or max(markets, key=lambda x: x["ev_lower_bound"], default=None)
    if ref and ref["min_odds_to_bet"]:
        cond.append(f"кеф на «{ref['market']}» опустився нижче {ref['min_odds_to_bet']:.2f}")
    if odds_age_s is not None:
        left = max_age_s - odds_age_s
        cond.append(f"кефам більше {max_age_s / 60:.0f} хв (лишилось ≈{max(left, 0) / 60:.0f} хв)")
    if start_ts is not None:
        cond.append(f"до старту менше {MIN_LEAD_S / 60:.0f} хв (залишилось {(start_ts - now) / 60:.0f} хв)")
    cond += ["одна з гравчинь знялась, замінена або матч перенесено/скасовано", "змінилось покриття або турнірна категорія порівняно з вказаними",
             "з'явились результати, яких немає в базі (особливо слабшої гравчині)"]
    return cond


def analyze_match(ev, odds_age_s=None, start_ts=None, now=None, max_age_s=MAX_ODDS_AGE_S, prior=None, haircut=None, level=None, over=None, dq=None, dq_strict=False, fair=None):
    """ev — результат core_match (з quoted-кефами). -> словник із висновком по матчу і по кожному запропонованому ринку.
    haircut: на скільки зменшити P(виграш) при оцінці нижньої межі; за замовчуванням data_haircut (за кількістю матчів слабшої) + рівень турніру.
    dq: рішення про допустимість даних (dataquality.decide / Live.decide_match) або None. Статус — окрема сутність: ймовірності й EV не змінюються;
    INSUFFICIENT_DATA забороняє ставку (NO_BET з причинами), CAUTION лише позначається (dq_strict=True теж блокує).
    over: {лінія: кеф на «більше»} для лінійного де-вігу тоталів (лише інформація, на рішення не впливає, крім попередження про розбіжність)."""
    if haircut is None:
        haircut = data_haircut(ev["F"]["n"], ev["D"]["n"])
        if level is None or level in HIGH_LEVELS:         # рівень невідомий — вважаємо найгірший випадок
            haircut += LEVEL_HAIRCUT
    now = time.time() if now is None else now
    tax = ev["tax"]
    r_push = 1.0 if PUSH_REFUND_FULL else 1.0 - tax
    rel, why = reliability(ev)
    level_known = level is not None
    if not level_known:
        why.append("рівень турніру не вказано: на W50+ модель завищує P(менше) на ≈3 п.п. (--level)")
    n_eff = max(ev["mk"]["n"], 1.0)
    m = len(ev["bets"])
    z = _z_one_sided(m)
    gates = []                                   # причини відмови, спільні для всіх ринків матчу
    if ev["verdict"] in ("ВИКЛЮЧЕНО", "НЕ ПРОЙШОВ", "СЛАБКИЙ"):
        gates.append(f"матч не пройшов відбір: {ev['verdict']}")
    if rel in ("недостатня", "низька"):
        gates.append(f"достовірність даних {rel}")
    if odds_age_s is not None and odds_age_s > max_age_s:
        gates.append(f"кефи застаріли: {odds_age_s / 60:.0f} хв (ліміт {max_age_s / 60:.0f})")
    if odds_age_s is None and m:
        gates.append("невідомо, коли отримано кефи")
    if start_ts is not None and start_ts - now < MIN_LEAD_S:
        gates.append("матч уже стартував або стартує за кілька хвилин" if start_ts > now else "матч уже стартував")
    if dq is not None:
        if dq["status"] == "INSUFFICIENT_DATA":
            gates.append("дані: INSUFFICIENT_DATA: " + "; ".join(t for c, st, t in dq["reasons"] if st == "INSUFFICIENT_DATA"))
        elif dq["status"] == "CAUTION" and dq_strict:
            gates.append("дані: CAUTION (режим --dq-strict блокує): " + "; ".join(t for c, st, t in dq["reasons"]))
    markets = []
    for b in ev["bets"]:
        eff = b["odds"] * (1.0 - tax)
        p, pp = max(b["p"] - haircut, 0.0), b["pp"]
        se = math.sqrt(max(p * (1.0 - p), 1e-9) / n_eff)
        p_low = max(p - z * se, 0.0)
        ev_low = p_low * eff + pp * r_push - 1.0
        net = eff - 1.0
        f = min(MAX_KELLY_FRACTION * ev_low / net, MAX_STAKE_PCT) if (ev_low > 0 and net > 0) else 0.0
        reasons = list(gates)
        if b["e"] < CORE_MIN_EDGE:
            reasons.append(f"очікуваний результат {b['e']:+.1%} нижчий за поріг {CORE_MIN_EDGE:.0%}")
        if b["el"] < 0:
            reasons.append(f"песимістична оцінка від'ємна ({b['el']:+.1%})")
        if ev_low <= 0:
            reasons.append(f"з урахуванням похибки вибірки (n≈{n_eff:.0f}, z={z:.2f}) переваги немає ({ev_low:+.1%})")
        p_loss = max(1.0 - b["p"] - pp, 0.0)
        # кеф, з якого ставка проходить обидва пороги: EV ≥ CORE_MIN_EDGE і нижня межа EV > 0 (кеф росте, коли P менша або невизначеність більша)
        need_edge = (1.0 + CORE_MIN_EDGE - pp * r_push) / (p * (1.0 - tax)) if p > 0 else None
        need_low = (1.0 - pp * r_push) / (p_low * (1.0 - tax)) if p_low > 0 else None
        min_bet = max(need_edge, need_low, b["need"] or 0.0) if need_edge and need_low else None       # b["need"]: поріг двигуна (EV і песимістична оцінка)
        mv = _market_view(b, over, p, pp, fair)
        if mv and mv["gap_pp"] is not None and mv["gap_pp"] > MARKET_GAP_PP:
            reasons.append(f"модель на {mv['gap_pp'] * 100:.0f} п.п. оптимістичніша за ринок без маржі ({mv['market_p']:.1%}): ринок може знати більше")
        markets.append({
            "market": _mkt_name(b["kind"], b["key"]), "kind": b["kind"], "key": b["key"], "odds": b["odds"],
            "p_win": b["p"], "p_push": pp, "p_loss": p_loss, "p_win_lower": p_low,
            "book_implied": 1.0 / b["odds"], "fair_odds": (1.0 - pp) / b["p"] if b["p"] > 0 else None,
            "ev": b["e"], "ev_pessimistic": b["el"], "ev_lower_bound": ev_low,
            # B-EV (15.11.2026): явні, самоузгоджені поля для журналу. ev == ev_model = EV(p_model) (за ним діє поріг CORE_MIN_EDGE, рішення НЕ змінено);
            # ev_adjusted = EV(p_win_adjusted) (та сама формула, ймовірність після поправок: з неї складена межа похибки ev_lower_bound).
            "p_model": b["p"], "ev_model": b["e"], "ev_adjusted": p * eff + pp * r_push - 1.0,
            "profit_if_win_per_unit": net, "breakeven_win_prob": b["be"], "min_odds": b["need"],
            "kelly_fraction": f, "decision": "BET" if not reasons else "NO_BET", "reasons": reasons,
            "min_odds_to_bet": min_bet, "p_win_adjusted": p, "market_view": mv,
            "odds_margin_ok": min_bet is not None and b["odds"] >= min_bet,
        })
    bets = [x for x in markets if x["decision"] == "BET"]
    best = max(bets, key=lambda x: x["ev_lower_bound"], default=None)
    for x in bets:
        if x is not best:
            x["decision"], x["reasons"] = "NO_BET", ["на матч не більше однієї ставки: позиції одного матчу залежні, вибрано ринок з кращою нижньою межею"]
    stake = None
    if best and ev.get("bankroll"):
        eff = best["odds"] * (1.0 - tax)
        stake = min(best["kelly_fraction"] * ev["bankroll"], math.floor(WIN_TAX_FROM / eff))
    conflict = []
    for r in prior or []:
        if r.get("verdict") == "СТАВКА" and best and (r.get("best_kind"), r.get("best_key")) != (best["kind"], str(best["key"])):
            conflict.append(f"у журналі вже є сигнал {r.get('best')} @{r.get('best_odds')} від {r.get('run_ts')}: перевір, що ставка не суперечить йому")
    zl = _z_one_sided(max(len(ev["lines"]), 1))
    alt = []
    for L, p, pl, need in ev["lines"]:
        if not need:
            continue
        pa = max(p - haircut, 0.0)
        pla = max(pa - zl * math.sqrt(max(pa * (1.0 - pa), 1e-9) / n_eff), 0.0)
        mb = max((1.0 + CORE_MIN_EDGE) / (pa * (1.0 - tax)), 1.0 / (pla * (1.0 - tax)), need) if pa > 0 and pla > 0 else None
        alt.append({"line": L, "p_win": p, "min_odds": need, "min_odds_to_bet": mb})
    return {
        "match": f"{ev['n1']} — {ev['n2']}", "favourite": ev["fav"], "underdog": ev["dog"], "surface": ev["surf"], "day": _dstr(ev["day"]),
        "model": {"games_share": ev["share"], "games_share_pessimistic": ev["share_lo"], "effective_sample": ev["mk"]["n"],
                  "score": ev["score"], "engine_verdict": ev["verdict"], "p_favourite_wins": ev["mk"]["pw"], "market_p_favourite": ev["pb"]},
        "reliability": {"level": rel, "reasons": why}, "markets": markets,
        "decision": "BET" if best else "NO_BET", "chosen": best, "stake": stake,
        "data_quality": dq, "match_level_reasons": gates, "conflicts": conflict, "alternative_lines": alt,
        "winner_market": _winner_market(ev), "invalidation": _invalidation(best, markets, start_ts, now, max_age_s, odds_age_s),
        "best_alternative": _best_alt(markets, best),
        "assumptions": {"haircut": haircut, "tax": tax, "push_refund": "повна ставка" if PUSH_REFUND_FULL else "ставка після податку", "z": z,
                        "max_odds_age_s": max_age_s, "min_lead_s": MIN_LEAD_S},
    }


def render(a):
    """Короткий текст висновку."""
    out = [f"{a['match']} | {a['day']} | {a['surface'] or 'покриття ?'} | фаворитка: {a['favourite']}"]
    m = a["model"]
    out.append(f"Модель: ≈{m['games_share']:.0%} геймів у фаворитки (песимістично {m['games_share_pessimistic']:.0%}), "
               f"схожих матчів ≈{m['effective_sample']:.0f}, оцінка відбору {m['score']:.0f}/100, вердикт двигуна: {m['engine_verdict']}")
    out.append(f"Достовірність даних: {a['reliability']['level']}" + (" | " + "; ".join(a["reliability"]["reasons"]) if a["reliability"]["reasons"] else ""))
    w = a.get("winner_market")
    if w:
        out.append(f"Ринок на перемогу: кефи {w['fav_odds']:.2f}/{w['dog_odds']:.2f}, маржа {w['margin']:.1%}; фаворитка без маржі {w['fav_p_power']:.1%} (степеневий) / "
                   f"{w['fav_p_proportional']:.1%} (пропорційний), модель {w['fav_p_model']:.1%}")
    dq = a.get("data_quality")
    if dq:
        out.append(f"ДАНІ: {dq['status']} (правила {dq['version']}/{dq['ruleset']}); прогноз і EV нижче НЕ змінені статусом")
        for c, st, t in dq["reasons"]:
            out.append(f"   · [{c}] {t}")
        if dq["status"] == "CAUTION":
            out.append("   ⚠ невизначеність через обмеження даних: оцінка менш надійна, ніж показують числа")
    for g in a["match_level_reasons"]:
        out.append(f"  ✘ {g}")
    for x in a["markets"]:
        tag = "✔ СТАВКА" if x["decision"] == "BET" else "✘ без ставки"
        out.append(f"{tag}: {x['market']} @{x['odds']:.2f} | виграш {x['p_win']:.1%}, повернення {x['p_push']:.1%}, програш {x['p_loss']:.1%} | "
                   f"EV {x['ev']:+.1%} (песим. {x['ev_pessimistic']:+.1%}, з похибкою вибірки {x['ev_lower_bound']:+.1%}) | "
                   f"беззбитковий кеф {x['min_odds']:.2f}" if x["min_odds"] else f"{tag}: {x['market']} @{x['odds']:.2f} | EV {x['ev']:+.1%}")
        for r in x["reasons"]:
            if r not in a["match_level_reasons"]:
                out.append(f"      · {r}")
        mv = x.get("market_view")
        if mv:
            out.append(f"      · ринок без маржі: менше {mv['market_p']:.1%} (маржа {mv['margin']:.1%}); модель після поправок {x['p_win_adjusted']:.1%}")
        if x.get("min_odds_to_bet"):
            out.append(f"      · ставка прийнятна з кефа {x['min_odds_to_bet']:.2f} (беззбитковий {x['min_odds']:.2f}); {'кеф вище порога' if x['odds_margin_ok'] else 'кеф нижче порога'}")
    if not a["markets"]:
        out.append("Кефів не дано: нижче мінімальний кеф «від» по лініях. Ставка неможлива без ціни.")
        for l in a["alternative_lines"]:
            out.append(f"  менше {l['line']:g}: {l['p_win']:.0%}, брати від {l['min_odds']:.2f}")
    if a.get("best_alternative") and a["decision"] == "BET":
        al = a["best_alternative"]
        out.append(f"Найкращий інший ринок: {al['market']} @{al['odds']:.2f}, нижня межа EV {al['ev_lower_bound']:+.1%} ({al['decision']})")
    for l in a["alternative_lines"]:
        if not any(abs(l["line"] - x["key"]) < 1e-9 for x in a["markets"] if x["kind"] == "U"):
            out.append(f"  інша лінія: менше {l['line']:g} — {l['p_win']:.0%}, беззбитковий кеф {l['min_odds']:.2f}" + (f", для ставки від {l['min_odds_to_bet']:.2f}" if l.get("min_odds_to_bet") else ""))
    if a["stake"]:
        out.append(f"Розмір ставки: {a['stake']:.0f} zł (чверть Келлі за нижньою межею, не більше {MAX_STAKE_PCT:.0%} банку)")
    for c in a["conflicts"]:
        out.append(f"⚠ {c}")
    if a.get("invalidation"):
        out.append("Рекомендація не чинна, якщо: " + "; ".join(a["invalidation"]))
    out.append("ВИСНОВОК: " + ("є статистично обґрунтована перевага" if a["decision"] == "BET" else "ставки немає (це повноцінний результат)"))
    return "\n".join(x for x in out if x)


def parse_over(txt):
    """'16.5=1.80 15.5=1.60' -> {16.5: 1.8, 15.5: 1.6}"""
    out = {}
    for tok in (txt or "").replace(",", ".").split():
        try:
            k, v = tok.split("=")
            out[float(k)] = float(v)
        except ValueError:
            sys.exit(f"--over: очікую 'лінія=кеф', отримано '{tok}'")
    return out


def run_analysis(a, quoted=None, tax=None):
    """Спільне ядро analyze і comp-decide: -> (ev, висновок). Журнали не змінює.
    quoted/tax — кефи й податок однієї контори з analyze --quote (за замовчуванням --lines/--hcp/--s1 і --tax)."""
    ctx = _core_ctx_or_exit()
    _core_index(ctx)
    if a.date:
        try:
            day = datetime.date(int(a.date[:4]), int(a.date[5:7]), int(a.date[8:10])).toordinal()
        except ValueError:
            sys.exit("Дата у форматі РРРР-ММ-ДД")
    else:
        day = datetime.date.today().toordinal()
    names = []
    for q in (a.p1, a.p2):
        nm, st, cands = core_resolve_any(q, ctx)
        if st == "amb":
            sys.exit(f"'{q}': у базі кілька таких гравчинь, уточни ім'я: " + "; ".join(cands))
        names.append((nm, st))
    if names[0][0] == names[1][0]:
        sys.exit("Обидва імені дали ту саму гравчиню")
    o12 = (a.odds1, a.odds2) if (a.odds1 or a.odds2) else None
    qd = quoted if quoted is not None else _quoted(a.lines, a.hcp, a.s1)
    ev = core_match(ctx, names[0][0], names[1][0], _surf_norm(a.surface), day, a.qual, names[0][1], names[1][1], o12,
                    qd, a.tax if tax is None else tax, a.bankroll, lvl=getattr(a, "level", None))
    prior = [r for r in _read_core_log() if r.get("match_day") == datetime.date.fromordinal(day).isoformat()
             and frozenset((r.get("p1"), r.get("p2"))) == frozenset((ev["n1"], ev["n2"]))]
    age = a.odds_age_min * 60 if a.odds_age_min is not None else None
    start = None
    if a.start:
        try:
            start = datetime.datetime.strptime(a.start[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            sys.exit("--start у форматі 2026-11-14T09:00:00 (UTC)")
    from . import dataquality as DQ
    dqd = ctx["dq"].decide_match(ev["fav"], ev["dog"], int(datetime.date.fromordinal(day).strftime("%Y%m%d")), a.level) if ctx.get("dq") else DQ.unassessed()
    res = analyze_match(ev, age, start, prior=prior, level=a.level, over=parse_over(getattr(a, "over", "")), dq=dqd, dq_strict=getattr(a, "dq_strict", False), fair=getattr(a, "fair", None))
    res["start_ts"], res["day_ord"] = start, day
    return ev, res


def analyze_cmd(a):
    """Спостереження без ставок: оцінка матчу, порівняння з кефами, висновок. Журнали не змінює.
    --quote (кілька контор): висновок для кожної контори з її податком, порівняння й повний висновок для найкращої (itfbot/books.py)."""
    from . import books as _books
    from .core_cmds import quotes_or_exit
    quotes = quotes_or_exit(getattr(a, "quote", None))
    if quotes:
        runs = [(q,) + run_analysis(a, q["quoted"], q["tax"]) for q in quotes]
        cmp = _books.compare([(q, ev) for q, ev, _ in runs])
        best = (cmp["best_bet"] or {}).get("book") or runs[0][0]["book"]
        q_b, _, res_b = next(r for r in runs if r[0]["book"] == best)
        if a.json:
            print(json.dumps({"compare": {"rows": cmp["rows"], "best_book": (cmp["best_bet"] or {}).get("book")},
                              "books": {q["book"]: res for q, _, res in runs}}, ensure_ascii=False, indent=1, default=str))
        else:
            print(_books.render(cmp))
            print(f"\nВИСНОВОК ДЛЯ {q_b['name'].upper()} (податок {q_b['tax']:.0%}):")
            print(render(res_b))
        return
    _, res = run_analysis(a)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    else:
        print(render(res))
