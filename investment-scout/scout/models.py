"""Core data schemas. Every number that reaches a recommendation carries its
provenance (source, tier, timestamp, label) so nothing can be passed off as a
verified fact when it is not."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator

MODEL_VERSION = "scout-core-1.0.0"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AssetClass(str, Enum):
    EQUITY = "equity"
    ETF = "etf"
    INDEX_FUND = "index_fund"
    CRYPTO = "crypto"
    FX = "fx"
    PRECIOUS_METAL = "precious_metal"
    COMMODITY = "commodity"
    GOVERNMENT_BOND = "government_bond"
    CORPORATE_BOND = "corporate_bond"
    REIT = "reit"
    PRIVATE_EQUITY = "private_equity"
    VENTURE = "venture"
    OPTION = "option"
    OTHER = "other"


SPECULATIVE_CLASSES = {AssetClass.CRYPTO, AssetClass.VENTURE, AssetClass.OPTION, AssetClass.PRIVATE_EQUITY}


class Accessibility(str, Enum):
    PUBLIC = "public"          # exchange traded, available on mainstream platforms
    PRIVATE = "private"        # privately accessible (e.g. crowdfunding, private funds)
    RESTRICTED = "restricted"  # eligibility rules (sophisticated / HNW investors only)
    ILLIQUID = "illiquid"      # no reliable secondary market


class Horizon(str, Enum):
    SHORT = "short"   # intraday to several months
    LONG = "long"     # ~1 year to decades


class Label(str, Enum):
    """How much a statement can be trusted."""
    VERIFIED_FACT = "verified_fact"
    CALCULATED = "calculated"
    ANALYST_ESTIMATE = "analyst_estimate"
    ASSUMPTION = "model_assumption"
    AI_FORECAST = "ai_forecast"
    UNVERIFIED = "unverified"
    SIMULATED = "simulated"   # synthetic/mock data: never a real recommendation


class SourceTier(int, Enum):
    PRIMARY = 1      # exchange data, official filings, central banks, governments
    SECONDARY = 2    # reputable data providers and financial press
    INDUSTRY = 3     # trade press, analyst notes
    UNRELIABLE = 4   # social media, forums, promotions (hype detector only)
    SIMULATED = 9    # generated test data


class SourceRef(BaseModel):
    name: str
    tier: SourceTier
    url: Optional[str] = None
    retrieved_at: datetime
    published_at: Optional[datetime] = None
    period: Optional[str] = None
    snippet: Optional[str] = None  # exact text the number came from (evidence snippet rule)


class DataPoint(BaseModel):
    """A single number with provenance."""
    name: str
    value: float
    unit: str = ""
    label: Label
    as_of: datetime
    source: SourceRef

    @model_validator(mode="after")
    def tier_check(self):
        # Only Tier 1/2 sources can produce verified facts. The evidence snippet
        # rule (number must appear in its snippet) is enforced in verification.py.
        if self.label == Label.VERIFIED_FACT and self.source.tier in (SourceTier.INDUSTRY, SourceTier.UNRELIABLE):
            raise ValueError("Tier 3/4 sources cannot produce verified facts")
        return self


class Asset(BaseModel):
    symbol: str
    name: str
    asset_class: AssetClass
    exchange: str
    currency: str
    country: str = "unknown"
    sector: str = "unknown"
    theme: Optional[str] = None
    accessibility: Accessibility = Accessibility.PUBLIC
    isa_eligible: Optional[bool] = None
    min_investment: Optional[float] = None
    on_fca_warning_list: bool = False
    penny_stock: bool = False
    red_flags: list[str] = Field(default_factory=list)  # e.g. auditor resignation, restatement


class PriceBar(BaseModel):
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    @model_validator(mode="after")
    def sane(self):
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("prices must be positive")
        if self.high < max(self.open, self.close, self.low) or self.low > min(self.open, self.close, self.high):
            raise ValueError("inconsistent OHLC bar")
        if self.volume < 0:
            raise ValueError("negative volume")
        return self


class PriceSeries(BaseModel):
    symbol: str
    currency: str
    bars: list[PriceBar]
    source: SourceRef
    label: Label = Label.VERIFIED_FACT

    @field_validator("bars")
    @classmethod
    def ordered(cls, bars):
        for a, b in zip(bars, bars[1:]):
            if b.ts <= a.ts:
                raise ValueError("bars must be strictly increasing in time")
        return bars

    @property
    def last(self) -> PriceBar:
        return self.bars[-1]


class Quote(BaseModel):
    symbol: str
    price: float
    bid: Optional[float] = None
    ask: Optional[float] = None
    currency: str
    ts: datetime
    source: SourceRef
    label: Label = Label.VERIFIED_FACT

    @property
    def spread_pct(self) -> Optional[float]:
        if self.bid and self.ask and self.ask >= self.bid > 0:
            return (self.ask - self.bid) / ((self.ask + self.bid) / 2) * 100
        return None


class Fundamentals(BaseModel):
    """Company fundamentals. Each field is a DataPoint so provenance is kept.
    Missing fields stay None and are penalised by the scorer, never guessed."""
    symbol: str
    period_end: datetime
    currency: str
    revenue: list[DataPoint] = Field(default_factory=list)          # oldest -> newest, annual or quarterly
    net_income: list[DataPoint] = Field(default_factory=list)
    free_cash_flow: list[DataPoint] = Field(default_factory=list)
    operating_margin: Optional[DataPoint] = None                     # fraction
    roic: Optional[DataPoint] = None                                 # fraction
    net_debt: Optional[DataPoint] = None
    ebitda: Optional[DataPoint] = None
    shares_outstanding: Optional[DataPoint] = None
    dividend_per_share: Optional[DataPoint] = None
    eps: Optional[DataPoint] = None
    interest_coverage: Optional[DataPoint] = None
    gross_margin_trend: Optional[DataPoint] = None                   # change in pp over 2y
    market_share_trend: Optional[DataPoint] = None
    insider_net_buying: Optional[DataPoint] = None                   # value, + buying / - selling
    # Qualitative judgements must be labelled as such and carry evidence.
    moat_rating: Optional[DataPoint] = None        # 0..1, judgement
    management_rating: Optional[DataPoint] = None  # 0..1, judgement
    industry_growth: Optional[DataPoint] = None    # fraction per year, estimate


class Catalyst(BaseModel):
    description: str
    date: Optional[datetime] = None
    strength: float = Field(ge=0, le=1)   # judged impact
    direction: int = Field(ge=-1, le=1)   # +1 supportive, -1 adverse
    source: SourceRef
    label: Label = Label.VERIFIED_FACT


class Scenario(BaseModel):
    name: str                         # bull / base / bear
    probability: float = Field(ge=0, le=1)
    return_pct: float                 # over the horizon, after costs
    horizon_months: float = Field(gt=0)
    assumptions: list[str]
    evidence: list[str] = Field(default_factory=list)
    label: Label = Label.ASSUMPTION


class ScenarioSet(BaseModel):
    scenarios: list[Scenario]

    @model_validator(mode="after")
    def probabilities_sum_to_one(self):
        total = sum(s.probability for s in self.scenarios)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"scenario probabilities must sum to 100% (got {total*100:.2f}%)")
        names = {s.name for s in self.scenarios}
        if not {"bull", "base", "bear"} <= names:
            raise ValueError("scenario set needs bull, base and bear cases")
        return self

    def get(self, name: str) -> Scenario:
        return next(s for s in self.scenarios if s.name == name)

    @property
    def expected_return_pct(self) -> float:
        return sum(s.probability * s.return_pct for s in self.scenarios)


class RecommendationType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    REDUCE = "REDUCE"
    INCREASE = "INCREASE"
    REBALANCE = "REBALANCE"
    HEDGE = "HEDGE"
    WAIT = "WAIT"
    AVOID = "AVOID"
    NO_ACTION = "NO_ACTION"


class Classification(str, Enum):
    PRIORITY = "priority_research_candidate"   # 85-100
    STRONG = "strong_candidate"                # 75-84
    WATCHLIST = "watchlist"                    # 65-74
    REJECT = "do_not_recommend"                # <65


class FactorScore(BaseModel):
    factor: str
    weight: float
    score: Optional[float]          # 0..100, None when data missing
    explanation: str
    data_complete: bool = True


class ScoreResult(BaseModel):
    strategy: Horizon
    raw_score: float
    missing_data_penalty: float
    final_score: float
    classification: Classification
    factors: list[FactorScore]
    evidence_quality: float          # 0..1
    confidence: str                  # low / medium / high
    risk_overrides: list[str]
    model_version: str
    weights_version: str
    note: str = "An opportunity score ranks research priority. It is NOT a probability of making money."


class TradePlan(BaseModel):
    entry_price: float
    entry_conditions: list[str]
    stop_price: float
    targets: list[float]
    invalidation: list[str]
    holding_period: str
    risk_reward: float
    cost_pct_round_trip: float
    potential_upside_pct: float
    potential_downside_pct: float


class PositionSize(BaseModel):
    units: float
    value: float
    pct_of_portfolio: float
    planned_loss: float
    stressed_loss: float
    binding_constraint: str
    notes: list[str] = Field(default_factory=list)


class RiskDecision(BaseModel):
    approved: bool
    hard_violations: list[str]
    warnings: list[str]
    position: Optional[PositionSize] = None
    stress_results: dict[str, float] = Field(default_factory=dict)
    policy_version: str


class AgentOpinion(BaseModel):
    agent: str
    stance: str                 # support / oppose / neutral / veto
    confidence: float = Field(ge=0, le=1)
    summary: str
    points: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)


class CouncilRecord(BaseModel):
    opinions: list[AgentOpinion]
    disagreements: list[str]
    decision: RecommendationType
    decision_rationale: str
    risk_veto: bool


class OpportunityComparison(BaseModel):
    alternative: str
    expected_return_pct: float
    volatility_pct: float
    risk_adjusted: float        # expected excess return per unit of volatility
    note: str


class Recommendation(BaseModel):
    recommendation_id: str
    asset_name: str
    ticker: str
    exchange: str
    asset_class: AssetClass
    current_price: float
    currency: str
    price_timestamp: datetime
    recommendation_date: datetime
    investment_horizon: Horizon
    holding_period: str
    recommendation_type: RecommendationType
    opportunity_score: float
    classification: Classification
    confidence: str
    evidence_quality: float
    entry_conditions: list[str]
    stop_level: Optional[float] = None       # invalidation / review level used for sizing
    targets: list[float] = Field(default_factory=list)
    suggested_position: Optional[PositionSize]
    bull_scenario: Scenario
    base_scenario: Scenario
    bear_scenario: Scenario
    expected_return_pct: float
    estimated_downside_pct: float
    risk_reward: float
    investment_thesis: str
    catalysts: list[str]
    main_risks: list[str]
    invalidation_conditions: list[str]
    exit_strategy: list[str]
    opportunity_cost: list[OpportunityComparison]
    source_references: list[SourceRef]
    score: ScoreResult
    risk: RiskDecision
    council: CouncilRecord
    data_label: Label                      # SIMULATED if any input was simulated
    last_review_timestamp: datetime
    model_version: str = MODEL_VERSION
    disclaimer: str = ("Research output, not regulated financial advice. No return is guaranteed. "
                       "Scenario returns are model assumptions, not forecasts of certainty.")

    @model_validator(mode="after")
    def critical_fields(self):
        if self.current_price <= 0:
            raise ValueError("current price missing")
        if not self.source_references:
            raise ValueError("a recommendation must cite sources")
        actionable = self.recommendation_type in (RecommendationType.BUY, RecommendationType.INCREASE)
        if actionable:
            if not self.risk.approved:
                raise ValueError("cannot issue BUY/INCREASE when risk engine rejected it")
            if self.suggested_position is None:
                raise ValueError("BUY needs a risk-engine position size")
            if not self.invalidation_conditions or not self.exit_strategy:
                raise ValueError("BUY needs invalidation conditions and an exit strategy")
            if self.data_label == Label.SIMULATED and "SIMULATED" not in self.asset_name:
                raise ValueError("simulated recommendations must be labelled SIMULATED")
        return self


class AlertCategory(str, Enum):
    OPPORTUNITY = "OPPORTUNITY"
    ATTENTION = "ATTENTION"
    RISK = "RISK"


class Alert(BaseModel):
    alert_id: str
    category: AlertCategory
    importance: float = Field(ge=0, le=100)
    title: str
    message: str
    symbol: Optional[str] = None
    created_at: datetime
    recommendation_id: Optional[str] = None
    dedupe_key: str
