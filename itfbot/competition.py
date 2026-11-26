"""Competition Mode: журнал прогнозів з незмінною історією, розрахунок прибутку, звіт і порівняння моделей.

Журнал — competition_log.jsonl, лише дописування. Кожен рядок містить хеш попереднього (ланцюг SHA-256), тому будь-яка правка
чи видалення старого запису ламає `comp-verify`. Це захист від самообману, а не від зловмисника з доступом до файлу: головний хеш
(`comp-verify` його друкує) варто надіслати собі в Telegram на початку й після кожного дня.

Записи:  start (правила, один раз) -> pred (прогноз і рішення ДО матчу) -> result (факти матчу, окремо). Прибуток НЕ зберігається,
а рахується з pred+result за правилами зі start, тому двох різних «правд» немає.
Прогноз приймається, лише якщо системний час запису раніше за вказаний початок матчу, і лише один раз на (модель, матч, ринок).
"""
import datetime, hashlib, json, math, os, re, sys, time, unicodedata
from collections import defaultdict

from . import anchor as _anchor, ledger as _ledger, risk
from .clv import norm_line
from .analysis import run_analysis
from .betting import eff_odds
from .config import DECISION_BOOK, DECISION_EXCLUDED_BOOKS, FAIR_PRICE_BOOK, HERE
from .data import load_matches
from .journals.positions import _parse_market, _pos_won
from .scope import MAIN, in_paper_scope, parse_draw
from .util import norm_name

COMP_LOG = os.path.join(HERE, "competition_log.jsonl")
GENESIS = _ledger.GENESIS
DEFAULT_MODEL = "itfbot"


# ---------- журнал ----------
def read_ledger(path=None):
    return _ledger.read_ledger(path or COMP_LOG)


verify_ledger = _ledger.verify_ledger
_canon, _hash = _ledger._canon, _ledger._hash


def append_record(rtype, data, path=None, now=None):
    return _ledger.append_record(path or COMP_LOG, rtype, data, now)


# ---------- кеф рішення: лише з книги Superbet; ручний = діагностика ----------
MANUAL_NOTE = "діагностика: кеф введено вручну, це не котирування Superbet; без ставки, у статистику Paper Trading не входить"
NO_BOOK_MSG = ("Не записано: для рішення потрібен чинний кеф Superbet з книги кефів (однозначний, свіжий, записаний до рішення). Інша контора не підставляється. "
               "Ручний кеф лише для діагностики: --allow-manual-odds (запис без ставки, поза статистикою).")


def is_diagnostic(p):
    """Запис діагностичний: кеф введено вручну (не з книги Superbet). Такі записи не мають ставки й не входять у статистику Paper Trading."""
    return bool(p.get("diagnostic"))


def main_preds(preds):
    return [p for p in preds if not is_diagnostic(p)]


# ---------- ключі ----------
def make_match_key(p1, p2, day):
    return "|".join(sorted((norm_name(p1), norm_name(p2)))) + "@" + day


# ---------- стан змагання ----------
def get_rules(recs):
    for r in recs:
        if r["type"] == "start":
            return r["data"]
    return None


def settle_profit(pred, outcome, rules):
    """outcome: 'W' | 'L' | 'P' (повернення на цілій лінії) | 'V' (матч скасовано). -> прибуток у zł за правилами змагання."""
    stake, odds, tax = pred["stake"], pred["odds"], rules["tax"]
    if outcome == "W":
        return stake * eff_odds(odds, tax, stake) - stake
    if outcome == "L":
        return -stake
    if outcome == "P":
        return 0.0 if rules.get("push_refund", "after_tax") == "full" else -stake * tax
    return 0.0


def outcome_of(pred, res):
    if res.get("void"):
        return "V"
    w = _pos_won(pred["kind"], pred["key"], res.get("total"), res.get("fav_margin"), res.get("set1"))
    return None if w is None else "P" if w == "push" else "W" if w else "L"


