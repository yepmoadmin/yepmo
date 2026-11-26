"""Research pipeline: verified data -> engine -> score -> scenarios -> opportunity
cost -> risk engine -> council -> validated recommendation -> journal.

Every stage can stop the process. The output is either a validated
Recommendation or an Evaluation explaining why there is none."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from scout.base_rates import target_before_stop
from scout.costs import round_trip_cost_pct
from scout.council.agents import CaseFile, convene
from scout.data.providers import DataUnavailable, ProviderChain
from scout.engines import long_term, short_term
from scout.models import (Asset, Catalyst, CouncilRecord, Fundamentals, Horizon, Label, PriceSeries, Recommendation,
                          RecommendationType, ScenarioSet, ScoreResult, SourceRef, utcnow)
from scout.opportunity_cost import Alternative, compare, standard_alternatives
from scout.portfolio import Portfolio
from scout.quant import metrics as qm
from scout.quant.simulation import build_scenarios
from scout.risk.engine import CandidateRisk, RiskPolicy, assess
from scout.scoring import score
from scout.verification import (VerificationReport, check_datapoint, check_price_series, cross_check_prices,
                                evidence_quality, fundamentals_points, kill_switches)


SIMULATED_STAND_IN_EVIDENCE = 0.75


@dataclass
class MacroContext:
    """Rates and regime with provenance. Values missing -> opportunity-cost check cannot pass."""
    cash_rate_annual_pct: float | None = None
    gilt_yield_annual_pct: float | None = None
    regime: str | None = None            # risk_on / neutral / risk_off
    sources: list[SourceRef] = field(default_factory=list)
    points: list[str] = field(default_factory=list)
    simulated: bool = False


@dataclass
class Context:
    data: ProviderChain
    portfolio: Portfolio
    prices: dict[str, float]               # latest prices of current holdings
    policy: RiskPolicy
    profile: dict
    macro: MacroContext
    fx_to_base: dict[str, float] = field(default_factory=dict)
    benchmark_symbol: str | None = None
    journal: object | None = None
    lessons: list[dict] = field(default_factory=list)
    current_drawdown_pct: float = 0.0
    emergency_halt: bool = False
    now: datetime | None = None


@dataclass
class Evaluation:
    symbol: str
    horizon: Horizon
    decision: RecommendationType
    reasons: list[str]
    score: ScoreResult | None = None
    recommendation: Recommendation | None = None
    council: CouncilRecord | None = None
    verification: VerificationReport | None = None


def _applicable_lessons(ctx: Context, asset: Asset, horizon: Horizon) -> list[str]:
    out = []
    for l in ctx.lessons:
        if l.get("tag") != "MISTAKE":
            continue
        scope = l.get("applies_to", {})
        if scope.get("asset_class") in (None, asset.asset_class.value) and scope.get("horizon") in (None, horizon.value) \
                and scope.get("sector") in (None, asset.sector):
            out.append(l["rule"])
    return out


def evaluate(asset: Asset, horizon: Horizon, ctx: Context, *, fundamentals: Fundamentals | None = None,
             market_cap: float | None = None, catalysts: list[Catalyst] | None = None,
             sentiment: dict | None = None) -> Evaluation:
    now = ctx.now or utcnow()
    rep = VerificationReport()
    # ---- 1. accessibility & kill switches (before any analysis)
    rep.kill_switches = kill_switches(asset, ctx.profile, hype_dominant=bool((sentiment or {}).get("hype_dominant")))
    rep.checks.append(f"kill-switch screen: {len(rep.kill_switches)} triggered")
    if rep.kill_switches:
        return Evaluation(asset.symbol, horizon, RecommendationType.AVOID, [f"kill switch: {k}" for k in rep.kill_switches],
                          verification=rep)
    # ---- 2. data
    try:
        series = ctx.data.history(asset.symbol)
    except DataUnavailable as e:
        return Evaluation(asset.symbol, horizon, RecommendationType.NO_ACTION, [f"data unavailable: {e}"], verification=rep)
    check_price_series(series, horizon, ctx.policy.data, rep, now=now)
    cross_check_prices(ctx.data.all_histories(asset.symbol), ctx.policy["data"]["cross_source_price_tolerance_pct"], rep)
    if rep.simulated and not _simulated_allowed(ctx):
        return Evaluation(asset.symbol, horizon, RecommendationType.NO_ACTION, ["simulated data not allowed"], verification=rep)
    if not rep.passed:
        return Evaluation(asset.symbol, horizon, RecommendationType.NO_ACTION, rep.issues, verification=rep)
    benchmark = None
    if ctx.benchmark_symbol:
        try:
            benchmark = ctx.data.history(ctx.benchmark_symbol)
        except DataUnavailable:
            rep.warnings.append("benchmark history unavailable: relative strength not assessed")

    costs = ctx.profile.get("costs", {})
    cost_rt = round_trip_cost_pct(asset, costs, base_currency=ctx.profile.get("base_currency", "GBP"))
    closes = np.array([b.close for b in series.bars])
    rets = qm.simple_returns(closes)
    vol = qm.volatility(rets[-252:])
    adv = float(np.mean([b.close * b.volume for b in series.bars[-20:]]))
    fx = 1.0 if asset.currency == ctx.portfolio.base_currency else ctx.fx_to_base.get(asset.currency)
    if fx is None:
        return Evaluation(asset.symbol, horizon, RecommendationType.NO_ACTION,
                          [f"no {asset.currency}->{ctx.portfolio.base_currency} FX rate supplied"], verification=rep)

    # ---- 3. engine
    price_pts_quality = 0.0 if rep.simulated else (1.0 if series.source.tier.value == 1 else 0.75)
    technical, fundamental, signals, concerns = {}, {}, [], []
    scenarios: ScenarioSet | None = None
    entry, stop, targets, holding, invalidation, exit_strategy, entry_conditions = None, None, [], "", [], [], []
    horizon_months = 2.0
    if horizon == Horizon.SHORT:
        st = short_term.analyse(series, cost_rt, catalysts, benchmark, ctx.macro.regime,
                                ctx.policy["liquidity"]["min_avg_daily_value_gbp"])
        technical, signals, concerns = st.features, st.signals, st.concerns
        factors = st.factors
        eq = price_pts_quality if not catalysts else (price_pts_quality + np.mean(
            [0.0 if c.label == Label.SIMULATED else {1: 1.0, 2: 0.75, 3: 0.35}.get(c.source.tier.value, 0.0)
             for c in catalysts])) / 2
        if st.plan:
            p = st.plan
            entry, stop, targets, holding = p.entry_price, p.stop_price, p.targets, p.holding_period
            invalidation, entry_conditions = p.invalidation, p.entry_conditions
            exit_strategy = [f"Take partial profit at {p.targets[0]:.2f}, trail stop to entry",
                             f"Exit remainder at {p.targets[1]:.2f} or at end of holding period ({p.holding_period})",
                             f"Exit on a daily close below {p.stop_price:.2f}; a gap may fill below this level"]
            window = 40
            tgt_pct, stp_pct = p.targets[0] / entry - 1, 1 - stop / entry
            h_ = [b.high for b in series.bars]
            l_ = [b.low for b in series.bars]
            br = target_before_stop(closes, h_, l_, tgt_pct, stp_pct, window)
            gap = ctx.policy["position"]["gap_slippage_multiplier"]
            scenarios = build_scenarios(
                bull=(br.p_target, tgt_pct * 100 - cost_rt),
                base=(br.p_neither, br.neither_median_return * 100 - cost_rt),
                bear=(1 - br.p_target - br.p_neither, -stp_pct * gap * 100 - cost_rt),
                horizon_months=horizon_months,
                assumptions={"bull": [f"first target {p.targets[0]:.2f} reached within {window} trading days"],
                             "base": ["neither level reached; position closed at end of window"],
                             "bear": [f"stop {stop:.2f} hit, with {gap}x gap/slippage allowance"]},
                evidence={"bull": [br.note], "base": [br.note], "bear": [br.note]})
    else:
        if fundamentals is None or market_cap is None:
            return Evaluation(asset.symbol, horizon, RecommendationType.NO_ACTION,
                              ["no sourced fundamentals supplied: long-term analysis not possible"], verification=rep)
        pts = fundamentals_points(fundamentals)
        flags = [check_datapoint(dp, rep, ctx.policy["data"]["max_fundamentals_age_days"], now) for dp in pts]
        if any(dp.label == Label.SIMULATED for dp in pts):
            rep.simulated = True
        eq = evidence_quality(pts, flags)
        lt = long_term.analyse(fundamentals, closes[-1], market_cap, cost_pct=cost_rt)
        factors = lt.factors
        fundamental = {"quality_verdict": lt.quality_verdict, "valuation_verdict": lt.valuation_verdict,
                       "notes": lt.notes, **{k: v for k, v in lt.metrics.items() if isinstance(v, (int, float, bool))}}
        concerns = lt.notes + [f"missing: {m}" for m in lt.missing]
        scenarios = lt.scenarios
        horizon_months = 36.0
        if lt.fair_value:
            entry = float(closes[-1])
            # Long-term 'stop' = thesis review level used for sizing (not a mechanical stop).
            stop = float(min(lt.fair_value.low, entry * 0.75))
            stop = min(stop, entry * 0.9)
            targets = [round(lt.fair_value.mid, 2), round(lt.fair_value.high, 2)]
            holding = "3+ years (review quarterly)"
            entry_conditions = [f"Buy at or below {min(entry, lt.fair_value.mid * 0.9):.2f} "
                                "(at least 10% below DCF mid value)"]
            invalidation = [f"Price falls below {stop:.2f}: full thesis review", "Revenue growth turns negative for two periods",
                            "Net debt/EBITDA rises above 3x", "Auditor change, restatement or profit warning"]
            exit_strategy = [f"Re-score when price reaches fair value {lt.fair_value.mid:.2f}",
                             f"Consider reducing above {lt.fair_value.high:.2f}", "Sell if thesis invalidated"]
    if rep.simulated:
        # Test mode only: give simulated inputs a stand-in evidence quality so the
        # whole pipeline (council, sizing, paper trading) can be exercised. The
        # output is labelled SIMULATED everywhere and can never be a real call.
        eq = SIMULATED_STAND_IN_EVIDENCE
        rep.checks.append(f"SIMULATED inputs: stand-in evidence quality {eq} used for testing only")
    rep.evidence_quality = float(eq)

    # ---- 4. score
    overrides = list(rep.issues)
    sc = score(horizon, factors, rep.evidence_quality, overrides, min_evidence_quality=ctx.policy["data"]["min_evidence_quality"])
    if scenarios is None or entry is None:
        return Evaluation(asset.symbol, horizon, RecommendationType.NO_ACTION,
                          ["no valid entry/scenario set"] + concerns, score=sc, verification=rep)

    # ---- 5. opportunity cost
    exp = scenarios.expected_return_pct
    bear_ret = scenarios.get("bear").return_pct
    cand_vol = vol * 100 * (horizon_months / 12) ** 0.5
    if ctx.macro.cash_rate_annual_pct is None:
        oc_rows, oc_verdict, beats = [], "cash rate not supplied: opportunity cost could not be assessed", False
        bench_exp = float("inf")
    else:
        alts = standard_alternatives(horizon_months, ctx.macro.cash_rate_annual_pct, ctx.macro.gilt_yield_annual_pct)
        cash_h = ((1 + ctx.macro.cash_rate_annual_pct / 100) ** (horizon_months / 12) - 1) * 100
        oc_rows, oc_verdict, beats = compare(Alternative(asset.symbol, exp, cand_vol), alts, cash_h)
        bench_exp = alts[0].expected_return_pct
    bull_ret = scenarios.get("bull").return_pct
    gates = ctx.policy.data.get("gates", {})
    if horizon == Horizon.SHORT:
        need = gates.get("min_risk_reward_short", 2.0)
        rr_after_costs = st.plan.risk_reward
        asym_ok = rr_after_costs >= need
        asym_msg = f"risk/reward after costs {rr_after_costs:.2f} is below the required {need:.1f}"
    else:
        need = gates.get("min_bull_bear_ratio_long", 2.0)
        asym_ok = bear_ret >= 0 or bull_ret >= need * abs(bear_ret)
        asym_msg = f"bull gain {bull_ret:.1f}% is less than {need:.0f}x the bear loss {abs(bear_ret):.1f}%"
    if not asym_ok:
        concerns.append(asym_msg)
        oc_verdict += f" However, {asym_msg}: wait."

    # ---- 6. risk engine (independent)
    val = ctx.portfolio.value(ctx.prices, ctx.fx_to_base)
    corrs = _correlations(ctx, series, val)
    spread = None
    cand = CandidateRisk(asset, entry * fx, stop * fx, vol, adv * fx, spread, corrs)
    risk = assess(cand, val, ctx.policy, current_drawdown_pct=ctx.current_drawdown_pct, emergency_halt=ctx.emergency_halt)
    if not risk.approved:
        sc.risk_overrides.append("risk engine rejection")

    # ---- 7. council
    fit = []
    for k, dim in (("sector", asset.sector), ("country", asset.country), ("theme", asset.theme)):
        w = val.allocation.get(k, {}).get(dim or "none", 0.0) if dim else 0.0
        if w > 15:
            fit.append(f"already {w:.0f}% exposed to {k} '{dim}'")
    case = CaseFile(asset.symbol, asset.name, horizon, float(closes[-1]), sc, risk, scenarios, rep, oc_verdict,
                    beats and asym_ok, bench_exp, technical, fundamental,
                    {"regime": ctx.macro.regime, "points": ctx.macro.points}, sentiment or {}, concerns, signals,
                    _applicable_lessons(ctx, asset, horizon), fit)
    council = convene(case, gates.get("min_score_to_recommend", 75.0))
    decision = council.decision

    # ---- 8. build & validate recommendation
    rid = f"rec-{now:%Y%m%d}-{asset.symbol}-{uuid.uuid4().hex[:6]}"
    sources = [series.source] + list(ctx.macro.sources) + [c.source for c in (catalysts or [])]
    if fundamentals:
        sources += [dp.source for dp in fundamentals_points(fundamentals)]
    label = Label.SIMULATED if (rep.simulated or ctx.macro.simulated) else Label.VERIFIED_FACT
    thesis = _thesis(horizon, signals, fundamental, sc)
    catalyst_txt = [c.description for c in (catalysts or [])] or ["none verified"]
    risks = concerns + risk.warnings + [f"Worst stress scenario: {min(risk.stress_results, key=risk.stress_results.get)} "
                                         f"{min(risk.stress_results.values()):.1f}% of portfolio"] if risk.stress_results else concerns
    rec = Recommendation(
        recommendation_id=rid, asset_name=asset.name + (" [SIMULATED]" if label == Label.SIMULATED else ""),
        ticker=asset.symbol, exchange=asset.exchange, asset_class=asset.asset_class, current_price=float(closes[-1]),
        currency=asset.currency, price_timestamp=series.last.ts, recommendation_date=now, investment_horizon=horizon,
        holding_period=holding, recommendation_type=decision, opportunity_score=sc.final_score,
        classification=sc.classification, confidence=sc.confidence, evidence_quality=sc.evidence_quality,
        entry_conditions=entry_conditions, stop_level=round(stop, 4), targets=list(targets), suggested_position=risk.position if decision == RecommendationType.BUY else None,
        bull_scenario=scenarios.get("bull"), base_scenario=scenarios.get("base"), bear_scenario=scenarios.get("bear"),
        expected_return_pct=round(exp, 3), estimated_downside_pct=round(bear_ret, 3),
        risk_reward=round((targets[0] - entry) / (entry - stop), 2) if entry > stop else 0.0,
        investment_thesis=thesis, catalysts=catalyst_txt, main_risks=risks or ["none identified (treat with caution)"],
        invalidation_conditions=invalidation, exit_strategy=exit_strategy, opportunity_cost=oc_rows,
        source_references=sources, score=sc, risk=risk, council=council, data_label=label, last_review_timestamp=now)
    if ctx.journal is not None:
        ctx.journal.append("recommendation", rec.model_dump(mode="json"), ref=rid, ts=now)
        ctx.journal.append("score", {"symbol": asset.symbol, "strategy": horizon.value, "score": sc.final_score,
                                     "classification": sc.classification.value, "model_version": sc.model_version,
                                     "weights_version": sc.weights_version}, ref=asset.symbol, ts=now)
    return Evaluation(asset.symbol, horizon, decision, [council.decision_rationale], sc, rec, council, rep)


def _simulated_allowed(ctx: Context) -> bool:
    return bool(ctx.profile.get("_allow_simulated", False))


def _correlations(ctx: Context, series: PriceSeries, val) -> dict[str, float]:
    out = {}
    c = np.array([b.close for b in series.bars])
    for pv in val.positions:
        try:
            h = ctx.data.history(pv.symbol)
        except DataUnavailable:
            continue
        hc = np.array([b.close for b in h.bars])
        n = min(len(c), len(hc), 253)
        if n > 30:
            out[pv.symbol] = qm.correlation(qm.simple_returns(c[-n:]), qm.simple_returns(hc[-n:]))
    return out


def _thesis(horizon: Horizon, signals, fundamental, sc: ScoreResult) -> str:
    if horizon == Horizon.SHORT:
        return ("Short-term setup: " + ("; ".join(signals) if signals else "no strong signal") +
                f". Score {sc.final_score:.0f}/100 (ranking, not a probability).")
    return (f"Long-term: {fundamental.get('quality_verdict', 'unknown')}, {fundamental.get('valuation_verdict', 'unknown')}. "
            f"Score {sc.final_score:.0f}/100 (ranking, not a probability).")
