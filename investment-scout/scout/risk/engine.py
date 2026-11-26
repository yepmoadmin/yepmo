"""Independent risk engine. It can reject any idea regardless of its score, and
no agent or LLM output can override it. All limits come from the risk policy
file; the engine only reads them."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from scout.config import load_toml
from scout.models import SPECULATIVE_CLASSES, Asset, AssetClass, PositionSize, RiskDecision
from scout.portfolio import PortfolioValuation

# Stress scenarios: instantaneous shocks by asset class (fractions). Based on
# the rough magnitude of historical episodes; they are illustrative, not forecasts.
STRESS_SCENARIOS: dict[str, dict[str, float]] = {
    "equity_crash_2008": {"equity": -0.45, "etf": -0.40, "index_fund": -0.40, "reit": -0.55, "corporate_bond": -0.15,
                           "government_bond": 0.08, "precious_metal": 0.05, "commodity": -0.35, "crypto": -0.70,
                           "fx": -0.05, "private_equity": -0.40, "venture": -0.60, "option": -0.90, "other": -0.30},
    "covid_gap_2020": {"equity": -0.34, "etf": -0.32, "index_fund": -0.32, "reit": -0.40, "corporate_bond": -0.12,
                        "government_bond": 0.03, "precious_metal": -0.03, "commodity": -0.30, "crypto": -0.50,
                        "fx": -0.05, "private_equity": -0.30, "venture": -0.40, "option": -0.90, "other": -0.25},
    "rates_up_2022": {"equity": -0.20, "etf": -0.18, "index_fund": -0.18, "reit": -0.28, "corporate_bond": -0.16,
                       "government_bond": -0.20, "precious_metal": -0.02, "commodity": 0.15, "crypto": -0.65,
                       "fx": 0.0, "private_equity": -0.20, "venture": -0.45, "option": -0.80, "other": -0.15},
    "high_inflation_1970s": {"equity": -0.25, "etf": -0.22, "index_fund": -0.22, "reit": -0.15, "corporate_bond": -0.18,
                              "government_bond": -0.15, "precious_metal": 0.40, "commodity": 0.30, "crypto": -0.40,
                              "fx": 0.0, "private_equity": -0.20, "venture": -0.35, "option": -0.70, "other": -0.10},
    "recession": {"equity": -0.30, "etf": -0.27, "index_fund": -0.27, "reit": -0.30, "corporate_bond": -0.10,
                   "government_bond": 0.10, "precious_metal": 0.08, "commodity": -0.25, "crypto": -0.55,
                   "fx": -0.03, "private_equity": -0.30, "venture": -0.50, "option": -0.85, "other": -0.20},
    "liquidity_crisis": {"equity": -0.25, "etf": -0.25, "index_fund": -0.22, "reit": -0.35, "corporate_bond": -0.20,
                          "government_bond": -0.05, "precious_metal": -0.10, "commodity": -0.20, "crypto": -0.60,
                          "fx": -0.08, "private_equity": -0.35, "venture": -0.60, "option": -0.90, "other": -0.30},
    "tech_selloff_30": {"equity": -0.15, "etf": -0.15, "index_fund": -0.12, "reit": -0.05, "corporate_bond": -0.03,
                         "government_bond": 0.03, "precious_metal": 0.02, "commodity": -0.05, "crypto": -0.40,
                         "fx": 0.0, "private_equity": -0.20, "venture": -0.40, "option": -0.80, "other": -0.10},
}
SECTOR_STRESS_OVERRIDES = {"tech_selloff_30": {"technology": -0.30, "semiconductors": -0.35}}


class RiskPolicy:
    def __init__(self, data: dict):
        self.data = data
        self.version = data.get("version", "unversioned")

    @classmethod
    def load(cls, path) -> "RiskPolicy":
        return cls(load_toml(path))

    def __getitem__(self, k):
        return self.data[k]


@dataclass
class CandidateRisk:
    asset: Asset
    entry_price: float              # in base currency per unit
    stop_price: float               # invalidation level, base currency
    annual_volatility: float        # fraction
    avg_daily_value: float | None   # base currency traded per day
    spread_pct: float | None
    correlations: dict[str, float]  # symbol -> correlation with existing holdings


def position_size(c: CandidateRisk, val: PortfolioValuation, policy: RiskPolicy, max_loss_override: float | None = None) -> PositionSize:
    """Size = min over all constraints. Planned loss is inflated for gaps/slippage
    because a stop-loss order does not guarantee the exit price."""
    p = policy["position"]
    total = val.total_value
    notes = []
    if c.entry_price <= 0 or c.stop_price <= 0 or c.stop_price >= c.entry_price:
        raise ValueError("long position needs 0 < stop < entry")
    risk_per_unit = (c.entry_price - c.stop_price) * p["gap_slippage_multiplier"]
    max_loss = max_loss_override if max_loss_override is not None else total * p["max_risk_per_trade_pct"] / 100
    limits: dict[str, float] = {"risk_budget": max_loss / risk_per_unit * c.entry_price}
    cap_pct = p["max_position_pct_speculative"] if c.asset.asset_class in SPECULATIVE_CLASSES else p["max_position_pct"]
    limits["max_position_pct"] = total * cap_pct / 100
    reserve = total * p["min_cash_reserve_pct"] / 100
    limits["available_cash"] = max(0.0, val.cash - reserve)
    vol_cfg = policy["volatility"]
    if c.annual_volatility > vol_cfg["high_volatility_pct"] / 100:
        scale = (vol_cfg["high_volatility_pct"] / 100) / c.annual_volatility
        limits["volatility_scaling"] = limits["max_position_pct"] * scale
        notes.append(f"size scaled by {scale:.2f} for high volatility")
    if c.avg_daily_value:
        limits["liquidity_adv"] = c.avg_daily_value * p["max_adv_participation_pct"] / 100
    # Existing exposure: remaining headroom in the asset class
    ac_cap = policy["exposure"]["max_asset_class_pct"].get(c.asset.asset_class.value, 5.0)
    used = val.allocation.get("asset_class", {}).get(c.asset.asset_class.value, 0.0)
    limits["asset_class_headroom"] = max(0.0, total * (ac_cap - used) / 100)
    sec_used = val.allocation.get("sector", {}).get(c.asset.sector, 0.0)
    if c.asset.asset_class not in (AssetClass.INDEX_FUND, AssetClass.GOVERNMENT_BOND):
        limits["sector_headroom"] = max(0.0, total * (policy["exposure"]["max_sector_pct"] - sec_used) / 100)
    # Correlation: halve the size if highly correlated with an existing holding
    max_corr = max(c.correlations.values(), default=0.0)
    if max_corr > policy["exposure"]["max_pair_correlation"]:
        limits["correlation_halving"] = min(limits.values()) / 2
        notes.append(f"halved: correlation {max_corr:.2f} with an existing holding")
    binding = min(limits, key=limits.get)
    value = max(0.0, limits[binding])
    units = math.floor(value / c.entry_price * 1e6) / 1e6
    value = units * c.entry_price
    planned = units * (c.entry_price - c.stop_price)
    return PositionSize(units=units, value=round(value, 2), pct_of_portfolio=round(value / total * 100, 3) if total else 0,
                        planned_loss=round(planned, 2), stressed_loss=round(units * risk_per_unit, 2),
                        binding_constraint=binding, notes=notes)


def stress_test(val: PortfolioValuation, extra: tuple[Asset, float] | None = None) -> dict[str, float]:
    """Portfolio % loss under each scenario. `extra` adds a candidate (asset, value)."""
    out = {}
    total = val.total_value
    for name, shocks in STRESS_SCENARIOS.items():
        pnl = 0.0
        items = [(v.asset_class, v.sector, v.value_base) for v in val.positions]
        if extra:
            items.append((extra[0].asset_class.value, extra[0].sector, extra[1]))
        for ac, sector, value in items:
            shock = SECTOR_STRESS_OVERRIDES.get(name, {}).get(sector.lower(), shocks.get(ac, -0.3))
            pnl += value * shock
        out[name] = round(pnl / total * 100, 2) if total else 0.0
    return out


def assess(c: CandidateRisk, val: PortfolioValuation, policy: RiskPolicy, *, current_drawdown_pct: float = 0.0,
           emergency_halt: bool = False) -> RiskDecision:
    hard, warn = [], []
    if emergency_halt:
        hard.append("emergency trading restriction is active")
    dd = policy["drawdown"]
    if current_drawdown_pct >= dd["portfolio_drawdown_halt_pct"]:
        hard.append(f"portfolio drawdown {current_drawdown_pct:.1f}% >= halt level {dd['portfolio_drawdown_halt_pct']}%: no new buys")
    elif current_drawdown_pct >= dd["portfolio_drawdown_warning_pct"]:
        warn.append(f"portfolio drawdown {current_drawdown_pct:.1f}% above warning level")
    vol_max = policy["volatility"]["max_annual_volatility_pct"] / 100
    if c.annual_volatility > vol_max:
        hard.append(f"volatility {c.annual_volatility*100:.0f}% exceeds limit {vol_max*100:.0f}%")
    liq = policy["liquidity"]
    if c.avg_daily_value is None:
        warn.append("liquidity unknown (no volume data)")
    elif c.avg_daily_value < liq["min_avg_daily_value_gbp"]:
        hard.append(f"average daily traded value {c.avg_daily_value:,.0f} below minimum {liq['min_avg_daily_value_gbp']:,.0f}")
    if c.spread_pct is not None and c.spread_pct > liq["max_spread_pct"]:
        hard.append(f"bid/ask spread {c.spread_pct:.2f}% exceeds {liq['max_spread_pct']}%")
    if c.asset.asset_class.value not in policy["exposure"]["max_asset_class_pct"]:
        hard.append(f"no exposure limit defined for {c.asset.asset_class.value}")
    lev = policy["leverage"]
    if c.asset.asset_class == AssetClass.OPTION and not lev["allow_naked_options"]:
        warn.append("options: only defined-risk structures permitted")

    try:
        size = position_size(c, val, policy)
    except ValueError as e:
        hard.append(str(e))
        size = None
    if size is not None:
        if size.units <= 0:
            hard.append(f"no capacity for a position (binding constraint: {size.binding_constraint})")
        exp = policy["exposure"]
        new_total = val.total_value
        cur_country = val.allocation.get("country", {}).get(c.asset.country, 0.0)
        if c.asset.asset_class not in (AssetClass.INDEX_FUND,) and cur_country + size.value / new_total * 100 > exp["max_country_pct"]:
            warn.append(f"country exposure to {c.asset.country} would exceed {exp['max_country_pct']}%")
        if c.asset.theme:
            cur_theme = val.allocation.get("theme", {}).get(c.asset.theme, 0.0)
            if cur_theme + size.value / new_total * 100 > exp["max_theme_pct"]:
                hard.append(f"theme exposure to '{c.asset.theme}' would exceed {exp['max_theme_pct']}%")
        cur_ccy = val.allocation.get("currency", {}).get(c.asset.currency, 0.0)
        if c.asset.currency != val.base_currency and cur_ccy + size.value / new_total * 100 > exp["max_currency_pct_non_base"]:
            warn.append(f"{c.asset.currency} exposure would exceed {exp['max_currency_pct_non_base']}%")
        clustered = sum(v.weight_pct for v in val.positions if c.correlations.get(v.symbol, 0) > exp["max_pair_correlation"])
        if clustered + size.pct_of_portfolio > exp["max_correlated_cluster_pct"]:
            hard.append(f"correlated cluster would reach {clustered + size.pct_of_portfolio:.1f}% (> {exp['max_correlated_cluster_pct']}%)")
    stress = stress_test(val, (c.asset, size.value if size else 0.0))
    worst = min(stress.values()) if stress else 0.0
    if -worst > policy["stress"]["max_stress_loss_pct"]:
        hard.append(f"worst stress scenario loss {-worst:.1f}% exceeds {policy['stress']['max_stress_loss_pct']}%")
    return RiskDecision(approved=not hard, hard_violations=hard, warnings=warn + (size.notes if size else []),
                        position=size if not hard else None, stress_results=stress, policy_version=policy.version)


def realised_slippage_loss(entry: float, stop: float, gap_open: float) -> float:
    """Loss per unit when price gaps through the stop: fill at the gap open, not the stop."""
    fill = min(stop, gap_open)
    return entry - fill


def portfolio_var(weights, cov, value: float, confidence: float = 0.95, horizon_days: int = 1) -> float:
    from scipy.stats import norm
    w = np.asarray(weights, float)
    sd = math.sqrt(float(w @ np.asarray(cov, float) @ w)) * math.sqrt(horizon_days / 252)
    return float(value * norm.ppf(confidence) * sd)
