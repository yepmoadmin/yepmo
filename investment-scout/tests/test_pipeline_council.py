from datetime import timedelta

import numpy as np
import pytest

from conftest import NOW, catalyst, make_ctx, make_series, src, uptrend
from scout.council.agents import CaseFile, chief_investment_officer, convene
from scout.models import (AgentOpinion, Asset, AssetClass, DataPoint, Fundamentals, Horizon, Label, RecommendationType,
                          RiskDecision, SourceTier)
from scout.pipeline import MacroContext, evaluate
from scout.quant.simulation import build_scenarios
from scout.scoring import FactorInput, score
from scout.verification import VerificationReport


def _best_buy(portfolio, policy, profile, asset):
    """Search a few seeds for a fixture that produces a BUY (deterministic).
    Uses an ETF: UK stamp duty on shares makes most short-term share trades
    fail the after-cost risk/reward gate, which is intended behaviour."""
    asset.asset_class = AssetClass.ETF
    for seed in range(1, 60):
        s = make_series(uptrend(seed=seed, drift=0.0015), volume=2_000_000)
        ctx = make_ctx({"TST": s}, portfolio, policy, profile)
        ev = evaluate(asset, Horizon.SHORT, ctx, catalysts=[catalyst()])
        if ev.decision == RecommendationType.BUY:
            return ev, s
    pytest.fail("no BUY fixture found")


def test_end_to_end_buy_has_every_required_field(portfolio, policy, profile, asset):
    ev, _ = _best_buy(portfolio, policy, profile, asset)
    r = ev.recommendation
    assert r.risk.approved and r.suggested_position and r.suggested_position.units > 0
    assert r.source_references and r.price_timestamp and r.invalidation_conditions and r.exit_strategy
    probs = [r.bull_scenario.probability, r.base_scenario.probability, r.bear_scenario.probability]
    assert sum(probs) == pytest.approx(1)
    assert r.expected_return_pct == pytest.approx(sum(s.probability * s.return_pct for s in
                                                      (r.bull_scenario, r.base_scenario, r.bear_scenario)), abs=1e-3)
    assert r.opportunity_score >= 75
    assert len(r.council.opinions) == 11
    assert r.data_label == Label.VERIFIED_FACT
    assert "not regulated financial advice" in r.disclaimer


def test_stamp_duty_costs_reduce_short_term_share_trades(portfolio, policy, profile, asset):
    from scout.costs import round_trip_cost_pct
    etf = asset.model_copy(update={"asset_class": AssetClass.ETF})
    assert round_trip_cost_pct(asset, profile["costs"]) > round_trip_cost_pct(etf, profile["costs"]) + 0.45


def test_simulated_data_refused_unless_allowed(portfolio, policy, profile, asset):
    s = make_series(uptrend(), label=Label.SIMULATED, tier=SourceTier.SIMULATED)
    ev = evaluate(asset, Horizon.SHORT, make_ctx({"TST": s}, portfolio, policy, profile), catalysts=[catalyst()])
    assert ev.decision == RecommendationType.NO_ACTION and ev.recommendation is None
    profile["_allow_simulated"] = True
    ev = evaluate(asset, Horizon.SHORT, make_ctx({"TST": s}, portfolio, policy, profile), catalysts=[catalyst()])
    if ev.recommendation:
        assert ev.recommendation.data_label == Label.SIMULATED and "SIMULATED" in ev.recommendation.asset_name


def test_api_outage_means_no_action(portfolio, policy, profile, asset):
    ev = evaluate(asset, Horizon.SHORT, make_ctx({}, portfolio, policy, profile))
    assert ev.decision == RecommendationType.NO_ACTION and "data unavailable" in ev.reasons[0]


def test_stale_data_means_no_action(portfolio, policy, profile, asset):
    s = make_series(uptrend(), end=NOW - timedelta(days=9))
    ev = evaluate(asset, Horizon.SHORT, make_ctx({"TST": s}, portfolio, policy, profile))
    assert ev.decision == RecommendationType.NO_ACTION and "stale" in ev.reasons[0]


def test_kill_switch_means_avoid(portfolio, policy, profile):
    a = Asset(symbol="TST", name="T", asset_class=AssetClass.EQUITY, exchange="LSE", currency="GBP", on_fca_warning_list=True)
    ev = evaluate(a, Horizon.SHORT, make_ctx({"TST": make_series(uptrend())}, portfolio, policy, profile))
    assert ev.decision == RecommendationType.AVOID


def test_missing_cash_rate_blocks_buy(portfolio, policy, profile, asset):
    for seed in range(1, 30):
        s = make_series(uptrend(seed=seed, drift=0.0015), volume=2_000_000)
        ctx = make_ctx({"TST": s}, portfolio, policy, profile, macro=MacroContext(regime="risk_on"))
        ev = evaluate(asset, Horizon.SHORT, ctx, catalysts=[catalyst()])
        assert ev.decision != RecommendationType.BUY


def test_crash_regime_produces_no_buys(portfolio, policy, profile, asset):
    rng = np.random.default_rng(11)
    crash = np.r_[uptrend(300), uptrend(300)[-1] * np.cumprod(1 + rng.normal(-0.006, 0.03, 60))]
    ctx = make_ctx({"TST": make_series(crash)}, portfolio, policy, profile,
                   macro=MacroContext(4.0, 4.3, "risk_off"))
    ev = evaluate(asset, Horizon.SHORT, ctx, catalysts=[catalyst()])
    assert ev.decision != RecommendationType.BUY


