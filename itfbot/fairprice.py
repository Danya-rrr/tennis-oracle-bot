"""Справедлива ціна Pinnacle на момент рішення (B1). Чисті функції над книгою кефів; мережі немає, нічого не пише.

Роль Pinnacle (config.FAIR_PRICE_BOOK): ринкові кефи, зняття маржі, безмаржева ймовірність, опорна ціна й закриття для CLV. На ставку не годиться.
Роль Superbet (config.DECISION_BOOK): кеф потенційної ставки; EV рахується з прогнозної ймовірності моделі й ФАКТИЧНОГО кефа Superbet (analysis.py).
Ці дві речі не змішуються: Pinnacle НЕ підставляється замість кефа ставки, Superbet НЕ використовується для справедливої ціни.

pinnacle_fair бере лише спостереження, які на момент рішення (now) вже були зроблені (obs_ts ≤ now) і записані в журнал (rec_ts ≤ now), з машинного джерела
OddsPapi (не історія постфактум), обидва боки ринку з одного опитування, не старші за ліміт ризик-контролю. Інакше (None, код); значення не вгадується.
Коди: OK | NO_OBS | NOT_MACHINE_SOURCE | PAIR_MISMATCH (боки з різних опитувань) | AMBIGUOUS_ODDS | AMBIGUOUS_FIXTURE | STALE | START_MISMATCH | PUSH_LINE.
"""
from . import clv as _clv
from . import risk
from .config import FAIR_PRICE_BOOK


def pinnacle_fair(obs, match_key, line, now, start_ts=None, max_age_s=None, book=None):
    book = book or FAIR_PRICE_BOOK
    max_age_s = risk.MAX_ODDS_AGE_S if max_age_s is None else max_age_s
    ln = _clv.norm_line(line)
    try:
        if float(ln) == int(float(ln)):                 # ціла лінія: є push, двохвиходна безмаржева ймовірність була б хибною
            return None, "PUSH_LINE"
    except ValueError:
        return None, "NO_OBS"
    cand = [o for o in obs if o["match_key"] == match_key and o["book"] == book and o["market"] == "U" and _clv.norm_line(o["line"]) == ln
            and o["sel"] in ("under", "over") and o["obs_ts"] <= now and o.get("rec_ts") is not None and o["rec_ts"] <= now]
    if not cand:
        return None, "NO_OBS"
    machine = [o for o in cand if str(o.get("source") or "").startswith("oddspapi") and not str(o.get("source")).startswith(_clv.PROVIDER_HISTORY)]
    if not machine:
        return None, "NOT_MACHINE_SOURCE"
    if len({o["fixture_id"] for o in obs if o["match_key"] == match_key and o.get("fixture_id")}) > 1:
        return None, "AMBIGUOUS_FIXTURE"
    side = {}
    for sel in ("under", "over"):
        xs = [o for o in machine if o["sel"] == sel]
        if not xs:
            return None, "NO_OBS"
        t = max(o["obs_ts"] for o in xs)
        top = [o for o in xs if o["obs_ts"] == t]
        if len({o["odds"] for o in top}) > 1:
            return None, "AMBIGUOUS_ODDS"
        side[sel] = max(top, key=lambda o: o["seq"])
    u, v = side["under"], side["over"]
    if u["obs_ts"] != v["obs_ts"]:
        return None, "PAIR_MISMATCH"
    if now - u["obs_ts"] > max_age_s:
        return None, "STALE"
    if start_ts and u.get("start_ts") and abs(u["start_ts"] - start_ts) > _clv.RESCHEDULE_TOL_S:
        return None, "START_MISMATCH"
    pair = [u["odds"], v["odds"]]
    return {"book": book, "line": ln, "pin_under": u["odds"], "pin_over": v["odds"], "p_under_power": _clv.devig(pair, "power")[0],
            "p_under_prop": _clv.devig(pair, "proportional")[0], "margin": _clv.margin(pair), "obs_ts": u["obs_ts"], "obs_seq": (u["seq"], v["seq"]),
            "push_possible": False}, "OK"
