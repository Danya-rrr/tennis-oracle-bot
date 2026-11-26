"""Захист від витоку майбутньої інформації: що можна використати для рішення, ухваленого в момент decision_ts.

Правило: спостереження допустиме для рішення лише якщо
  1) воно не позначене post_hoc і не з джерела, що за природою постфактум (POST_HOC_SOURCES);
  2) час, коли МИ його отримали (rec_ts, час запису в журнал), не пізніший за decision_ts.
Час події (старт матчу, обсервація джерела) для цього не годиться: він не показує, коли ми дізнались.
Нижній шар: нічого не імпортує. У виробничий потік не підключено.
"""

POST_HOC_SOURCES = frozenset(("oddspapi_hist",))
REASON_OK, REASON_POST_HOC, REASON_NO_TS, REASON_FUTURE = "OK", "POST_HOC", "NO_REC_TS", "RECEIVED_AFTER_DECISION"


def usable_for_decision(rec_ts, decision_ts, post_hoc=False, source=None):
    """-> (bool, код причини)."""
    if post_hoc or source in POST_HOC_SOURCES:
        return False, REASON_POST_HOC
    if rec_ts is None or decision_ts is None:
        return False, REASON_NO_TS
    if rec_ts > decision_ts:
        return False, REASON_FUTURE
    return True, REASON_OK


def filter_asof(items, decision_ts, ts_key="rec_ts", flag_key="post_hoc", source_key="source"):
    """-> (прийняті, відхилені: {код: кількість})."""
    keep, rej = [], {}
    for x in items:
        ok, why = usable_for_decision(x.get(ts_key), decision_ts, bool(x.get(flag_key)), x.get(source_key))
        if ok:
            keep.append(x)
        else:
            rej[why] = rej.get(why, 0) + 1
    return keep, rej
