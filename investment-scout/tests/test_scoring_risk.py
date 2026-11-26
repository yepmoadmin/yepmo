from datetime import timedelta

import pytest

from conftest import NOW
from scout.models import Asset, AssetClass, Classification, Horizon
from scout.portfolio import Transaction, TxType
from scout.risk.engine import CandidateRisk, assess, position_size, realised_slippage_loss, stress_test
from scout.scoring import LONG_TERM_WEIGHTS, SHORT_TERM_WEIGHTS, FactorInput, classify, score


def full(v):
    return {k: FactorInput(v, "x") for k in SHORT_TERM_WEIGHTS}


def test_initial_weights():
    assert SHORT_TERM_WEIGHTS == {"momentum": .2, "catalyst": .2, "risk_reward": .2, "liquidity": .15,
                                  "technical_setup": .15, "market_conditions": .1}
    assert sum(LONG_TERM_WEIGHTS.values()) == pytest.approx(1)
    assert LONG_TERM_WEIGHTS["fundamentals"] == .25 and LONG_TERM_WEIGHTS["management"] == .05


def test_thresholds():
    assert classify(85) == Classification.PRIORITY and classify(84.9) == Classification.STRONG
    assert classify(75) == Classification.STRONG and classify(65) == Classification.WATCHLIST
    assert classify(64.9) == Classification.REJECT


def test_full_score_and_explanations():
    r = score(Horizon.SHORT, full(90), 0.9)
    assert r.final_score == pytest.approx(90) and r.classification == Classification.PRIORITY
    assert len(r.factors) == 6 and all(f.explanation for f in r.factors)
    assert "NOT a probability" in r.note and r.model_version and r.weights_version


def test_missing_data_penalised_not_guessed():
    inp = full(90)
    inp["catalyst"] = FactorInput(None, "none")
    r = score(Horizon.SHORT, inp, 0.9)
    assert r.final_score == pytest.approx(90 * 0.8 - 0.2 * 20)
    assert r.missing_data_penalty == pytest.approx(4)


def test_missing_critical_factor_rejects():
    inp = full(95)
    inp["risk_reward"] = FactorInput(None, "no plan")
    assert score(Horizon.SHORT, inp, 0.9).classification == Classification.REJECT


def test_evidence_quality_never_raises_and_low_rejects():
    hi = score(Horizon.SHORT, full(80), 1.0).final_score
    mid = score(Horizon.SHORT, full(80), 0.75).final_score
    low = score(Horizon.SHORT, full(95), 0.3)
    assert hi == mid == pytest.approx(80)
    assert low.final_score < 95 and low.classification == Classification.REJECT


def test_high_score_cannot_override_risk():
    r = score(Horizon.SHORT, full(99), 1.0, ["risk engine rejection"])
    assert r.classification == Classification.REJECT


def _val(portfolio):
    return portfolio.value({})


def _cand(asset, **kw):
    d = dict(asset=asset, entry_price=100.0, stop_price=95.0, annual_volatility=0.2, avg_daily_value=5e7,
             spread_pct=0.1, correlations={})
    d.update(kw)
    return CandidateRisk(**d)


def test_position_size_risk_budget(policy, portfolio, asset):
    # 100k portfolio, 1% risk = 1000; risk/unit = 5 * 1.5 gap = 7.5 -> 133.33 units = 13,333 value
    # but max position 5% = 5,000 binds.
    ps = position_size(_cand(asset), _val(portfolio), policy)
    assert ps.binding_constraint == "max_position_pct" and ps.value == pytest.approx(5000, abs=1)
    wide = position_size(_cand(asset, stop_price=70.0), _val(portfolio), policy)
    assert wide.binding_constraint == "risk_budget"
    assert wide.stressed_loss == pytest.approx(1000, abs=1)   # gap-adjusted loss equals the budget
    assert wide.planned_loss < wide.stressed_loss


def test_speculative_cap_and_volatility_scaling(policy, portfolio):
    crypto = Asset(symbol="BTC", name="Bitcoin", asset_class=AssetClass.CRYPTO, exchange="X", currency="GBP")
    ps = position_size(_cand(crypto, stop_price=50.0, annual_volatility=0.5), _val(portfolio), policy)
    assert ps.pct_of_portfolio <= 2.0 + 1e-6


def test_liquidity_and_volatility_rejections(policy, portfolio, asset):
    assert not assess(_cand(asset, avg_daily_value=10_000), _val(portfolio), policy).approved
    assert not assess(_cand(asset, annual_volatility=0.9), _val(portfolio), policy).approved
    assert not assess(_cand(asset, spread_pct=3.0), _val(portfolio), policy).approved


def test_drawdown_halt_and_emergency(policy, portfolio, asset):
    assert not assess(_cand(asset), _val(portfolio), policy, current_drawdown_pct=25).approved
    assert not assess(_cand(asset), _val(portfolio), policy, emergency_halt=True).approved
    ok = assess(_cand(asset), _val(portfolio), policy)
    assert ok.approved and ok.position.units > 0 and ok.policy_version == policy.version


def test_correlation_halving(policy, portfolio, asset):
    other = Asset(symbol="OTH", name="Other", asset_class=AssetClass.EQUITY, exchange="LSE", currency="GBP", sector="x")
    portfolio.register_asset(other)
    portfolio.add(Transaction(ts=NOW - timedelta(days=10), type=TxType.BUY, symbol="OTH", units=100, price=40))
    val = portfolio.value({"OTH": 40})
    ps = position_size(_cand(asset, correlations={"OTH": 0.95}), val, policy)
    assert ps.binding_constraint == "correlation_halving"


def test_sector_concentration_limit(policy, portfolio, asset):
    portfolio.register_asset(Asset(symbol="IND", name="Ind", asset_class=AssetClass.EQUITY, exchange="LSE",
                                   currency="GBP", sector="industrials"))
    portfolio.add(Transaction(ts=NOW - timedelta(days=5), type=TxType.BUY, symbol="IND", units=1000, price=25))
    ps = position_size(_cand(asset), portfolio.value({"IND": 25}), policy)
    assert ps.value == pytest.approx(0, abs=1)   # 25% sector cap already used
    assert not assess(_cand(asset), portfolio.value({"IND": 25}), policy).approved


def test_stress_scenarios_cover_required_regimes(portfolio):
    s = stress_test(portfolio.value({}))
    for k in ("equity_crash_2008", "high_inflation_1970s", "rates_up_2022", "recession", "liquidity_crisis", "covid_gap_2020"):
        assert k in s


def test_stop_does_not_guarantee_exit():
    assert realised_slippage_loss(100, 95, 80) == 20   # gap opens at 80: loss is 20, not 5
