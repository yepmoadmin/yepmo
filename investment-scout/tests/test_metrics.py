import math

import numpy as np
import pytest

from scout.quant import metrics as m


def test_simple_and_total_return():
    r = m.simple_returns([100, 110, 99])
    assert np.allclose(r, [0.10, -0.10])
    assert m.total_return([100, 110, 99]) == pytest.approx(-0.01)


def test_cagr_hand_computed():
    assert m.cagr(100, 121, 2) == pytest.approx(0.10)
    assert m.cagr(100, 0, 3) == -1.0
    with pytest.raises(ValueError):
        m.cagr(0, 100, 1)


def test_volatility_matches_definition():
    r = np.array([0.01, -0.02, 0.015, 0.0, 0.005])
    assert m.volatility(r) == pytest.approx(np.std(r, ddof=1) * math.sqrt(252))


def test_sharpe_and_sortino():
    r = np.array([0.01, 0.02, -0.01, 0.015, -0.005])
    expected = np.mean(r) / np.std(r, ddof=1) * math.sqrt(252)
    assert m.sharpe_ratio(r) == pytest.approx(expected)
    dd = math.sqrt(np.mean(np.minimum(r, 0) ** 2)) * math.sqrt(252)
    assert m.sortino_ratio(r) == pytest.approx(np.mean(r) * 252 / dd)


def test_max_drawdown():
    d = m.max_drawdown([100, 120, 90, 95, 130, 117])
    assert d.max_drawdown == pytest.approx(90 / 120 - 1)
    assert (d.peak_index, d.trough_index, d.recovery_index) == (1, 2, 4)


def test_beta_alpha_correlation():
    rng = np.random.default_rng(0)
    mkt = rng.normal(0.0005, 0.01, 500)
    asset = 0.0002 + 1.5 * mkt
    assert m.beta(asset, mkt) == pytest.approx(1.5)
    assert m.jensens_alpha(asset, mkt) == pytest.approx(0.0002 * 252)
    assert m.correlation(asset, mkt) == pytest.approx(1.0)


def test_var_and_expected_shortfall():
    r = np.linspace(-0.05, 0.05, 101)  # uniform grid
    var = m.historical_var(r, 0.95)
    es = m.expected_shortfall(r, 0.95)
    assert var == pytest.approx(0.045, abs=1e-9)
    assert es >= var
    assert m.parametric_var(np.random.default_rng(1).normal(0, 0.01, 100000), 0.95) == pytest.approx(0.01645, rel=0.02)


def test_risk_reward():
    assert m.risk_reward(100, 95, 110) == pytest.approx(2.0)
    with pytest.raises(ValueError):
        m.risk_reward(100, 105, 110)


def test_ols_and_trend():
    x = np.arange(10.0)
    res = m.ols(3 + 2 * x, x)
    assert res.slope == pytest.approx(2) and res.intercept == pytest.approx(3) and res.r_squared == pytest.approx(1)
    prices = 100 * (1.001 ** np.arange(300))
    assert m.trend_slope_annualised(prices).slope == pytest.approx(1.001 ** 252 - 1, rel=1e-6)


def test_rejects_nan_and_bad_prices():
    with pytest.raises(ValueError):
        m.volatility([0.01, float("nan"), 0.02])
    with pytest.raises(ValueError):
        m.simple_returns([100, -1])
