"""Transparent opportunity scoring.

Each factor is scored 0..100 from deterministic inputs. Missing factors are
not guessed: they score nothing and add a penalty. Risk overrides and
evidence quality can only lower the result. A score ranks research priority;
it is not a probability of profit.
"""
from __future__ import annotations

from dataclasses import dataclass

from scout.models import MODEL_VERSION, Classification, FactorScore, Horizon, ScoreResult

SHORT_TERM_WEIGHTS = {
    "momentum": 0.20,
    "catalyst": 0.20,
    "risk_reward": 0.20,
    "liquidity": 0.15,
    "technical_setup": 0.15,
    "market_conditions": 0.10,
}
LONG_TERM_WEIGHTS = {
    "fundamentals": 0.25,
    "valuation": 0.20,
    "growth": 0.20,
    "competitive_advantage": 0.15,
    "financial_strength": 0.10,
    "management": 0.05,
    "industry_outlook": 0.05,
}
WEIGHTS_VERSION = "weights-2026.11-initial"
THRESHOLDS = {"priority": 85.0, "strong": 75.0, "watchlist": 65.0}
MISSING_PENALTY_PER_WEIGHT = 20.0   # points lost per unit of weight with missing data (on top of scoring zero)
CRITICAL = {Horizon.SHORT: {"risk_reward", "liquidity"}, Horizon.LONG: {"valuation", "fundamentals"}}


def clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def linear(x: float, x0: float, x1: float) -> float:
    """Map x linearly so x0 -> 0 and x1 -> 100 (works for decreasing maps when x1 < x0)."""
    if x1 == x0:
        raise ValueError("degenerate range")
    return clamp((x - x0) / (x1 - x0) * 100)


def evidence_multiplier(eq: float) -> float:
    return min(1.0, 0.6 + 0.4 * eq / 0.75)


def classify(score: float) -> Classification:
    if score >= THRESHOLDS["priority"]:
        return Classification.PRIORITY
    if score >= THRESHOLDS["strong"]:
        return Classification.STRONG
    if score >= THRESHOLDS["watchlist"]:
        return Classification.WATCHLIST
    return Classification.REJECT


@dataclass
class FactorInput:
    score: float | None
    explanation: str


def score(strategy: Horizon, inputs: dict[str, FactorInput], evidence_quality: float,
          risk_overrides: list[str] | None = None, weights: dict[str, float] | None = None,
          min_evidence_quality: float = 0.5) -> ScoreResult:
    weights = weights or (SHORT_TERM_WEIGHTS if strategy == Horizon.SHORT else LONG_TERM_WEIGHTS)
    if abs(sum(weights.values()) - 1) > 1e-9:
        raise ValueError("weights must sum to 1")
    risk_overrides = list(risk_overrides or [])
    factors, raw, missing_w = [], 0.0, 0.0
    for name, w in weights.items():
        fi = inputs.get(name)
        if fi is None or fi.score is None:
            missing_w += w
            factors.append(FactorScore(factor=name, weight=w, score=None, data_complete=False,
                                       explanation=(fi.explanation if fi else "no data") + " (missing: scored 0 and penalised)"))
            if name in CRITICAL[strategy]:
                risk_overrides.append(f"critical factor '{name}' has no data")
            continue
        s = clamp(fi.score)
        raw += w * s
        factors.append(FactorScore(factor=name, weight=w, score=round(s, 1), explanation=fi.explanation))
    penalty = missing_w * MISSING_PENALTY_PER_WEIGHT
    final = clamp(raw - penalty)
    # Evidence quality can only scale the score down. Good evidence (>= 0.75,
    # e.g. reputable vendor data) carries no penalty; weaker evidence is cut.
    eq = max(0.0, min(1.0, evidence_quality))
    final *= evidence_multiplier(eq)
    if eq < min_evidence_quality:
        risk_overrides.append(f"evidence quality {eq:.2f} below minimum {min_evidence_quality}")
    cls = classify(final)
    if risk_overrides:
        # Any override caps the result at watchlist; hard ones reject outright.
        if cls in (Classification.PRIORITY, Classification.STRONG):
            cls = Classification.WATCHLIST
        if any(k in r for r in risk_overrides for k in ("critical", "evidence quality", "kill switch", "risk engine")):
            cls = Classification.REJECT
    completeness = 1 - missing_w
    if eq >= 0.8 and completeness >= 0.9 and not risk_overrides:
        confidence = "high"
    elif eq >= 0.55 and completeness >= 0.75:
        confidence = "medium"
    else:
        confidence = "low"
    return ScoreResult(strategy=strategy, raw_score=round(raw, 2), missing_data_penalty=round(penalty, 2),
                       final_score=round(final, 2), classification=cls, factors=factors,
                       evidence_quality=eq, confidence=confidence, risk_overrides=risk_overrides,
                       model_version=MODEL_VERSION, weights_version=WEIGHTS_VERSION)
