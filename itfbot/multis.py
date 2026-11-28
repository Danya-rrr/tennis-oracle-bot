"""Экспрессы из двух матчей: только показ (ставит человек), журнала нет. Решение владельца 27.11.2026:
ноги — только то, что бот и так советует одиночно; ровно две ноги; правило то же, что у одиночной ставки.

Нога матча — линия «меньше» из «Ставить» с минимальным кэфом в диапазоне 1.43–2.00 (★), самая дешёвая из них (самая вероятная).
Экспресс ставится, только если КАЖДАЯ нога не ниже своего кэфа: тогда общий кэф не ниже произведения порогов, и правило
одиночной ставки (ожидаемо ≥ +10 % после налога и не в минус по пессимистичной оценке) для купона выполняется — налог
платится один раз с купона. Матчи разные и без общих игроков, вероятности перемножаются (независимость — допущение).
Отбор, пороги и поправка не меняются: модуль лишь комбинирует уже готовые прогнозы.
"""
from itertools import combinations

from . import calibration as _cal
from .config import CORE_MIN_EDGE, MULTI_SHOW, ODDS_HI, ODDS_LO, WIN_TAX, WIN_TAX_FROM


def leg(e, tax):
    """Нога экспресса из прогноза матча -> {e, line, p, pl, need, odds} или None (нет линии с порогом ★).
    p, pl — вероятности «меньше» с поправкой (pl — пессимистичная); odds — кэф конторы на эту линию, если известен."""
    pp = {L: (p, pl) for L, p, pl, _n in e["lines"] if p is not None and pl is not None}
    for L, k in _cal.entries(e, tax):                     # по возрастанию минимального кэфа
        if ODDS_LO <= k <= ODDS_HI:
            p, pl = pp[L]
            q = [b["odds"] for b in e.get("bets", ()) if b.get("kind") == "U" and b.get("key") == L and b.get("odds")]
            return {"e": e, "line": L, "p": _cal.under(p), "pl": _cal.under(min(pl, p)), "need": k, "odds": max(q) if q else None}
    return None


def passes(p, pl, odds, tax, edge=CORE_MIN_EDGE):
    """Правило одиночной ставки для всего купона: p·кэф·(1−налог) ≥ 1+edge и pl·кэф·(1−налог) ≥ 1."""
    eff = odds * (1.0 - tax)
    return p * eff >= 1.0 + edge - 1e-9 and pl * eff >= 1.0 - 1e-9


def _players(e):
    return {e["fav"], e["dog"]}


def doubles(evs, tax, ok=None, k=MULTI_SHOW):
    """Экспрессы из двух ног: разные матчи одного дня без общих игроков (2-й круг квалификации зависит от 1-го).
    ok(e) — советует ли бот матч одиночно (в Telegram — метка не ⚪). Экспрессы не делят ноги: по убыванию шанса берётся
    лучшая пара, затем лучшая из оставшихся матчей и т.д. (жадно). -> до k словарей по убыванию шанса:
    {legs, p, need, odds, ev, ok}: need — минимальный общий кэф; odds, ev — общий кэф конторы и ожидаемый итог после налога;
    ok — у конторы обе ноги не ниже своих порогов."""
    legs = [x for x in (leg(e, tax) for e in evs if ok is None or ok(e)) if x]
    out = []
    for a, b in combinations(legs, 2):
        if a["e"].get("day") != b["e"].get("day") or _players(a["e"]) & _players(b["e"]):
            continue
        p, need = a["p"] * b["p"], a["need"] * b["need"]
        if not passes(p, a["pl"] * b["pl"], need, tax):   # защитная проверка: при порогах ног из entries выполняется всегда
            continue
        src_a, src_b = (a["e"].get("meta") or {}).get("src"), (b["e"].get("meta") or {}).get("src")
        mixed = bool(a["odds"] and b["odds"]) and not (src_a and src_a == src_b)   # кэфы разных контор в один купон не сложить
        odds = a["odds"] * b["odds"] if a["odds"] and b["odds"] and not mixed else None
        out.append({"legs": (a, b), "p": p, "need": need, "odds": odds, "mixed": mixed,
                    "ev": p * odds * (1.0 - tax) - 1.0 if odds else None,
                    "ok": bool(odds) and a["odds"] >= a["need"] and b["odds"] >= b["need"]})
    out.sort(key=lambda d: (-d["p"], d["need"]))
    pick, used = [], set()                         # без общих ног (решение владельца 27.11.2026): матч — не больше чем в одном экспрессе
    for d in out:
        ids = {id(x["e"]) for x in d["legs"]}
        if ids & used:
            continue
        pick.append(d)
        used |= ids
        if len(pick) == k:
            break
    return pick


def text(ds, tax, label):
    """Строки для консоли и Telegram. label(e) — как назвать матч ноги. Пусто, если экспрессов нет."""
    if not ds:
        return []
    out = [f"Экспрессы из 2 матчей — можно вместе с одиночными (налог {tax:.0%} один раз с купона):"]
    for d in ds:
        s = " + ".join(f"{label(x['e'])} <{x['line']:g} от {x['need']:.2f}" for x in d["legs"])
        s += f" → шанс {d['p']:.0%}, общий кэф от {d['need']:.2f}"
        if d["odds"]:
            s += f" · у конторы @{d['odds']:.2f} → {100 * d['ev']:+.0f}%"
            if not d["ok"]:
                s += " (одна нога ниже своего кэфа — по правилу не ставить)"
        elif d.get("mixed"):
            s += " · кэфы ног из разных контор — общий кэф смотри в одном купоне"
        out.append("• " + s)
    out.append(f"Ставить экспресс, только если КАЖДЫЙ кэф не ниже своего порога. Заходит, только если зайдут обе ноги: "
               f"проигрывает чаще одиночных. Выплата больше {WIN_TAX_FROM:.0f} zł — ещё {WIN_TAX:.0%} налога.")
    out.append("Матч — не больше чем в одном экспрессе, но ноги — те же матчи, что и одиночные. "
               "В дневной лимит ставок экспрессы не входят.")
    return out
