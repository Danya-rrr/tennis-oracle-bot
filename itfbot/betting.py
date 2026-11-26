"""Податок, ефективний кеф і розмір ставки (Келлі)."""
from .config import MAX_KELLY_FRACTION, MAX_STAKE_PCT, WIN_TAX, WIN_TAX_FROM


def kelly_stake(p, odds, bankroll, tax):
    eff = odds * (1 - tax)           # ефективний кеф після податку
    b = eff - 1.0
    f = (p * b - (1 - p)) / b if b > 0 else 0.0
    f = min(max(0.0, f) * MAX_KELLY_FRACTION, MAX_STAKE_PCT)
    return f, f * bankroll


def _report_side(label, prob, odds, bankroll, tax):
    if not odds:
        return
    eff = odds * (1 - tax)
    edge = prob * eff - 1.0
    be = 1.0 / eff
    tag = "VALUE?" if edge > 0.05 else ("межа" if edge > 0 else "немає value")
    line = f"  {label}: кеф {odds} (після податку {eff:.2f}, беззбитковість {be:.1%}) -> очік. ROI {edge:+.1%} [{tag}]"
    if bankroll and edge > 0:
        f, stake = kelly_stake(prob, odds, bankroll, tax)
        line += f" | ставка {stake:.0f} zł ({f:.2%} банку)"
    print(line)


# ---------- оцінка одного матчу ----------
def eff_odds(odds, tax, stake=None):
    """Кеф після податку: 12% зі ставки (виплата = ставка × 0.88 × кеф) і ще 10%, якщо виплата з купона понад 2 280 zł."""
    e = odds * (1.0 - tax)
    if stake and stake * e > WIN_TAX_FROM:
        e *= 1.0 - WIN_TAX
    return e
