"""CLV з де-вігом і діагностикою закриття. Чисті функції без мережі; нічого з production-логіки не змінює (oddsbook.clv_pairs лишається як є).

oddsbook.clv_pairs дає сирий CLV = кеф_прогнозу / кеф_закриття − 1 лише для «менше» і БЕЗ де-віга; вибір закриття спільний (closing_detail).
Тут: де-віг, чесний CLV і правила вибору закриття (docs/ODDS_INFRASTRUCTURE_FIX_REPORT.md).

Означення (сторона i ринку з двома виходами; o — десяткові кефи):
  сирий CLV      = o_взятий / o_закриття_i − 1                    (змінюється, коли контора змінила маржу, навіть без руху «справжньої» ціни)
  CLV за чесною  = o_взятий · p_чесна_закриття_i − 1              (очікуваний результат взятого кефа за ймовірностями закриття без маржі)
  p_чесна = де-віг(1/o_закриття_1, 1/o_закриття_2): пропорційний або степеневий (Σ p_i^k = 1).
Обидва CLV рахуються лише коли відомі кефи ОБОХ сторін на момент закриття; для однієї сторони лишається тільки сирий.
"""
import math

from .config import DECISION_BOOK, DECISION_EXCLUDED_BOOKS, FAIR_PRICE_BOOK


def implied(odds):
    if not isinstance(odds, (int, float)) or not math.isfinite(odds) or odds <= 1.0:
        raise ValueError(f"кеф має бути > 1: {odds!r}")
    return 1.0 / odds


def margin(odds_list):
    """Маржа ринку = Σ 1/o − 1."""
    return sum(implied(o) for o in odds_list) - 1.0


def devig(odds_list, method="proportional"):
    """Чесні ймовірності з кефів усіх виходів ринку. 'proportional': p_i = q_i / Σq. 'power': p_i = q_i^k, k ≥ 1 таке, що Σp_i = 1."""
    q = [implied(o) for o in odds_list]
    s = sum(q)
    if len(q) < 2:
        raise ValueError("для де-віга потрібні кефи всіх виходів (щонайменше двох)")
    if method == "proportional":
        return [x / s for x in q]
    if method == "power":
        if s <= 1.0 + 1e-12:                      # маржі немає або вона від'ємна: нічого прибирати
            return [x / s for x in q]
        lo, hi = 1.0, 1.0
        while sum(x ** hi for x in q) > 1.0:
            hi *= 2.0
            if hi > 1e3:
                raise ValueError("степеневий де-віг не збігається")
        for _ in range(200):
            mid = (lo + hi) / 2
            if sum(x ** mid for x in q) > 1.0:
                lo = mid
            else:
                hi = mid
        k = (lo + hi) / 2
        return [x ** k for x in q]
    raise ValueError("method: proportional | power")


def clv(taken_odds, close_odds_pair, side, method="proportional"):
    """taken_odds — кеф, узятий на сторону `side` (0 або 1) ринку; close_odds_pair — (кеф_0, кеф_1) закриття, обидва потрібні.
    -> {"raw", "fair", "p_close_fair", "margin_close"}: сирий CLV і CLV за чесною ймовірністю закриття."""
    if side not in (0, 1) or len(close_odds_pair) != 2:
        raise ValueError("side = 0|1, кефи закриття — пара")
    implied(taken_odds)
    p = devig(list(close_odds_pair), method)[side]
    return {"raw": taken_odds / close_odds_pair[side] - 1.0, "fair": taken_odds * p - 1.0, "p_close_fair": p, "margin_close": margin(close_odds_pair)}


def clv_both_sides(odds_taken_pair, close_odds_pair, method="proportional"):
    """CLV для кожної зі сторін, якби кеф узято на неї. Сума «чесних» CLV двох сторін за ваг p_чесна дорівнює Σp·o − 1 і не обов'язково 0."""
    return [clv(odds_taken_pair[i], close_odds_pair, i, method) for i in (0, 1)]


# ---------- вибір закриття та діагностика ----------
import os

# Книги (рішення власника, 14.11.2026): основна для Paper Trading, виключені з CLV, референсні (окремо від польського ринку).
MAIN_BOOK = DECISION_BOOK                          # книга рішення (config.DECISION_BOOK)
EXCLUDED_BOOKS = frozenset(DECISION_EXCLUDED_BOOKS)  # eFortuna: мало знімків до старту, закриття недостовірне, у рішеннях не бере участі
REFERENCE_BOOKS = frozenset({FAIR_PRICE_BOOK})     # справедлива ціна й закриття для CLV за Pinnacle; з польськими не змішується

# Поріг «підтвердженого закриття»: ПРОВІЗОРНИЙ, не доведений стандарт. Змінюється змінною ITF_CLOSE_GAP_S (секунди) або аргументом;
# його слід переглянути за розподілом відстаней до старту, що друкує звіт кефів, коли накопичаться дані.
CLOSE_MAX_GAP_S_DEFAULT = 30 * 60

