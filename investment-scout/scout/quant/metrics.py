"""Deterministic financial metrics. Pure functions over numpy arrays, each
covered by unit tests against hand-computed values.

Conventions:
- `prices` are positive levels ordered oldest -> newest.
- `returns` are simple periodic returns (e.g. daily), as fractions.
- `periods_per_year` defaults to 252 trading days.
- Risk-free rates are annual fractions and converted to per-period internally.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import stats

TRADING_DAYS = 252


def _arr(x) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    if a.ndim != 1:
        raise ValueError("expected a 1-D series")
    if np.isnan(a).any():
        raise ValueError("series contains NaN; clean data before computing metrics")
    return a


def simple_returns(prices) -> np.ndarray:
    p = _arr(prices)
    if len(p) < 2:
        raise ValueError("need at least two prices")
    if (p <= 0).any():
        raise ValueError("prices must be positive")
    return p[1:] / p[:-1] - 1.0


def log_returns(prices) -> np.ndarray:
    return np.log1p(simple_returns(prices))


def total_return(prices) -> float:
    p = _arr(prices)
    return p[-1] / p[0] - 1.0


def cagr(start_value: float, end_value: float, years: float) -> float:
    if start_value <= 0 or years <= 0:
        raise ValueError("start value and years must be positive")
    if end_value <= 0:
        return -1.0
    return (end_value / start_value) ** (1.0 / years) - 1.0


def annualised_return(returns, periods_per_year: int = TRADING_DAYS) -> float:
    r = _arr(returns)
    growth = np.prod(1.0 + r)
    if growth <= 0:
        return -1.0
    return growth ** (periods_per_year / len(r)) - 1.0


def volatility(returns, periods_per_year: int = TRADING_DAYS) -> float:
    r = _arr(returns)
    if len(r) < 2:
        raise ValueError("need at least two returns")
    return float(np.std(r, ddof=1) * math.sqrt(periods_per_year))


def downside_deviation(returns, mar_annual: float = 0.0, periods_per_year: int = TRADING_DAYS) -> float:
    r = _arr(returns)
    mar = mar_annual / periods_per_year
    downside = np.minimum(r - mar, 0.0)
    return float(math.sqrt(np.mean(downside ** 2)) * math.sqrt(periods_per_year))


def sharpe_ratio(returns, rf_annual: float = 0.0, periods_per_year: int = TRADING_DAYS) -> float:
    r = _arr(returns)
    excess = r - rf_annual / periods_per_year
    sd = np.std(excess, ddof=1)
    if sd == 0:
        return float("nan")
    return float(np.mean(excess) / sd * math.sqrt(periods_per_year))


def sortino_ratio(returns, rf_annual: float = 0.0, periods_per_year: int = TRADING_DAYS) -> float:
    r = _arr(returns)
    dd = downside_deviation(r, rf_annual, periods_per_year)
    if dd == 0:
        return float("inf") if np.mean(r) > rf_annual / periods_per_year else float("nan")
    excess_annual = (np.mean(r) - rf_annual / periods_per_year) * periods_per_year
    return float(excess_annual / dd)


@dataclass
class Drawdown:
    max_drawdown: float      # negative fraction, e.g. -0.35
    peak_index: int
    trough_index: int
    recovery_index: int | None


def max_drawdown(prices) -> Drawdown:
    p = _arr(prices)
    running_max = np.maximum.accumulate(p)
    dd = p / running_max - 1.0
    trough = int(np.argmin(dd))
    peak = int(np.argmax(p[: trough + 1])) if trough > 0 else 0
    recovery = None
    if trough < len(p) - 1:
        after = np.where(p[trough:] >= p[peak])[0]
        if len(after):
            recovery = int(trough + after[0])
    return Drawdown(float(dd[trough]), peak, trough, recovery)


def beta(asset_returns, market_returns) -> float:
    a, m = _arr(asset_returns), _arr(market_returns)
    if len(a) != len(m):
        raise ValueError("series must be aligned")
    var = np.var(m, ddof=1)
    if var == 0:
        raise ValueError("market variance is zero")
    return float(np.cov(a, m, ddof=1)[0, 1] / var)


def jensens_alpha(asset_returns, market_returns, rf_annual: float = 0.0, periods_per_year: int = TRADING_DAYS) -> float:
    """Annualised CAPM alpha."""
    a, m = _arr(asset_returns), _arr(market_returns)
    rf = rf_annual / periods_per_year
    b = beta(a, m)
    alpha_period = np.mean(a - rf) - b * np.mean(m - rf)
    return float(alpha_period * periods_per_year)


def correlation(x, y) -> float:
    a, b = _arr(x), _arr(y)
    if len(a) != len(b):
        raise ValueError("series must be aligned")
    return float(np.corrcoef(a, b)[0, 1])


def correlation_matrix(returns_2d: np.ndarray) -> np.ndarray:
    """Rows = time, columns = assets."""
    return np.corrcoef(np.asarray(returns_2d, dtype=float), rowvar=False)


def historical_var(returns, confidence: float = 0.95) -> float:
    """Loss threshold (positive fraction) not exceeded with `confidence`."""
    r = _arr(returns)
    return float(-np.quantile(r, 1 - confidence, method="lower"))


def parametric_var(returns, confidence: float = 0.95) -> float:
    r = _arr(returns)
    mu, sd = np.mean(r), np.std(r, ddof=1)
    return float(-(mu + stats.norm.ppf(1 - confidence) * sd))


def expected_shortfall(returns, confidence: float = 0.95) -> float:
    """Average loss in the worst (1-confidence) tail (positive fraction)."""
    r = _arr(returns)
    cutoff = np.quantile(r, 1 - confidence, method="lower")
    tail = r[r <= cutoff]
    return float(-np.mean(tail))


def risk_reward(entry: float, stop: float, target: float) -> float:
    """Reward-to-risk for a long position."""
    if not stop < entry < target:
        raise ValueError("long setup requires stop < entry < target")
    return (target - entry) / (entry - stop)


@dataclass
class OLSResult:
    intercept: float
    slope: float
    r_squared: float
    slope_t: float
    slope_p: float
    n: int


def ols(y, x) -> OLSResult:
    """Simple linear regression y = a + b x with t-stat and p-value on b."""
    yy, xx = _arr(y), _arr(x)
    if len(yy) != len(xx) or len(yy) < 3:
        raise ValueError("need >=3 aligned observations")
    res = stats.linregress(xx, yy)
    t = res.slope / res.stderr if res.stderr > 0 else float("inf")
    return OLSResult(float(res.intercept), float(res.slope), float(res.rvalue ** 2), float(t), float(res.pvalue), len(yy))


def trend_slope_annualised(prices, periods_per_year: int = TRADING_DAYS) -> OLSResult:
    """Regression of log price on time; slope converted to an annual growth rate."""
    p = _arr(prices)
    res = ols(np.log(p), np.arange(len(p), dtype=float))
    res.slope = math.exp(res.slope * periods_per_year) - 1.0
    return res
