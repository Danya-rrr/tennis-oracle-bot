"""Податок, ефективний кеф і де-віг ринку."""
import math

from .config import WIN_TAX, WIN_TAX_FROM


# ---------- податок ----------
def eff_odds(odds: float, tax: float, stake: float | None = None) -> float:
    """Кеф після податку: 12% зі ставки (виплата = ставка × 0.88 × кеф) і ще 10%, якщо виплата з купона понад 2 280 zł."""
    implied(odds)
    if not math.isfinite(tax) or not 0 <= tax < 1:
        raise ValueError("податок має бути від 0 до 1 (не включно)")
    if stake is not None and (not math.isfinite(stake) or stake <= 0):
        raise ValueError("сума ставки має бути додатним числом")
    e = odds * (1.0 - tax)
    if stake and not math.isfinite(stake * e):
        raise ValueError("завелика виплата")
    if stake and stake * e > WIN_TAX_FROM:
        e *= 1.0 - WIN_TAX
    return e


# ---------- де-віг ----------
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