CONFIRMED = "CONFIRMED"                            # останнє передматчеве спостереження достатньо близько до планового старту
UNCONFIRMED = "LAST_PREMATCH_UNCONFIRMED"          # останнє передматчеве є, але далі за порогом: це не доведене закриття
NO_OBS = "NO_OBS"
LATE_RECORDED = "LATE_RECORDED"                    # передматчевих за часом спостережень є, але їх записано в журнал після старту
NO_START = "NO_START"
NO_BOOK = "NO_BOOK"
BOOK_EXCLUDED = "BOOK_EXCLUDED"
VOID = "VOID"                                      # матч скасовано (результат void): з CLV виключено, в аудиті лишається
RESCHEDULED = "RESCHEDULED"                        # плановий старт джерела суттєво змістився відносно прогнозу: закриття відносно нового старту не порівнянне
RESCHEDULE_TOL_S = 3600                            # зсув старту до години вважається уточненням розкладу (береться раніший старт), більший = перенесення
PROVIDER_HISTORY = "oddspapi_hist"                 # префікс source: спостереження з історії провайдера, час createdAt задає провайдер


def close_max_gap_s():
    try:
        v = float(os.environ.get("ITF_CLOSE_GAP_S", ""))
        return v if v > 0 else CLOSE_MAX_GAP_S_DEFAULT
    except ValueError:
        return CLOSE_MAX_GAP_S_DEFAULT


def norm_line(x):
    """Канонічний рядок лінії: '17', 17, '17.0' -> '17.0'; '16.5' -> '16.5'; не число ('6-0', '') лишається як є."""
    if x is None:
        return ""
    t = str(x).strip().replace(",", ".")
    try:
        f = float(t)
    except ValueError:
        return t
    return repr(f) if f == f and abs(f) != float("inf") else t


def book_role(slug):
    s = str(slug or "").lower()
    return "excluded" if s in EXCLUDED_BOOKS else "reference" if s in REFERENCE_BOOKS else "main" if s == MAIN_BOOK else "other"


def closing_detail(series, start_ts, taken_ts, max_gap_s=None):
    """series: спостереження ОДНОГО ряду (одна контора, матч, ринок, лінія, сторона), відсортовані за obs_ts: [{'obs_ts','odds','rec_ts','start_ts'?,'source'?}].
    Правила (нічого з майбутнього):
      1. передматчеве = obs_ts у (taken_ts, cutoff], де cutoff = мінімум із планового старту прогнозу та планових стартів, відомих зі спостережень
         (перенесення на раніше не робить in-play передматчевим). Усе після cutoff виключається;
      2. спостереження має бути записане в журнал не пізніше cutoff (rec_ts ≤ cutoff): запис після матчу не стає передматчевим заднім числом.
         Виняток: source з префіксом 'oddspapi_hist': час задає історія провайдера (createdAt), а не наш годинник;
      3. останнє таке спостереження = «остання передматчева». CONFIRMED лише якщо воно не далі за max_gap_s від cutoff, інакше UNCONFIRMED.
    -> {status, obs, last_prematch_ts, gap_s (cutoff − last_prematch_ts), cutoff, n_after_start, n_late}."""
    thr = close_max_gap_s() if max_gap_s is None else max_gap_s
    out = {"status": NO_START, "obs": None, "last_prematch_ts": None, "gap_s": None, "cutoff": None, "n_after_start": 0, "n_late": 0, "max_gap_s": thr}
    if not start_ts:
        return out
    cutoff = min([start_ts] + [o["start_ts"] for o in series if o.get("start_ts")])
    out["cutoff"] = cutoff
    out["n_after_start"] = sum(1 for o in series if o["obs_ts"] > cutoff)
    # Спостереження з історії провайдера фіксують момент ЗМІНИ ціни; valid_until = момент наступного запису (ціна діяла до нього). Без нього
    # (спостереження нашого опитування) ціна відома лише на obs_ts. Давність закриття рахується від останнього моменту, коли ціна ТОЧНО діяла.
    end = lambda o: min(o["valid_until"], cutoff) if o.get("valid_until") else o["obs_ts"]
    pre = [o for o in series if o["obs_ts"] <= cutoff and end(o) > taken_ts]
    if not pre:
        out["status"] = NO_OBS
        return out
    ok = [o for o in pre if str(o.get("source") or "").startswith(PROVIDER_HISTORY) or (o.get("rec_ts") is not None and o["rec_ts"] <= cutoff)]
    out["n_late"] = len(pre) - len(ok)
    if not ok:
        out["status"] = LATE_RECORDED
        return out
    last = ok[-1]
    out.update(obs=last, last_prematch_ts=last["obs_ts"], gap_s=cutoff - end(last), valid_until=last.get("valid_until"))
    out["status"] = CONFIRMED if out["gap_s"] <= thr else UNCONFIRMED
    return out


def closing_quote(series, start_ts, taken_ts, max_gap_s=None):
    """Коротка форма closing_detail: (спостереження | None, статус). Для UNCONFIRMED спостереження повертається (це остання передматчева), але закриттям не є."""
    d = closing_detail(series, start_ts, taken_ts, max_gap_s)
    return d["obs"], d["status"]


def read_obs_with_rec_ts(path):
    """Як oddsbook.read_obs (тепер теж несе rec_ts); лишено для сумісності."""
    from .ledger import read_ledger
    return [dict(r["data"], seq=r["seq"], rec_ts=r["ts"]) for r in read_ledger(path) if r["type"] == "odds"]
