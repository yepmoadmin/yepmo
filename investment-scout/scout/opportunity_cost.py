"""Opportunity cost: compare a candidate with cash, government bonds, an index,
and the best other idea, on a risk-adjusted, after-cost basis. The engine is
allowed to conclude that doing nothing is best."""
from __future__ import annotations

from dataclasses import dataclass

from scout.models import OpportunityComparison


@dataclass
class Alternative:
    name: str
    expected_return_pct: float     # over the same horizon, after costs and tax
    volatility_pct: float          # over the same horizon
    note: str = ""


def compare(candidate: Alternative, alternatives: list[Alternative], cash_return_pct: float,
            min_edge: float = 0.05) -> tuple[list[OpportunityComparison], str, bool]:
    """Risk-adjusted = (expected - cash) / volatility. The candidate must beat
    every alternative's risk-adjusted figure by `min_edge` AND beat cash in
    absolute terms. Returns (table, verdict, candidate_wins)."""
    def ra(a: Alternative) -> float:
        return (a.expected_return_pct - cash_return_pct) / a.volatility_pct if a.volatility_pct > 0 else 0.0
    rows = [OpportunityComparison(alternative=a.name, expected_return_pct=round(a.expected_return_pct, 2),
                                  volatility_pct=round(a.volatility_pct, 2), risk_adjusted=round(ra(a), 3), note=a.note)
            for a in [candidate] + alternatives]
    cand_ra = ra(candidate)
    best_alt = max(alternatives, key=ra) if alternatives else None
    if candidate.expected_return_pct <= cash_return_pct:
        return rows, f"Candidate does not beat cash ({cash_return_pct:.2f}%). Holding cash is better.", False
    if best_alt and cand_ra < ra(best_alt) + min_edge:
        return rows, (f"{best_alt.name} offers similar or better risk-adjusted return "
                      f"({ra(best_alt):.2f} vs {cand_ra:.2f}). Prefer the alternative or wait."), False
    return rows, f"Candidate is the best risk-adjusted use of capital ({cand_ra:.2f}).", True


def standard_alternatives(horizon_months: float, cash_rate_annual_pct: float, gilt_yield_annual_pct: float | None,
                          index_expected_annual_pct: float = 6.0, index_vol_annual_pct: float = 16.0) -> list[Alternative]:
    """Default comparison set. Index assumptions are long-run model assumptions
    (labelled as such), not forecasts; replace them with your own."""
    yrs = horizon_months / 12
    alts = [Alternative("Global index fund (model assumption)", ((1 + index_expected_annual_pct / 100) ** yrs - 1) * 100 - 0.2,
                        index_vol_annual_pct * yrs ** 0.5, "long-run assumption, not a forecast")]
    if gilt_yield_annual_pct is not None:
        alts.append(Alternative("UK government bond (hold to maturity)", ((1 + gilt_yield_annual_pct / 100) ** yrs - 1) * 100,
                                max(1.0, 6.0 * yrs ** 0.5), "yield as supplied"))
    alts.append(Alternative("Cash / money-market", ((1 + cash_rate_annual_pct / 100) ** yrs - 1) * 100, 0.1, "rate as supplied"))
    return alts
