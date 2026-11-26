"""Engine B: long-term investment intelligence (1 year to decades).

Separates 'good business' (quality factors) from 'attractive price'
(valuation). Every input comes from a Fundamentals record with provenance;
anything missing is reported as missing."""
from __future__ import annotations

from dataclasses import dataclass, field

from scout.models import Fundamentals
from scout.quant import valuation as qv
from scout.quant.simulation import annualise_pct, build_scenarios
from scout.scoring import FactorInput, linear


@dataclass
class LongTermAnalysis:
    factors: dict[str, FactorInput]
    metrics: dict
    fair_value: qv.FairValue | None
    scenarios: object | None
    quality_verdict: str
    valuation_verdict: str
    notes: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def _vals(points):
    return [p.value for p in points]


def analyse(f: Fundamentals, price: float, market_cap: float, discount_rate: float = 0.09,
            terminal_growth: float = 0.025, years: int = 10, horizon_years: float = 3.0,
            cost_pct: float = 0.5) -> LongTermAnalysis:
    notes, missing, m = [], [], {}
    rev = _vals(f.revenue)
    fcf = _vals(f.free_cash_flow)
    ni = _vals(f.net_income)

    # --- growth
    if len(rev) >= 3:
        years_span = len(rev) - 1
        rev_cagr = qv.growth_rates([rev[0], rev[-1]])[0]
        rev_cagr = (1 + rev_cagr) ** (1 / years_span) - 1
        m["revenue_cagr"] = rev_cagr
        m["revenue_accelerating"] = qv.is_accelerating(rev)
        growth_score = linear(rev_cagr, 0.0, 0.25) + (10 if m["revenue_accelerating"] else 0)
        if f.industry_growth:
            growth_score = 0.7 * growth_score + 0.3 * linear(f.industry_growth.value, 0.0, 0.15)
        growth = FactorInput(min(growth_score, 100), f"revenue CAGR {rev_cagr*100:.1f}%"
                             + (" and accelerating" if m["revenue_accelerating"] else ""))
    else:
        growth = FactorInput(None, "fewer than 3 periods of revenue")
        missing.append("revenue history")

    # --- business fundamentals (profitability and cash conversion)
    parts, expl = [], []
    if f.operating_margin:
        parts.append(linear(f.operating_margin.value, 0.0, 0.30))
        expl.append(f"operating margin {f.operating_margin.value*100:.1f}%")
    if f.roic:
        parts.append(linear(f.roic.value, 0.05, 0.25))
        expl.append(f"ROIC {f.roic.value*100:.1f}%")
    if fcf and ni and ni[-1] > 0:
        conv = fcf[-1] / ni[-1]
        m["fcf_conversion"] = conv
        parts.append(linear(conv, 0.5, 1.1))
        expl.append(f"FCF/net income {conv:.2f}")
    fundamentals = FactorInput(sum(parts) / len(parts) if parts else None, ", ".join(expl) or "no profitability data")
    if not parts:
        missing.append("profitability")

    # --- financial strength
    fs_parts, fs_expl = [], []
    if f.net_debt and f.ebitda and f.ebitda.value > 0:
        lev = f.net_debt.value / f.ebitda.value
        m["net_debt_to_ebitda"] = lev
        fs_parts.append(linear(lev, 4.0, 0.0))
        fs_expl.append(f"net debt/EBITDA {lev:.2f}x")
    if f.interest_coverage:
        fs_parts.append(linear(f.interest_coverage.value, 2.0, 15.0))
        fs_expl.append(f"interest cover {f.interest_coverage.value:.1f}x")
    strength = FactorInput(sum(fs_parts) / len(fs_parts) if fs_parts else None, ", ".join(fs_expl) or "no balance-sheet data")

    # --- competitive advantage (judgement, labelled) and management
    moat = FactorInput(f.moat_rating.value * 100 if f.moat_rating else None,
                       f"moat judgement ({f.moat_rating.label.value})" if f.moat_rating else "no moat assessment")
    if f.gross_margin_trend and moat.score is not None:
        moat.score = max(0, min(100, moat.score + f.gross_margin_trend.value * 2))
    mgmt = FactorInput(f.management_rating.value * 100 if f.management_rating else None,
                       f"management judgement ({f.management_rating.label.value})" if f.management_rating else "no management assessment")
    if f.insider_net_buying and mgmt.score is not None:
        mgmt.score = max(0, min(100, mgmt.score + (5 if f.insider_net_buying.value > 0 else -5)))
    industry = FactorInput(linear(f.industry_growth.value, -0.02, 0.15) if f.industry_growth else None,
                           f"industry growth {f.industry_growth.value*100:.1f}%/yr ({f.industry_growth.label.value})"
                           if f.industry_growth else "no industry outlook")

    # --- valuation (DCF + multiples)
    fv = None
    val_parts, val_expl = [], []
    if fcf and fcf[-1] > 0 and f.shares_outstanding and f.net_debt:
        g = m.get("revenue_cagr", 0.05)
        g = max(-0.05, min(g, 0.20))  # cap near-term growth assumption: no heroic extrapolation
        fv = qv.fair_value_range(price, fcf[-1], g, years, terminal_growth, discount_rate, f.net_debt.value,
                                 f.shares_outstanding.value)
        m["fair_value_mid"], m["fair_value_low"], m["fair_value_high"] = fv.mid, fv.low, fv.high
        m["margin_of_safety_pct"] = fv.margin_of_safety_pct
        m["implied_growth"] = fv.implied_growth
        val_parts.append(linear(fv.margin_of_safety_pct, -30, 35))
        val_expl.append(f"DCF mid {fv.mid:.2f} vs price {price:.2f} (margin of safety {fv.margin_of_safety_pct:.0f}%)")
        if fv.implied_growth is not None:
            val_expl.append(f"price implies {fv.implied_growth*100:.1f}%/yr FCF growth for {years}y")
        m["fcf_yield"] = qv.fcf_yield(fcf[-1], market_cap)
        val_parts.append(linear(m["fcf_yield"], 0.01, 0.08))
    elif fcf and fcf[-1] <= 0:
        notes.append("negative free cash flow: DCF not meaningful")
    if f.eps:
        pe = qv.pe_ratio(price, f.eps.value)
        m["pe"] = pe
        if pe:
            val_parts.append(linear(pe, 40, 10))
            val_expl.append(f"P/E {pe:.1f}")
    if f.ebitda and f.net_debt:
        ev = qv.ev_to_ebitda(market_cap, f.net_debt.value, f.ebitda.value)
        m["ev_ebitda"] = ev
        if ev:
            val_parts.append(linear(ev, 25, 6))
            val_expl.append(f"EV/EBITDA {ev:.1f}")
    valuation = FactorInput(sum(val_parts) / len(val_parts) if val_parts else None, "; ".join(val_expl) or "no valuation inputs")
    if not val_parts:
        missing.append("valuation")
    if f.dividend_per_share and f.eps:
        cover = qv.dividend_cover(f.eps.value, f.dividend_per_share.value)
        m["dividend_yield"] = f.dividend_per_share.value / price
        m["dividend_cover"] = cover
        if cover is not None and cover < 1.2:
            notes.append(f"dividend cover {cover:.2f}x: dividend may not be sustainable")

    factors = {"fundamentals": fundamentals, "valuation": valuation, "growth": growth,
               "competitive_advantage": moat, "financial_strength": strength, "management": mgmt,
               "industry_outlook": industry}

    q_scores = [x.score for x in (fundamentals, moat, strength) if x.score is not None]
    quality = sum(q_scores) / len(q_scores) if q_scores else None
    quality_verdict = "unknown" if quality is None else ("high-quality business" if quality >= 70 else
                                                        "average business" if quality >= 45 else "weak business")
    valuation_verdict = "unknown" if valuation.score is None else (
        "attractively priced" if valuation.score >= 65 else "fairly priced" if valuation.score >= 45 else "expensive")
    if quality_verdict == "high-quality business" and valuation_verdict == "expensive":
        notes.append("Good business, but the price already reflects it: a great company can be a poor investment.")

    scenarios = None
    if fv is not None:
        # Scenario returns: move toward low/mid/high fair value over the horizon, plus dividends, minus costs.
        dy = m.get("dividend_yield", 0.0) * horizon_years * 100
        def ret(target):
            return (target / price - 1) * 100 + dy - cost_pct
        bear_target = min(fv.low, price * 0.75)
        scenarios = build_scenarios(
            bull=(0.25, ret(fv.high)), base=(0.50, ret((fv.mid + price) / 2)), bear=(0.25, ret(bear_target)),
            horizon_months=horizon_years * 12,
            assumptions={"bull": [f"price converges to optimistic DCF value {fv.high:.2f}"],
                         "base": [f"price closes half the gap to DCF mid {fv.mid:.2f}"],
                         "bear": [f"de-rating to {bear_target:.2f} (low DCF or -25%, whichever is lower)"]},
            evidence={"base": val_expl})
        m["expected_return_pct"] = scenarios.expected_return_pct
        m["expected_annualised_pct"] = annualise_pct(scenarios.expected_return_pct, horizon_years * 12)
    return LongTermAnalysis(factors, m, fv, scenarios, quality_verdict, valuation_verdict, notes, missing)