def test_emergency_halt_blocks_buy(portfolio, policy, profile, asset):
    ev, s = _best_buy(portfolio, policy, profile, asset)
    ctx = make_ctx({"TST": s}, portfolio, policy, profile, emergency_halt=True)
    ev2 = evaluate(asset, Horizon.SHORT, ctx, catalysts=[catalyst()])
    assert ev2.decision == RecommendationType.AVOID and ev2.council.risk_veto


def test_mistake_lessons_reach_the_bear(portfolio, policy, profile, asset):
    ev, s = _best_buy(portfolio, policy, profile, asset)
    ctx = make_ctx({"TST": s}, portfolio, policy, profile,
                   lessons=[{"tag": "MISTAKE", "rule": "Do not chase industrials after a 3-month run",
                             "applies_to": {"sector": "industrials"}}])
    ev2 = evaluate(asset, Horizon.SHORT, ctx, catalysts=[catalyst()])
    bear = next(o for o in ev2.council.opinions if o.agent == "Bear Investment Analyst")
    assert any("Do not chase" in p for p in bear.points)


def _case(**kw):
    sc = score(Horizon.SHORT, {k: FactorInput(95, "x") for k in ("momentum", "catalyst", "risk_reward", "liquidity",
                                                                 "technical_setup", "market_conditions")}, 1.0)
    rep = VerificationReport()
    rep.checks.append("ok")
    d = dict(symbol="X", name="X", horizon=Horizon.SHORT, price=10, score=sc,
             risk=RiskDecision(approved=False, hard_violations=["volatility too high"], warnings=[], policy_version="t"),
             scenarios=build_scenarios((0.4, 20), (0.4, 2), (0.2, -8), 2, {}), verification=rep,
             opportunity_cost_verdict="ok", beats_alternatives=True, benchmark_expected_pct=1.0)
    d.update(kw)
    return CaseFile(**d)


def test_cio_cannot_override_risk_veto():
    c = _case()
    unanimous = [AgentOpinion(agent=n, stance="support", confidence=1, summary="yes") for n in
                 ("Global Opportunity Research", "Quantitative Analysis", "Bull Investment Analyst", "Investment Auditor")]
    unanimous.append(AgentOpinion(agent="Risk Management", stance="veto", confidence=1, summary="no"))
    unanimous.append(AgentOpinion(agent="Bear Investment Analyst", stance="oppose", confidence=0.5, summary="no"))
    rec = chief_investment_officer(c, unanimous)
    assert rec.decision == RecommendationType.AVOID and rec.risk_veto
    assert rec.disagreements   # disagreement recorded


def test_bear_always_argues_against_and_auditor_vetoes_bad_data():
    c = _case()
    c.verification.issues.append("sources disagree on price")
    rec = convene(c)
    bear = next(o for o in rec.opinions if o.agent == "Bear Investment Analyst")
    aud = next(o for o in rec.opinions if o.agent == "Investment Auditor")
    assert bear.stance == "oppose" and aud.stance == "veto"


def test_quant_agent_detects_inconsistent_scenarios():
    from scout.council.agents import quant_agent
    sc = build_scenarios((0.4, -5), (0.4, 2), (0.2, 10), 2, {})   # bull below bear
    assert quant_agent(_case(scenarios=sc)).flags


def _dp(name, value, label=Label.VERIFIED_FACT, tier=SourceTier.SECONDARY):
    return DataPoint(name=name, value=value, label=label, as_of=NOW - timedelta(days=30), source=src(tier))


def test_long_term_good_business_vs_good_price(portfolio, policy, profile, asset):
    f = Fundamentals(symbol="TST", period_end=NOW - timedelta(days=60), currency="GBP",
                     revenue=[_dp("rev", v) for v in (800, 900, 1020, 1180)],
                     net_income=[_dp("ni", v) for v in (80, 95, 110, 130)],
                     free_cash_flow=[_dp("fcf", v) for v in (70, 90, 105, 125)],
                     operating_margin=_dp("om", 0.22), roic=_dp("roic", 0.20), net_debt=_dp("nd", 100),
                     ebitda=_dp("ebitda", 250), shares_outstanding=_dp("sh", 100), eps=_dp("eps", 1.3),
                     interest_coverage=_dp("ic", 12), moat_rating=_dp("moat", 0.7, Label.ASSUMPTION),
                     management_rating=_dp("mgmt", 0.6, Label.ASSUMPTION), industry_growth=_dp("ig", 0.06, Label.ANALYST_ESTIMATE))
    closes = np.full(300, 60.0) * np.linspace(0.95, 1.0, 300)
    ctx = make_ctx({"TST": make_series(closes)}, portfolio, policy, profile)
    ev = evaluate(asset, Horizon.LONG, ctx, fundamentals=f, market_cap=60 * 100)
    r = ev.recommendation
    assert r is not None and r.investment_horizon == Horizon.LONG
    assert {"fundamentals", "valuation", "growth"} <= {x.factor for x in r.score.factors}
    # Same business at 4x the price must score lower on valuation
    ctx2 = make_ctx({"TST": make_series(closes * 4)}, portfolio, policy, profile)
    ev2 = evaluate(asset, Horizon.LONG, ctx2, fundamentals=f, market_cap=240 * 100)
    v1 = next(x.score for x in r.score.factors if x.factor == "valuation")
    v2 = next(x.score for x in ev2.recommendation.score.factors if x.factor == "valuation")
    assert v2 < v1
    assert ev2.recommendation.recommendation_type != RecommendationType.BUY


def test_long_term_without_fundamentals_no_action(portfolio, policy, profile, asset):
    ev = evaluate(asset, Horizon.LONG, make_ctx({"TST": make_series(uptrend())}, portfolio, policy, profile))
    assert ev.decision == RecommendationType.NO_ACTION