def build_view(recs):
    """-> (rules, preds): кожен pred доповнений seq, outcome ('W','L','P','V' або None) і profit (None, поки не розраховано)."""
    rules = get_rules(recs)
    preds, by_seq, results = [], {}, {}
    for r in recs:
        if r["type"] == "pred":
            p = dict(r["data"], seq=r["seq"], rec_ts=r["ts"], outcome=None, profit=None, close_odds=None)
            preds.append(p)
            by_seq[r["seq"]] = p
        elif r["type"] == "result":
            results[r["data"]["pred"]] = r["data"]
    for seq, res in results.items():
        p = by_seq.get(seq)
        if not p:
            continue
        p["outcome"] = outcome_of(p, res)
        p["close_odds"] = res.get("close_odds")
        if p["outcome"] is not None and rules:
            p["profit"] = settle_profit(p, p["outcome"], rules) if p["stake"] > 0 else 0.0
        p["facts"] = res
    return rules, preds


def _risk_bets(preds, model):
    return [{"stake": p["stake"], "match_key": p["match_key"], "day": p["day"], "ts": p["start_ts"],
             "profit": p["profit"], "outcome": p["outcome"]} for p in preds if p["model"] == model and p["stake"] > 0]


def bankroll_state(rules, preds, model):
    settled = [b for b in _risk_bets(preds, model) if b["profit"] is not None]
    eq, peak, dd = risk.equity_stats(rules["initial_bankroll"], settled)
    return eq, min(eq, rules["initial_bankroll"])


# ---------- запис прогнозу ----------
def record_prediction(model, p1, p2, day, start_ts, markets, fav, level, now=None, path=None, odds_age_s=None, extra=None, draw=None, allow_manual=False):
    """markets: [{kind,key,odds,p_win,p_push,ev,ev_low,stake,reasons}]. Повертає список записаних записів.
    Кидає ValueError при порушенні правил (після старту, дубль, змагання не розпочато). Усе або нічого: дубль у будь-якому ринку скасовує весь запис."""
    path = path or COMP_LOG
    if draw is not None and not in_paper_scope(draw):
        raise ValueError(f"поза межами Paper Trading: клас сітки {draw}. Тимчасово підтримується лише ITF Women Main Draw (MAIN); кваліфікації й невідомі виключено")
    recs = read_ledger(path)
    rules = get_rules(recs)
    if rules is None:
        raise ValueError("змагання не розпочато: спершу comp-start")
    now = time.time() if now is None else now
    if start_ts is None or now >= start_ts:
        raise ValueError("прогноз приймається лише до початку матчу (час старту обов'язковий і має бути в майбутньому)")
    mk = make_match_key(p1, p2, day)
    _, preds = build_view(recs)
    for m in markets:
        if m.get("odds_source") != "book" and not allow_manual:       # єдина точка запису: кеф рішення лише з книги (Superbet); інакше відмова
            raise ValueError(f"кеф {m['kind']}{m['key']} не з книги кефів Superbet (odds_source={m.get('odds_source')!r}): ручний кеф лише з allow_manual / --allow-manual-odds (діагностика)")
        diag = m.get("odds_source") != "book"
        if any(p["model"] == model and p["match_key"] == mk and p["kind"] == m["kind"] and str(p["key"]) == str(m["key"]) and is_diagnostic(p) == diag for p in preds):
            raise ValueError(f"прогноз {model} на {m['kind']}{m['key']} цього матчу вже зафіксовано і зміні не підлягає")
    out = []
    for m in markets:
        diag = m.get("odds_source") != "book"
        stake = 0.0 if diag else m.get("stake", 0.0)
        data = {"model": model, "match_key": mk, "p1": p1, "p2": p2, "day": day, "start_ts": start_ts, "fav": fav, "level": level,
                "kind": m["kind"], "key": str(m["key"]), "odds": m["odds"], "odds_age_s": odds_age_s,
                "odds_ts": now - odds_age_s if odds_age_s is not None else None,
                "p_win": m["p_win"], "p_push": m.get("p_push", 0.0), "ev": m.get("ev"), "ev_low": m.get("ev_low"),
                "stake": stake, "decision": "BET" if stake > 0 else "NO_BET", "reasons": list(m.get("reasons", [])) + ([MANUAL_NOTE] if diag else []),
                "tax": rules["tax"], "book": rules["book"]}
        if diag:
            data["diagnostic"] = True
        if draw is not None:
            data["draw"] = draw
        data["fair_book"] = FAIR_PRICE_BOOK                       # B1: звідки справедлива ціна (кеф ставки = book; вони не змішуються)
        for k in ("p_model", "ev_model", "ev_adjusted"):          # EV-узгодженість: кожен EV прив'язаний до своєї ймовірності
            if m.get(k) is not None:
                data[k] = m[k]
        if m.get("p_model") is not None:
            data["ev_basis"] = "ev = ev_model = EV(p_model, odds); ev_adjusted = EV(p_win, odds); поріг EV діє на ev_model, межа похибки ev_low складена з p_win"
        for k in ("odds_source", "odds_obs_seq", "odds_obs_ts", "fixture_id", "odds_book_note",        # походження кефа рішення (D12) і Pinnacle (B1)
                  "p_fair_pinnacle", "p_fair_pinnacle_prop", "pinnacle_under", "pinnacle_over", "pinnacle_margin", "pinnacle_obs_ts", "pinnacle_obs_seq", "fair_note"):
            if m.get(k) is not None:
                data[k] = m[k]
        if diag:
            data["odds_source"] = "manual"                           # маркування: це не котирування Superbet
        if extra:
            data.update(extra)
        out.append(append_record("pred", data, path, now))
    return out


