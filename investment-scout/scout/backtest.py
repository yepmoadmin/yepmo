"""Walk-forward backtest of the short-term engine.

Point-in-time: on each decision day t only bars[0..t] are visible; orders fill
at the NEXT bar's open (never the signal bar's close). Stops that are gapped
through fill at the open, not the stop. Costs are charged on every trade and
results are compared with buy-and-hold of a benchmark over the same dates.

Survivorship bias warning: backtesting only assets that still exist today
overstates results. Include delisted assets where your data allows."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from scout.engines import short_term
from scout.models import PriceSeries
from scout.scoring import Horizon, score


@dataclass
class BacktestTrade:
    entry_idx: int
    exit_idx: int
    entry: float
    exit: float
    return_pct: float
    reason: str


@dataclass
class BacktestResult:
    trades: list[BacktestTrade]
    total_return_pct: float
    benchmark_return_pct: float
    hit_rate: float | None
    max_drawdown_pct: float
    exposure_pct: float
    notes: list[str] = field(default_factory=list)


def run(series: PriceSeries, benchmark: PriceSeries | None = None, cost_pct_round_trip: float = 0.3,
        min_score: float = 65.0, warmup: int = 210, max_hold: int = 40, step: int = 1,
        evidence_quality: float = 0.75) -> BacktestResult:
    bars = series.bars
    n = len(bars)
    if n < warmup + 20:
        raise ValueError("not enough history for a backtest")
    equity, trades, in_pos_days = 1.0, [], 0
    curve = [1.0]
    i = warmup
    half_cost = cost_pct_round_trip / 2 / 100
    while i < n - 1:
        view = PriceSeries(symbol=series.symbol, currency=series.currency, bars=bars[: i + 1], source=series.source,
                           label=series.label)
        bview = None
        if benchmark is not None:
            bb = [b for b in benchmark.bars if b.ts <= bars[i].ts]
            if len(bb) > 70:
                bview = PriceSeries(symbol=benchmark.symbol, currency=benchmark.currency, bars=bb, source=benchmark.source)
        a = short_term.analyse(view, cost_pct_round_trip, None, bview, None)
        s = score(Horizon.SHORT, a.factors, evidence_quality)
        # catalyst & market factors are unknown in a pure price backtest; renormalise so they don't block every trade
        tradeable = a.plan is not None and (s.raw_score / (1 - 0.30)) >= min_score
        if not tradeable:
            i += step
            curve.append(equity)
            continue
        entry_idx = i + 1
        entry = bars[entry_idx].open * (1 + half_cost)
        stop, target = a.plan.stop_price, a.plan.targets[0]
        exit_idx, exit_px, reason = None, None, None
        for k in range(entry_idx, min(entry_idx + max_hold, n)):
            b = bars[k]
            if b.open <= stop:
                exit_idx, exit_px, reason = k, b.open, "gap through stop"
                break
            if b.low <= stop:
                exit_idx, exit_px, reason = k, stop, "stop"
                break
            if b.high >= target:
                exit_idx, exit_px, reason = k, max(target, b.open), "target"
                break
        if exit_idx is None:
            exit_idx = min(entry_idx + max_hold, n) - 1
            exit_px, reason = bars[exit_idx].close, "time exit"
        exit_px *= (1 - half_cost)
        r = exit_px / entry - 1
        equity *= 1 + r
        trades.append(BacktestTrade(entry_idx, exit_idx, entry, exit_px, r * 100, reason))
        in_pos_days += exit_idx - entry_idx + 1
        curve.extend([equity] * (exit_idx - i))
        i = exit_idx + 1
    curve = np.array(curve)
    peak = np.maximum.accumulate(curve)
    bench_ret = 0.0
    if benchmark is not None:
        bb = [b for b in benchmark.bars if bars[warmup].ts <= b.ts <= bars[-1].ts]
        if len(bb) >= 2:
            bench_ret = (bb[-1].close / bb[0].close - 1) * 100
    else:
        bench_ret = (bars[-1].close / bars[warmup].close - 1) * 100
    wins = [t for t in trades if t.return_pct > 0]
    notes = ["Point-in-time, next-bar-open fills, costs included.",
             "Price-only backtest: catalyst and market-regime factors are excluded.",
             "Good historical results do not make a strategy production-ready."]
    if len(trades) < 30:
        notes.append(f"Only {len(trades)} trades: too few to judge.")
    return BacktestResult(trades, (equity - 1) * 100, bench_ret, len(wins) / len(trades) if trades else None,
                          float((curve / peak - 1).min() * 100), in_pos_days / (n - warmup) * 100, notes)
