import numpy as np
import pytest

from scout.quant import valuation as v
from scout.quant.simulation import (annualise_pct, build_scenarios, monte_carlo, optimise_portfolio,
                                    sensitivity_grid)


def test_dcf_hand_computed_no_fade():
    # 2 years at 10% growth, terminal 2%, discount 10%
    fcf1, fcf2 = 110.0, 121.0
    tv = fcf2 * 1.02 / (0.10 - 0.02)
    ev = fcf1 / 1.1 + fcf2 / 1.1 ** 2 + tv / 1.1 ** 2
    got = v.dcf_per_share(100, 0.10, 2, 0.02, 0.10, net_debt=50, shares=10, fade=False)
    assert got == pytest.approx((ev - 50) / 10)


def test_dcf_guards():
    with pytest.raises(ValueError):
        v.dcf_per_share(100, 0.1, 5, 0.05, 0.04, 0, 1)
    with pytest.raises(ValueError):
        v.dcf_per_share(-1, 0.1, 5, 0.02, 0.08, 0, 1)


def test_reverse_dcf_round_trip():
    price = v.dcf_per_share(100, 0.08, 10, 0.02, 0.09, 200, 50)
    assert v.implied_growth(price, 100, 10, 0.02, 0.09, 200, 50) == pytest.approx(0.08, abs=1e-6)


def test_fair_value_range_ordering():
    fv = v.fair_value_range(20, 100, 0.06, 10, 0.02, 0.09, 200, 50)
    assert fv.low < fv.mid < fv.high
    assert fv.grid.shape == (3, 3)
    assert fv.grid[0, 2] > fv.grid[2, 0]  # lower discount & higher growth -> higher value


def test_multiples_and_acceleration():
    assert v.pe_ratio(20, 2) == 10 and v.pe_ratio(20, -1) is None
    assert v.ev_to_ebitda(900, 100, 100) == 10
    assert v.dividend_cover(2, 1) == 2
    assert v.is_accelerating([100, 105, 115]) and not v.is_accelerating([100, 120, 130])


def test_scenarios_must_sum_to_100():
    s = build_scenarios((0.25, 30), (0.5, 8), (0.25, -20), 12, {})
    assert s.expected_return_pct == pytest.approx(0.25 * 30 + 0.5 * 8 - 0.25 * 20)
    with pytest.raises(ValueError):
        build_scenarios((0.3, 30), (0.5, 8), (0.3, -20), 12, {})


def test_annualise():
    assert annualise_pct(21, 24) == pytest.approx(10.0)


def test_monte_carlo_reproducible_and_sane():
    r = np.random.default_rng(2).normal(0.0004, 0.01, 500)
    a = monte_carlo(r, 63, 2000, "bootstrap", seed=1)
    b = monte_carlo(r, 63, 2000, "bootstrap", seed=1)
    assert a.mean_return == b.mean_return
    assert a.p05 < a.median_return < a.p95
    assert 0 <= a.prob_loss <= 1 and a.expected_max_drawdown <= 0
    g = monte_carlo(r, 63, 2000, "gbm")
    assert g.p05 < g.p95


def test_min_variance_two_assets_analytic():
    s1, s2, rho = 0.2, 0.1, 0.0
    cov = np.array([[s1 ** 2, rho * s1 * s2], [rho * s1 * s2, s2 ** 2]])
    res = optimise_portfolio([0.08, 0.04], cov, "min_variance")
    w1 = s2 ** 2 / (s1 ** 2 + s2 ** 2)
    assert res.weights[0] == pytest.approx(w1, abs=1e-4)
    assert res.weights.sum() == pytest.approx(1)


def test_max_sharpe_respects_caps():
    cov = np.diag([0.04, 0.02, 0.01])
    res = optimise_portfolio([0.10, 0.06, 0.03], cov, "max_sharpe", rf=0.01, max_weight=0.5)
    assert (res.weights <= 0.5 + 1e-6).all() and res.weights.sum() == pytest.approx(1)


def test_sensitivity_grid():
    g = sensitivity_grid(lambda a, b: a * b, {}, "a", [1, 2], "b", [3, 4])
    assert g.tolist() == [[3, 4], [6, 8]]