# ---------- метрики ----------
def _brier_pairs(preds):
    out = []
    for p in preds:
        if p["outcome"] in ("W", "L"):
            pw = p["p_win"] / max(1.0 - p["p_push"], 1e-9)
            out.append((min(max(pw, 1e-4), 1 - 1e-4), 1.0 if p["outcome"] == "W" else 0.0))
    return out


def _clv(bets):
    cl = [(p["odds"], p["close_odds"]) for p in bets if p.get("close_odds") and p.get("outcome") != "V"]       # скасовані матчі в CLV не входять (D13)
    return sum(o / c - 1 for o, c in cl) / len(cl) if cl else None


def summarize(preds, rules):
    preds = main_preds(preds)                                        # діагностичні (ручний кеф) у статистику не входять
    bets = [p for p in preds if p["stake"] > 0 and p["profit"] is not None]
    pairs = _brier_pairs(preds)
    live = [p for p in bets if p["outcome"] != "V"]
    staked = sum(p["stake"] for p in live)
    profit = sum(p["profit"] for p in bets)
    dec = [p for p in bets if p["outcome"] in ("W", "L")]
    eq, peak, dd = risk.equity_stats(rules["initial_bankroll"], [{"ts": p["start_ts"], "profit": p["profit"]} for p in bets])
    roi = profit / staked if staked else None
    se = math.sqrt(sum((p["profit"] - roi * p["stake"]) ** 2 for p in live)) / staked if staked else None
    return {
        "predictions": len(preds), "settled_predictions": len(pairs), "bets": len(bets),
        "bets_open": sum(1 for p in preds if p["stake"] > 0 and p["profit"] is None),
        "wins": sum(1 for p in dec if p["outcome"] == "W"), "decided_bets": len(dec), "staked": staked, "profit": profit,
        "roi": roi, "roi_se": se, "end_bankroll": eq, "return_on_bankroll": profit / rules["initial_bankroll"],
        "max_drawdown": dd, "max_drawdown_pct": dd / rules["initial_bankroll"],
        "brier": sum((p - y) ** 2 for p, y in pairs) / len(pairs) if pairs else None,
        "log_loss": -sum(y * math.log(p) + (1 - y) * math.log(1 - p) for p, y in pairs) / len(pairs) if pairs else None,
        "avg_expected_ev": (sum(p["ev"] for p in bets if p["ev"] is not None) / len(bets)) if bets else None,
        "clv": _clv(bets),
    }


