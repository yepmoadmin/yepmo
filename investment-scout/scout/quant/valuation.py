"""Valuation maths: DCF, reverse DCF, multiples, dividend sustainability."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import brentq


def dcf_per_share(fcf0: float, growth: float, years: int, terminal_growth: float, discount_rate: float,
                  net_debt: float, shares: float, fade: bool = True) -> float:
    """Two-stage DCF on free cash flow to the firm.
    Stage 1: `years` of growth (linearly fading to terminal growth if fade=True).
    Stage 2: Gordon growth terminal value.
    Returns equity value per share."""
    if discount_rate <= terminal_growth:
        raise ValueError("discount rate must exceed terminal growth")
    if shares <= 0:
        raise ValueError("shares must be positive")
    if fcf0 <= 0:
        raise ValueError("DCF is not meaningful with non-positive free cash flow")
    pv, fcf = 0.0, fcf0
    for t in range(1, years + 1):
        g = growth + (terminal_growth - growth) * (t - 1) / max(years - 1, 1) if fade else growth
        fcf *= 1 + g
        pv += fcf / (1 + discount_rate) ** t
    tv = fcf * (1 + terminal_growth) / (discount_rate - terminal_growth)
    pv += tv / (1 + discount_rate) ** years
    return (pv - net_debt) / shares


def implied_growth(price: float, fcf0: float, years: int, terminal_growth: float, discount_rate: float,
                   net_debt: float, shares: float) -> float:
    """Reverse DCF: the stage-1 growth rate the current price implies."""
    f = lambda g: dcf_per_share(fcf0, g, years, terminal_growth, discount_rate, net_debt, shares) - price
    lo, hi = -0.5, 1.5
    if f(lo) > 0:
        return lo
    if f(hi) < 0:
        return hi
    return float(brentq(f, lo, hi))


@dataclass
class FairValue:
    low: float
    mid: float
    high: float
    margin_of_safety_pct: float   # (mid - price) / mid * 100
    implied_growth: float | None
    grid: np.ndarray
    discount_rates: list[float]
    growth_rates: list[float]


def fair_value_range(price: float, fcf0: float, growth: float, years: int, terminal_growth: float,
                     discount_rate: float, net_debt: float, shares: float,
                     dr_spread: float = 0.01, g_spread: float = 0.03) -> FairValue:
    drs = [discount_rate - dr_spread, discount_rate, discount_rate + dr_spread]
    gs = [growth - g_spread, growth, growth + g_spread]
    grid = np.array([[dcf_per_share(fcf0, g, years, terminal_growth, d, net_debt, shares) for g in gs] for d in drs])
    mid = float(grid[1, 1])
    # Low = pessimistic corner region (higher discount, lower growth); high = optimistic.
    low, high = float(np.percentile(grid, 15)), float(np.percentile(grid, 85))
    try:
        ig = implied_growth(price, fcf0, years, terminal_growth, discount_rate, net_debt, shares)
    except ValueError:
        ig = None
    return FairValue(low, mid, high, (mid - price) / mid * 100 if mid > 0 else float("-inf"), ig, grid, drs, gs)


def pe_ratio(price: float, eps: float) -> float | None:
    return price / eps if eps > 0 else None


def ev_to_ebitda(market_cap: float, net_debt: float, ebitda: float) -> float | None:
    return (market_cap + net_debt) / ebitda if ebitda > 0 else None


def fcf_yield(fcf: float, market_cap: float) -> float:
    return fcf / market_cap


def dividend_cover(eps: float, dps: float) -> float | None:
    return eps / dps if dps > 0 else None


def growth_rates(values: list[float]) -> list[float]:
    return [b / a - 1 for a, b in zip(values, values[1:]) if a > 0]


def is_accelerating(values: list[float]) -> bool:
    """Growth faster in the latest period than the one before (acceleration, not size)."""
    g = growth_rates(values)
    return len(g) >= 2 and g[-1] > g[-2]
