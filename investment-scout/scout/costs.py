"""Transaction cost model (UK investor defaults). All percentages are of trade value."""
from __future__ import annotations

from dataclasses import dataclass

from scout.models import Asset, AssetClass

STAMP_DUTY_CLASSES = {AssetClass.EQUITY, AssetClass.REIT}   # UK-listed shares; not ETFs/funds


@dataclass
class CostBreakdown:
    commission: float
    spread: float
    slippage: float
    stamp_duty: float
    fx: float

    @property
    def total(self) -> float:
        return self.commission + self.spread + self.slippage + self.stamp_duty + self.fx


def one_way_cost(asset: Asset, value: float, costs: dict, spread_pct: float | None = None, buy: bool = True,
                 base_currency: str = "GBP", slippage_pct: float | None = None) -> CostBreakdown:
    """Cost in base currency of one trade. Spread: half the quoted spread is paid each way.
    Unknown spreads use conservative class defaults."""
    default_spread = {AssetClass.EQUITY: 0.20, AssetClass.ETF: 0.10, AssetClass.INDEX_FUND: 0.0,
                      AssetClass.CRYPTO: 0.50, AssetClass.FX: 0.05, AssetClass.CORPORATE_BOND: 0.50,
                      AssetClass.GOVERNMENT_BOND: 0.10, AssetClass.REIT: 0.30, AssetClass.PRECIOUS_METAL: 0.30,
                      AssetClass.COMMODITY: 0.30, AssetClass.OPTION: 3.0}.get(asset.asset_class, 1.0)
    sp = (spread_pct if spread_pct is not None else default_spread) / 2 / 100 * value
    slip = (slippage_pct if slippage_pct is not None else 0.05) / 100 * value
    stamp = 0.0
    if buy and asset.asset_class in STAMP_DUTY_CLASSES and asset.exchange == "LSE" and asset.country == "UK":
        stamp = costs.get("uk_stamp_duty_pct", 0.5) / 100 * value
    fx = costs.get("fx_fee_pct", 0.0) / 100 * value if asset.currency != base_currency else 0.0
    return CostBreakdown(costs.get("dealing_fee_gbp", 0.0), sp, slip, stamp, fx)


def round_trip_cost_pct(asset: Asset, costs: dict, spread_pct: float | None = None, value: float = 10_000.0,
                        base_currency: str = "GBP") -> float:
    buy = one_way_cost(asset, value, costs, spread_pct, True, base_currency).total
    sell = one_way_cost(asset, value, costs, spread_pct, False, base_currency).total
    return (buy + sell) / value * 100