def compare_models(preds, a, b):
    """Парне порівняння Brier на ринках, які розраховані в обох моделей. -> (n, brier_a, brier_b, різниця a-b, SE різниці)."""
    key = lambda p: (p["match_key"], p["kind"], str(p["key"]))
    preds = main_preds(preds)
    A = {key(p): p for p in preds if p["model"] == a and p["outcome"] in ("W", "L")}
    B = {key(p): p for p in preds if p["model"] == b and p["outcome"] in ("W", "L")}
    d, ba, bb = [], [], []
    for k in sorted(A.keys() & B.keys()):
        y = 1.0 if A[k]["outcome"] == "W" else 0.0
        pa = A[k]["p_win"] / max(1 - A[k]["p_push"], 1e-9)
        pb = B[k]["p_win"] / max(1 - B[k]["p_push"], 1e-9)
        ba.append((pa - y) ** 2)
        bb.append((pb - y) ** 2)
        d.append((pa - y) ** 2 - (pb - y) ** 2)
    n = len(d)
    if n < 2:
        return n, None, None, None, None
    m = sum(d) / n
    se = math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n)
    return n, sum(ba) / n, sum(bb) / n, m, se


def _fmt(x, f="{:.4f}", none="—"):
    return none if x is None else f.format(x)


def render_report(recs):
    rules, preds = build_view(recs)
    if rules is None:
        return "Змагання не розпочато (comp-start)."
    out = [f"ЗМАГАННЯ «{rules.get('name', '')}» | контора {rules['book']} | податок {rules['tax']:.0%} | старт. банк {rules['initial_bankroll']:.0f} zł | "
           f"повернення на цілій лінії: {'уся ставка' if rules.get('push_refund') == 'full' else 'ставка після податку'} | "
           f"період {rules.get('from') or '…'} — {rules.get('to') or '…'}"]
    ok, msg = verify_ledger(recs)
    out.append(("Журнал: " if ok else "⚠ ЖУРНАЛ ПОРУШЕНО: ") + msg)
    diag = [p for p in preds if is_diagnostic(p)]
    preds = main_preds(preds)
    if diag:
        out.append(f"Діагностичних записів (кеф введено вручну, не Superbet): {len(diag)}. Ставок немає, у статистику нижче вони НЕ входять.")
    models = sorted({p["model"] for p in preds})
    if not models:
        return "\n".join(out + ["Прогнозів ще немає."])
    names = {"U": "тотал менше", "H": "фора", "S": "рахунок 1-го сету"}
    for m in models:
        mp = [p for p in preds if p["model"] == m]
        s = summarize(mp, rules)
        out.append(f"\n== Модель {m}: прогнозів {s['predictions']} (розраховано {s['settled_predictions']}), ставок {s['bets']} (відкритих {s['bets_open']})")
        ci = 1.96 * s["roi_se"] if s["roi_se"] is not None else None
        out.append(f"   Виграно {s['wins']} з {s['decided_bets']} | поставлено {s['staked']:.0f} zł | результат {s['profit']:+.2f} zł | "
                   f"ROI=Yield {_fmt(s['roi'], '{:+.1%}')} (±{_fmt(ci, '{:.1%}')}, 95 %) | доходність банку {s['return_on_bankroll']:+.1%} | "
                   f"банк {s['end_bankroll']:.0f} zł | макс. просадка {s['max_drawdown']:.0f} zł ({s['max_drawdown_pct']:.1%})")
        out.append(f"   Brier {_fmt(s['brier'])} (монетка 0.2500) | log loss {_fmt(s['log_loss'])} | "
                   f"сер. очікуваний EV ставок {_fmt(s['avg_expected_ev'], '{:+.1%}')} | CLV {_fmt(s['clv'], '{:+.1%}')}")
        ds = defaultdict(int)
        for p in {(q["match_key"]): q for q in mp}.values():
            ds[p.get("data_status") or "не записано (старий журнал)"] += 1
        out.append("   Якість даних (матчів за статусом, окремо від прогнозу): " + ", ".join(f"{k}: {v}" for k, v in sorted(ds.items())))
        dr = defaultdict(int)
        for p in {(q["match_key"]): q for q in mp}.values():
            dr[p.get("draw") or "не записано (старий журнал)"] += 1
        out.append("   Клас сітки (матчів): " + ", ".join(f"{k}: {v}" for k, v in sorted(dr.items()))
                   + " | Paper Trading приймає лише MAIN; записи без класу походять зі старих журналів і до основної сітки не зараховуються автоматично")
        kinds = defaultdict(list)
        for p in mp:
            kinds[p["kind"]].append(p)
        out.append("   За ринками:")
        for k, lst in sorted(kinds.items()):
            sk = summarize(lst, rules)
            out.append(f"      {names[k]:<18} прогнозів {sk['predictions']:>3} | ставок {sk['bets']:>3} | результат {sk['profit']:+8.2f} | "
                       f"ROI {_fmt(sk['roi'], '{:+.1%}')} | Brier {_fmt(sk['brier'])}")
        for k in sorted({p["key"] for p in kinds.get("U", [])}, key=float):
            sk = summarize([p for p in kinds["U"] if p["key"] == k], rules)
            out.append(f"         менше {k:<6} прогнозів {sk['predictions']:>3} | ставок {sk['bets']:>3} | результат {sk['profit']:+8.2f} | "
                       f"ROI {_fmt(sk['roi'], '{:+.1%}')} | Brier {_fmt(sk['brier'])}")
        if s["bets"] < 30:
            out.append(f"   Вибірка: {s['bets']} ставок. Для різниці ROI в кілька відсотків потрібні сотні; три дні дають шум більший за сигнал. "
                       "Brier за прогнозами надійніший за ROI.")
    for i in range(len(models)):
        for j in range(i + 1, len(models)):
            n, ba, bb, d, se = compare_models(preds, models[i], models[j])
            if d is None:
                out.append(f"\nПорівняння {models[i]} vs {models[j]}: спільних розрахованих ринків {n}, замало.")
            else:
                z = d / se if se else 0.0
                verdict = "різниця в межах шуму" if abs(z) < 1.96 else (f"краща {models[i]}" if d < 0 else f"краща {models[j]}")
                out.append(f"\nПорівняння {models[i]} vs {models[j]} на {n} спільних ринках: Brier {ba:.4f} vs {bb:.4f}, "
                           f"різниця {d:+.4f} ±{1.96 * se:.4f} -> {verdict}")
    return "\n".join(out)


