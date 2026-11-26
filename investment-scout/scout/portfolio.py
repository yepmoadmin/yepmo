"""Portfolio ledger: transactions -> positions, average cost (UK pooled cost),
realised/unrealised P&L, dividends, cash, allocations and benchmark comparison.

Holdings are entered manually (or later imported from a broker export). Only
investment data is stored: no personal details are needed or kept."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from pydantic import BaseModel

from scout.models import Asset


class TxType(str, Enum):
    DEPOSIT = "deposit"
    WITHDRAW = "withdraw"
    BUY = "buy"
    SELL = "sell"
    DIVIDEND = "dividend"
    FEE = "fee"


class Transaction(BaseModel):
    ts: datetime
    type: TxType
    symbol: str | None = None
    units: float = 0.0
    price: float = 0.0          # in asset currency
    fx_to_base: float = 1.0     # base currency per 1 unit of asset currency at trade time
    amount: float = 0.0         # base currency, for cash-only transactions and dividends
    fees: float = 0.0           # base currency, includes stamp duty / FX fees
    note: str = ""


@dataclass
class Position:
    symbol: str
    units: float = 0.0
    cost_base: float = 0.0        # total pooled cost in base currency (incl. buy fees)
    realised_pnl: float = 0.0
    dividends: float = 0.0

    @property
    def avg_cost_base(self) -> float:
        return self.cost_base / self.units if self.units else 0.0


@dataclass
class PositionValuation:
    symbol: str
    units: float
    avg_cost_base: float
    price: float
    value_base: float
    unrealised_pnl: float
    unrealised_pct: float
    weight_pct: float
    asset_class: str
    sector: str
    country: str
    currency: str
    theme: str | None


@dataclass
class PortfolioValuation:
    base_currency: str
    cash: float
    invested_value: float
    total_value: float
    realised_pnl: float
    unrealised_pnl: float
    dividends: float
    fees_paid: float
    net_contributions: float
    positions: list[PositionValuation]
    allocation: dict[str, dict[str, float]] = field(default_factory=dict)
    missing_prices: list[str] = field(default_factory=list)

    @property
    def total_return_pct(self) -> float:
        return (self.total_value / self.net_contributions - 1) * 100 if self.net_contributions > 0 else 0.0


class Portfolio:
    def __init__(self, base_currency: str = "GBP"):
        self.base_currency = base_currency
        self.transactions: list[Transaction] = []
        self.assets: dict[str, Asset] = {}

    def register_asset(self, asset: Asset):
        self.assets[asset.symbol] = asset

    def add(self, tx: Transaction):
        if tx.type in (TxType.BUY, TxType.SELL):
            if not tx.symbol or tx.units <= 0 or tx.price <= 0:
                raise ValueError("buy/sell needs symbol, positive units and price")
        if tx.type == TxType.SELL:
            pos = self.positions().get(tx.symbol)
            if not pos or pos.units + 1e-9 < tx.units:
                raise ValueError(f"cannot sell {tx.units} {tx.symbol}: not enough units held (no short selling)")
        if tx.type == TxType.BUY:
            cost = tx.units * tx.price * tx.fx_to_base + tx.fees
            if cost > self.cash() + 1e-9:
                raise ValueError(f"insufficient cash: need {cost:.2f}, have {self.cash():.2f}")
        if tx.type == TxType.WITHDRAW and tx.amount > self.cash() + 1e-9:
            raise ValueError("cannot withdraw more than cash balance")
        self.transactions.append(tx)
        self.transactions.sort(key=lambda t: t.ts)

    def _replay(self):
        cash, fees_paid, contributions = 0.0, 0.0, 0.0
        pos: dict[str, Position] = {}
        for t in self.transactions:
            if t.type == TxType.DEPOSIT:
                cash += t.amount
                contributions += t.amount
            elif t.type == TxType.WITHDRAW:
                cash -= t.amount
                contributions -= t.amount
            elif t.type == TxType.FEE:
                cash -= t.amount
                fees_paid += t.amount
            elif t.type == TxType.DIVIDEND:
                cash += t.amount
                pos.setdefault(t.symbol, Position(t.symbol)).dividends += t.amount
            elif t.type == TxType.BUY:
                p = pos.setdefault(t.symbol, Position(t.symbol))
                gross = t.units * t.price * t.fx_to_base
                p.units += t.units
                p.cost_base += gross + t.fees
                cash -= gross + t.fees
                fees_paid += t.fees
            elif t.type == TxType.SELL:
                p = pos[t.symbol]
                proceeds = t.units * t.price * t.fx_to_base - t.fees
                cost_removed = p.avg_cost_base * t.units
                p.realised_pnl += proceeds - cost_removed
                p.cost_base -= cost_removed
                p.units -= t.units
                if abs(p.units) < 1e-12:
                    p.units, p.cost_base = 0.0, 0.0
                cash += proceeds
                fees_paid += t.fees
        return cash, fees_paid, contributions, pos

    def cash(self) -> float:
        return self._replay()[0]

    def positions(self) -> dict[str, Position]:
        return self._replay()[3]

    def value(self, prices: dict[str, float], fx_to_base: dict[str, float] | None = None) -> PortfolioValuation:
        """prices: symbol -> latest price in asset currency; fx: currency -> base per unit."""
        fx_to_base = fx_to_base or {}
        cash, fees_paid, contrib, pos = self._replay()
        vals, missing = [], []
        invested = 0.0
        for sym, p in pos.items():
            if p.units <= 0:
                continue
            asset = self.assets.get(sym)
            ccy = asset.currency if asset else self.base_currency
            if sym not in prices:
                missing.append(sym)
                continue
            fx = 1.0 if ccy == self.base_currency else fx_to_base.get(ccy)
            if fx is None:
                missing.append(f"{sym} (no {ccy} FX rate)")
                continue
            v = p.units * prices[sym] * fx
            invested += v
            vals.append(PositionValuation(sym, p.units, p.avg_cost_base, prices[sym], v, v - p.cost_base,
                                          (v / p.cost_base - 1) * 100 if p.cost_base else 0.0, 0.0,
                                          asset.asset_class.value if asset else "unknown",
                                          asset.sector if asset else "unknown", asset.country if asset else "unknown",
                                          ccy, asset.theme if asset else None))
        total = cash + invested
        for v in vals:
            v.weight_pct = v.value_base / total * 100 if total else 0.0
        alloc: dict[str, dict[str, float]] = {}
        for dim in ("asset_class", "sector", "country", "currency", "theme"):
            d: dict[str, float] = defaultdict(float)
            for v in vals:
                d[getattr(v, dim) or "none"] += v.weight_pct
            d["cash"] += cash / total * 100 if total else 0.0
            alloc[dim] = dict(d)
        return PortfolioValuation(self.base_currency, cash, invested, total,
                                  sum(p.realised_pnl for p in pos.values()),
                                  sum(v.unrealised_pnl for v in vals), sum(p.dividends for p in pos.values()),
                                  fees_paid, contrib, vals, alloc, missing)


def benchmark_comparison(portfolio_return_pct: float, benchmark_return_pct: float, neutral_band: float = 2.0) -> dict:
    diff = portfolio_return_pct - benchmark_return_pct
    verdict = "neutral" if abs(diff) <= neutral_band else ("ahead" if diff > 0 else "behind")
    return {"portfolio_pct": round(portfolio_return_pct, 2), "benchmark_pct": round(benchmark_return_pct, 2),
            "difference_pct": round(diff, 2), "verdict": verdict}
