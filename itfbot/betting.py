"""Податок, ефективний кеф і розмір ставки (Келлі)."""
from .config import MAX_KELLY_FRACTION, MAX_STAKE_PCT, WIN_TAX, WIN_TAX_FROM


def kelly_stake(p, odds, bankroll, tax):
    eff = odds * (1 - tax)           # ефективний кеф після податку
    b = eff - 1.0
    f = (p * b - (1 - p)) / b if b > 0 else 0.0
    f = min(max(0.0, f) * MAX_KELLY_FRACTION, MAX_STAKE_PCT)
    return f, f * bankroll


# ---------- оцінка одного матчу ----------
def eff_odds(odds, tax, stake=None):
    """Кеф після податку: 12% зі ставки (виплата = ставка × 0.88 × кеф) і ще 10%, якщо виплата з купона понад 2 280 zł."""
    e = odds * (1.0 - tax)
    if stake and stake * e > WIN_TAX_FROM:
        e *= 1.0 - WIN_TAX
    return e