# ---------- команди ----------
def _need_started():
    recs = read_ledger()
    rules = get_rules(recs)
    if rules is None:
        sys.exit("Змагання не розпочато: python3 itf_bot.py comp-start --bankroll 1000")
    return recs, rules


def _day_iso(start_ts):
    return datetime.datetime.fromtimestamp(start_ts, datetime.timezone.utc).strftime("%Y-%m-%d")


def comp_start_cmd(a):
    recs = read_ledger()
    if get_rules(recs):
        sys.exit("Змагання вже розпочато, правила змінити не можна. Нове змагання = інший файл журналу (перейменуй старий).")
    if a.bankroll <= 0:
        sys.exit("Банк має бути більший за 0")
    if str(a.book).strip().lower() in DECISION_EXCLUDED_BOOKS:
        sys.exit(f"Книга {a.book} виключена з рішень (config.DECISION_EXCLUDED_BOOKS). Кефи ставки беруться з {DECISION_BOOK}.")
    rules = {"name": a.name, "initial_bankroll": float(a.bankroll), "book": a.book, "tax": float(a.tax),
             "push_refund": "full" if a.push_refund == "full" else "after_tax", "from": a.date_from, "to": a.date_to}
    r = append_record("start", rules)
    print(f"Змагання розпочато. Правила зафіксовано (запис #{r['seq']}, хеш {r['hash'][:16]}). Збережи цей хеш окремо (напр. у Telegram).")


