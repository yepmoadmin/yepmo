"""Paper-trading simulator on top of the immutable journal.

Accounts:
  auto_follow  - buys every BUY recommendation, sized by the risk engine
  picks        - only trades the investor chooses (SIM BUY / SIM SELL)
  shadow_index - same cash, same day, into the benchmark
  ghost        - near-misses (watchlist scores) tracked with no money

Honesty rules enforced in code: entries use a price timestamped strictly after
the recommendation (no look-ahead), costs are deducted, trades are append-only
and cannot be edited or deleted, and delisted holdings count as total losses.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from scout.journal.store import Journal

ACCOUNTS = ("auto_follow", "picks", "shadow_index", "ghost")


@dataclass
class PaperPosition:
    trade_id: str
    account: str
    symbol: str
    units: float
    entry_price: float
    entry_ts: str
    entry_cost: float
    recommendation_id: str | None
    horizon_end: str | None
    stop: float | None
    target: float | None
    benchmark_symbol: str | None
    benchmark_entry: float | None


class PaperBroker:
    def __init__(self, journal: Journal, starting_balance: float = 10_000.0):
        self.j = journal
        self.start = starting_balance

    # ------------------------------------------------------------- state
    def open_positions(self, account: str | None = None) -> list[PaperPosition]:
        closed = {e["ref"] for e in self.j.events("paper_close")}
        out = []
        for e in self.j.events("paper_open"):
            p = e["payload"]
            if e["ref"] in closed or (account and p["account"] != account):
                continue
            out.append(PaperPosition(e["ref"], p["account"], p["symbol"], p["units"], p["entry_price"], p["entry_ts"],
                                     p["entry_cost"], p.get("recommendation_id"), p.get("horizon_end"), p.get("stop"),
                                     p.get("target"), p.get("benchmark_symbol"), p.get("benchmark_entry")))
        return out

    def cash(self, account: str) -> float:
        if account == "ghost":
            return float("inf")
        cash = self.start
        for e in self.j.events("paper_open"):
            if e["payload"]["account"] == account:
                cash -= e["payload"]["units"] * e["payload"]["entry_price"] + e["payload"]["entry_cost"]
        for e in self.j.events("paper_close"):
            if e["payload"]["account"] == account:
                cash += e["payload"]["proceeds"]
        return cash

    def closed_trades(self, account: str | None = None) -> list[dict]:
        opens = {e["ref"]: e["payload"] for e in self.j.events("paper_open")}
        out = []
        for e in self.j.events("paper_close"):
            p = e["payload"]
            if account and p["account"] != account:
                continue
            o = opens[e["ref"]]
            out.append({**o, **p, "trade_id": e["ref"]})
        return out

    # ------------------------------------------------------------- actions
    def open(self, account: str, symbol: str, units: float, price: float, price_ts: datetime, cost: float,
             *, decision_ts: datetime, recommendation_id: str | None = None, horizon_end: datetime | None = None,
             stop: float | None = None, target: float | None = None, price_source: str = "",
             benchmark_symbol: str | None = None, benchmark_entry: float | None = None, confidence: float | None = None,
             score: float | None = None, strategy: str | None = None, asset_class: str | None = None) -> str:
        if account not in ACCOUNTS:
            raise ValueError(f"unknown account {account}")
        if price_ts <= decision_ts:
            raise ValueError("look-ahead blocked: entry price must be timestamped after the decision")
        if units <= 0 or price <= 0:
            raise ValueError("units and price must be positive")
        if account != "ghost" and units * price + cost > self.cash(account) + 1e-9:
            raise ValueError(f"insufficient paper cash in {account}")
        tid = f"pt-{uuid.uuid4().hex[:12]}"
        self.j.append("paper_open", {"account": account, "symbol": symbol, "units": units, "entry_price": price,
                                     "entry_ts": price_ts.isoformat(), "entry_cost": cost, "price_source": price_source,
                                     "recommendation_id": recommendation_id, "decision_ts": decision_ts.isoformat(),
                                     "horizon_end": horizon_end.isoformat() if horizon_end else None, "stop": stop,
                                     "target": target, "benchmark_symbol": benchmark_symbol,
                                     "benchmark_entry": benchmark_entry, "confidence": confidence, "score": score,
                                     "strategy": strategy, "asset_class": asset_class}, ref=tid)
        return tid

    def close(self, trade_id: str, price: float, price_ts: datetime, cost: float, reason: str,
              benchmark_exit: float | None = None, delisted: bool = False) -> dict:
        pos = next((p for p in self.open_positions() if p.trade_id == trade_id), None)
        if pos is None:
            raise ValueError("trade not open")
        if price_ts.isoformat() <= pos.entry_ts:
            raise ValueError("exit must be after entry")
        if delisted:
            price, reason = 0.0, f"{reason} (delisted/suspended: counted as total loss)"
        proceeds = max(0.0, pos.units * price - cost)
        invested = pos.units * pos.entry_price + pos.entry_cost
        ret = (proceeds / invested - 1) * 100
        bench = None
        if benchmark_exit and pos.benchmark_entry:
            bench = (benchmark_exit / pos.benchmark_entry - 1) * 100
        payload = {"account": pos.account, "exit_price": price, "exit_ts": price_ts.isoformat(), "exit_cost": cost,
                   "proceeds": proceeds, "return_pct": ret, "benchmark_return_pct": bench,
                   "excess_pct": ret - bench if bench is not None else None, "reason": reason}
        self.j.append("paper_close", payload, ref=trade_id)
        return payload

    def check_triggers(self, prices: dict[str, tuple[float, datetime]], now: datetime) -> list[tuple[str, str]]:
        """Return (trade_id, reason) for stops hit, targets hit, or horizons ended. Caller closes them."""
        hits = []
        for p in self.open_positions():
            if p.symbol not in prices:
                continue
            px, _ = prices[p.symbol]
            if p.stop and px <= p.stop:
                hits.append((p.trade_id, "stop/invalidation level reached"))
            elif p.target and px >= p.target:
                hits.append((p.trade_id, "target reached (re-score)"))
            elif p.horizon_end and now.isoformat() >= p.horizon_end:
                hits.append((p.trade_id, "holding period ended"))
        return hits

    def mark_to_market(self, account: str, prices: dict[str, float]) -> dict:
        positions = self.open_positions(account)
        value = sum(p.units * prices.get(p.symbol, p.entry_price) for p in positions)
        missing = [p.symbol for p in positions if p.symbol not in prices]
        cash = self.cash(account) if account != "ghost" else 0.0
        total = cash + value
        return {"account": account, "cash": round(cash, 2), "positions_value": round(value, 2), "total": round(total, 2),
                "return_pct": round((total / self.start - 1) * 100, 2) if account != "ghost" else None,
                "open_trades": len(positions), "unpriced": missing}
