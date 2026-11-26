"""Контроль ризику для рішень про ставку. Чиста функція без файлів і мережі: усе, що потрібно, приходить аргументами.

Правила (кожне повертає причину, а не мовчки зменшує ставку):
  1. кеф свіжий (≤ MAX_ODDS_AGE_S) і відомо, коли його отримано;
  2. до старту не менше MIN_LEAD_S;
  3. ставка ≤ MAX_STAKE_PCT від бази розміру; на матч (усі ринки разом) ≤ MAX_MATCH_PCT; на день ≤ DAY_CAP_PCT;
  4. стоп за денною просадкою: якщо розрахований результат дня ≤ −DAILY_STOP_PCT стартового банку, нових ставок цього дня немає;
  5. стоп за загальною просадкою від піка (MAX_DD_STOP_PCT): нових ставок немає до ручного перегляду;
  6. після програшу ставка не більша за попередню (заборона мартингейлу й «відіграшу»);
  7. база розміру = min(стартовий банк, поточний): виграні гроші не збільшують ставку (3 дні — не час для компаундингу).
"""
import math

MAX_ODDS_AGE_S = 15 * 60
MIN_LEAD_S = 10 * 60
MAX_STAKE_PCT = 0.02
MAX_MATCH_PCT = 0.02
DAY_CAP_PCT = 0.06
DAILY_STOP_PCT = 0.05
MAX_DD_STOP_PCT = 0.20
MIN_STAKE = 2.0                      # менше за це ставка не має сенсу (і зазвичай нижче мінімуму контори)


def equity_stats(initial, settled):
    """settled: [{'ts': сортувальний ключ, 'profit': float}] -> (поточний банк, пік, макс. просадка від піка в zł)."""
    eq = peak = initial
    dd = 0.0
    for r in sorted(settled, key=lambda r: r["ts"]):
        eq += r["profit"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return eq, peak, dd


def check_bet(requested, odds_age_s, start_ts, now, initial_bankroll, bets, match_key, day):
    """requested — бажана ставка (zł). bets — усі попередні ставки змагання: {'stake','match_key','day','ts','profit'|None}.
    -> (дозволена ставка zł, [причини зменшення/відмови]). 0 = ставки немає."""
    why = []
    if odds_age_s is None:
        return 0.0, ["невідомо, коли отримано кеф"]
    if odds_age_s > MAX_ODDS_AGE_S:
        return 0.0, [f"кеф застарів: {odds_age_s / 60:.0f} хв (ліміт {MAX_ODDS_AGE_S / 60:.0f})"]
    if start_ts is None:
        return 0.0, ["невідомо час старту матчу"]
    if start_ts - now < MIN_LEAD_S:
        return 0.0, ["до старту менше " + f"{MIN_LEAD_S / 60:.0f} хв або матч уже стартував"]
    settled = [b for b in bets if b.get("profit") is not None]
    eq, peak, dd = equity_stats(initial_bankroll, settled)
    if peak - eq >= MAX_DD_STOP_PCT * initial_bankroll:
        return 0.0, [f"стоп за просадкою: від піка {peak:.0f} банк впав до {eq:.0f} (≥{MAX_DD_STOP_PCT:.0%} стартового); потрібен ручний перегляд"]
    day_pl = sum(b["profit"] for b in settled if b["day"] == day)
    if day_pl <= -DAILY_STOP_PCT * initial_bankroll:
        return 0.0, [f"денний стоп: результат дня {day_pl:+.0f} zł ≤ −{DAILY_STOP_PCT:.0%} стартового банку"]
    base = min(initial_bankroll, eq)
    stake = requested
    caps = [(MAX_STAKE_PCT * base, f"ліміт на ставку {MAX_STAKE_PCT:.0%} від {base:.0f}")]
    used_m = sum(b["stake"] for b in bets if b["match_key"] == match_key and b.get("outcome") != "V")
    caps.append((MAX_MATCH_PCT * base - used_m, f"ліміт на матч {MAX_MATCH_PCT:.0%} (уже {used_m:.0f} zł)"))
    used_d = sum(b["stake"] for b in bets if b["day"] == day and b.get("outcome") != "V")
    caps.append((DAY_CAP_PCT * base - used_d, f"ліміт на день {DAY_CAP_PCT:.0%} (уже {used_d:.0f} zł)"))
    ordered = sorted(settled, key=lambda r: r["ts"])
    if ordered and ordered[-1]["profit"] < 0:
        caps.append((ordered[-1]["stake"], f"після програшу ставка не більша за попередню ({ordered[-1]['stake']:.0f} zł)"))
    for cap, txt in caps:
        if stake > cap:
            stake = max(cap, 0.0)
            why.append(txt)
    stake = math.floor(stake)
    if stake < MIN_STAKE:
        return 0.0, why + [f"ставка після лімітів {stake:.0f} zł менша за мінімум {MIN_STAKE:.0f} zł"]
    return float(stake), why