def comp_decide_cmd(a, resolver=None):
    """Аналіз матчу (як analyze) + контроль ризику + запис у журнал. Записує ВСІ запропоновані ринки (для Brier), ставка лише на обраному."""
    recs, rules = _need_started()
    if not a.start:
        sys.exit("--start обов'язковий: без часу старту прогноз не можна зафіксувати «до матчу»")
    _, preds = build_view(recs)
    eq, base = bankroll_state(rules, preds, a.model)
    a.bankroll, a.tax = base, rules["tax"]
    allow_manual = bool(getattr(a, "allow_manual_odds", False))
    if not allow_manual and (getattr(a, "hcp", None) or getattr(a, "s1", None)):
        print("Фора й 1-й сет вводяться вручну: у Paper Trading лише тотал «менше» із книги Superbet, ці ринки не розглядаються (діагностика: --allow-manual-odds).")
        a.hcp = a.s1 = None
    ev, res = run_analysis(a)
    book_meta, book_ok = {}, False
    if resolver is not None and res.get("start_ts"):
        r = resolver(a, ev, res, rules, time.time())
        book_ok = bool(r and r.get("lines"))
        if r:
            book_meta = r.get("meta") or {}
            print(r["info"])
            a.fair = r.get("fair")                     # справедлива ціна Pinnacle (лише для попереджень про розрив із ринком); EV за нею НЕ рахується
            if r.get("lines"):
                a.lines, a.odds_age_min = r["lines"], r["age_min"]
                ev, res = run_analysis(a)
            elif a.fair:
                ev, res = run_analysis(a)
    if not book_ok and not allow_manual:                             # типова поведінка (рішення власника 15.11.2026): без кефа Superbet рішення пропускається
        print(NO_BOOK_MSG)
        return
    draw = parse_draw(getattr(a, "draw", None))
    now = time.time()
    age = a.odds_age_min * 60 if a.odds_age_min is not None else None
    day = _day_iso(res["start_ts"])
    mk = make_match_key(ev["n1"], ev["n2"], day)
    chosen, stake, why = res["chosen"], 0.0, []
    if chosen and res["stake"]:
        stake, why = risk.check_bet(res["stake"], age, res["start_ts"], now, rules["initial_bankroll"], _risk_bets(preds, a.model), mk, day)
    markets = []
    for x in res["markets"]:
        is_ch = chosen is not None and x is chosen
        markets.append({"kind": x["kind"], "key": x["key"], "odds": x["odds"], "p_win": x["p_win_adjusted"], "p_push": x["p_push"],
                        "ev": x["ev"], "ev_low": x["ev_lower_bound"], "p_model": x.get("p_model"), "ev_model": x.get("ev_model"), "ev_adjusted": x.get("ev_adjusted"), "stake": stake if is_ch else 0.0,
                        "reasons": list(x["reasons"]) + (why if is_ch else []),
                        **(book_meta.get(norm_line(x["key"]), {}) if x["kind"] == "U" else {})})
    print(f"{res['match']} | модель {a.model} | банк розміру {base:.0f} zł (поточний {eq:.0f}) | дані: {(res.get('data_quality') or {}).get('status', 'н/д')}")
    if chosen:
        print(f"Обраний ринок: {chosen['market']} @{chosen['odds']:.2f}, EV {chosen['ev']:+.1%} (нижня межа {chosen['ev_lower_bound']:+.1%}); "
              f"за Келлі {res['stake'] or 0:.0f} zł -> після ризик-контролю {stake:.0f} zł")
        for w in why:
            print(f"   ризик: {w}")
    else:
        print("Ставки немає: " + ("; ".join(res["match_level_reasons"]) or "жоден ринок не пройшов пороги"))
    if not allow_manual:
        markets = [m for m in markets if m.get("odds_source") == "book"]       # ринки без кефа Superbet з книги не фіксуються
    if not markets:
        print("Кефів не дано: нічого фіксувати.")
        return
    if not in_paper_scope(draw):
        print(f"Не записано: клас сітки {draw}. Paper Trading тимчасово лише для ITF Women Main Draw; вкажи --draw main, якщо ТИ ПІДТВЕРДЖУЄШ, що це основна сітка. "
              "Кваліфікації виключено; бот сам основну сітку не вгадує (відсутність ознаки кваліфікації не доводить основну сітку).")
        return
    if a.dry:
        print("(--dry: у журнал не записано)")
        return
    try:
        written = record_prediction(a.model, ev["n1"], ev["n2"], day, res["start_ts"], markets, ev["fav"], a.level, odds_age_s=age, draw=draw,
                                    extra={"reliability": res["reliability"]["level"], "engine_verdict": res["model"]["engine_verdict"],
                                                                "data_status": (res.get("data_quality") or {}).get("status"), "data_rules": (res.get("data_quality") or {}).get("version"),
                                                                "data_reasons": [c for c, _, _ in (res.get("data_quality") or {}).get("reasons", [])]},
                                    allow_manual=allow_manual)
    except ValueError as e:
        sys.exit("Не записано: " + str(e))
    print(f"Зафіксовано записів: {len(written)} (#{written[0]['seq']}-#{written[-1]['seq']}), змінити їх неможливо.")
    _anchor_hint()


def comp_add_cmd(a):
    """Прогноз іншої (сторонньої) моделі в тому самому журналі й за тими самими ризик-правилами."""
    recs, rules = _need_started()
    if not getattr(a, "allow_manual_odds", False):
        sys.exit("comp-add: кеф сторонньої моделі вводиться вручну і не є котируванням Superbet, тому в Paper Trading не потрапляє. "
                 "Діагностичний запис (без ставки, поза статистикою): --allow-manual-odds.")
    if not (0.0 < a.p < 1.0):
        sys.exit("--p має бути між 0 і 1")
    if a.odds <= 1.0:
        sys.exit("Кеф має бути більший за 1")
    kind, key = _parse_market(a.market)
    if kind in ("H", "S") and not a.fav:
        sys.exit("Для форі і рахунку сету потрібна --fav (гравчиня, з боку якої рахується ринок)")
    try:
        start = datetime.datetime.strptime(a.start[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        sys.exit("--start у форматі 2026-11-14T09:00:00 (UTC)")
    age = a.odds_age_min * 60 if a.odds_age_min is not None else None
    _, preds = build_view(recs)
    day = _day_iso(start)
    mk = make_match_key(a.p1, a.p2, day)
    stake, why = 0.0, []
    if a.stake and a.stake > 0:
        stake, why = risk.check_bet(a.stake, age, start, time.time(), rules["initial_bankroll"], _risk_bets(preds, a.model), mk, day)
    draw = parse_draw(getattr(a, "draw", None))
    if not in_paper_scope(draw):
        sys.exit(f"Не записано: клас сітки {draw}. Paper Trading тимчасово лише для ITF Women Main Draw; вкажи --draw main, якщо ти підтверджуєш, що це основна сітка.")
    ev = a.p * eff_odds(a.odds, rules["tax"]) + a.push * (1.0 - rules["tax"]) - 1.0
    m = {"kind": kind, "key": key, "odds": a.odds, "p_win": a.p, "p_push": a.push, "ev": ev, "ev_low": None, "stake": stake, "reasons": why}
    if a.dry:
        print(f"(--dry) ставка {a.stake or 0:.0f} -> {stake:.0f} zł; " + "; ".join(why))
        return
    try:
        r = record_prediction(a.model, a.p1, a.p2, day, start, [m], a.fav, None, odds_age_s=age, draw=draw, allow_manual=True)
    except ValueError as e:
        sys.exit("Не записано: " + str(e))
    print(f"Зафіксовано #{r[0]['seq']}: {a.model} | {a.p1} — {a.p2} | {a.market} @{a.odds:.2f} | P={a.p:.1%} | ставка {stake:.0f} zł"
          + "".join(f"\n   ризик: {w}" for w in why))


def _facts_from_match(pred, m):
    fav_w = (m["w"] == pred["fav"]) if pred.get("fav") else None
    f = {"total": m["total"], "source": "base"}
    if m.get("gw") is not None and fav_w is not None:
        f["fav_margin"] = m["gw"] - m["gl"] if fav_w else m["gl"] - m["gw"]
    if m.get("sets") and fav_w is not None:
        x, y = m["sets"][0]
        f["set1"] = f"{x}-{y}" if fav_w else f"{y}-{x}"
    return f


def comp_settle_cmd(a):
    recs, rules = _need_started()
    _, preds = build_view(recs)
    open_ = [p for p in preds if p["outcome"] is None]
    if not open_ and (a.auto or a.seq is None):
        print("Відкритих прогнозів немає.")
        return
    done = 0
    if a.auto:
        idx = defaultdict(list)
        dmin = min(p["day"] for p in open_).replace("-", "")
        for m in load_matches():
            if m["tour"] == "W" and m["date"] >= int(dmin) - 8:
                idx[frozenset((norm_name(m["w"]), norm_name(m["l"])))].append(m)
        for p in open_:
            if p["start_ts"] > time.time():
                continue
            d0 = datetime.date.fromisoformat(p["day"]).toordinal()
            for m in idx.get(frozenset((norm_name(p["p1"]), norm_name(p["p2"]))), []):
                md = datetime.date(m["date"] // 10000, m["date"] // 100 % 100, m["date"] % 100).toordinal()
                if abs(md - d0) > 7:
                    continue
                if m["total"] is None or m["ret"]:
                    print(f"   #{p['seq']}: матч не дограно (зняття). Розрахунок за правилами контори вручну: comp-settle {p['seq']} --void | --total ...")
                    break
                facts = _facts_from_match(p, m)
                if outcome_of(p, facts) is None:
                    break
                append_record("result", dict(facts, pred=p["seq"]))
                done += 1
                break
    else:
        if a.seq is None:
            sys.exit("Дай номер прогнозу або --auto")
        p = next((x for x in preds if x["seq"] == a.seq), None)
        if p is None:
            sys.exit(f"Прогнозу #{a.seq} немає")
        if p["outcome"] is not None:
            sys.exit(f"Прогноз #{a.seq} уже розраховано, зміні не підлягає")
        facts = {"source": "manual", "void": bool(a.void)}
        for k, v in (("total", a.total), ("fav_margin", a.margin), ("set1", a.set1.replace(":", "-") if a.set1 else None), ("close_odds", a.close)):
            if v is not None:
                facts[k] = v
        for x in [x for x in open_ if x["match_key"] == p["match_key"]]:      # факти матчу однакові для всіх моделей і ринків цього матчу
            if outcome_of(x, facts) is not None:
                append_record("result", dict(facts, pred=x["seq"]))
                done += 1
        if not done:
            sys.exit("Бракує фактів для цього ринку: дай --total / --margin / --set1 або --void")
    print(f"Розраховано прогнозів: {done}. Відкритих лишилось: {len(open_) - done}.")
    if done:
        _anchor_hint()


def comp_report_cmd(a):
    print(render_report(read_ledger()))


def _anchor_hint():
    n = _anchor.unanchored("competition", COMP_LOG)
    if n:
        print(f"Якір: {n} записів журналу без зовнішнього якоря. Зроби `ledger-anchor` і скопіюй рядок ПОЗА машину (інакше відрізання хвоста непомітне).")


def comp_verify_cmd(a):
    ok, msg = verify_ledger(read_ledger())
    print(("OK: " if ok else "ПОРУШЕНО: ") + msg)
    ok2, text = _anchor.check("competition", COMP_LOG, getattr(a, "anchors", None) or ())
    print(text)
    if not (ok and ok2):
        sys.exit(1)
