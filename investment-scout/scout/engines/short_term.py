"""Engine A: short-term opportunities (days to months).

Turns a verified price series into technical features, a factor score and a
concrete trade plan (entry, stop, targets, risk/reward after costs). A
technical signal is evidence, not a guarantee."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from scout import indicators as ind
from scout.models import Catalyst, PriceSeries, TradePlan
from scout.quant import metrics as qm
from scout.scoring import FactorInput, linear


@dataclass
class ShortTermAnalysis:
    features: dict
    factors: dict[str, FactorInput]
    plan: TradePlan | None
    signals: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)


def features(series: PriceSeries, benchmark: PriceSeries | None = None) -> dict:
    c = np.array([b.close for b in series.bars])
    h = np.array([b.high for b in series.bars])
    l = np.array([b.low for b in series.bars])
    v = np.array([b.volume for b in series.bars])
    if len(c) < 60:
        raise ValueError("need at least 60 bars for short-term analysis")
    rets = qm.simple_returns(c)
    f = {
        "close": float(c[-1]),
        "ret_1m": float(c[-1] / c[-22] - 1) if len(c) > 22 else None,
        "ret_3m": float(c[-1] / c[-64] - 1) if len(c) > 64 else None,
        "ret_6m": float(c[-1] / c[-127] - 1) if len(c) > 127 else None,
        "sma20": float(ind.sma(c, 20).iloc[-1]),
        "sma50": float(ind.sma(c, 50).iloc[-1]),
        "sma200": float(ind.sma(c, 200).iloc[-1]) if len(c) >= 200 else None,
        "rsi14": float(ind.rsi(c, 14).iloc[-1]),
        "atr14": float(ind.atr(h, l, c, 14).iloc[-1]),
        "vol_annual": qm.volatility(rets[-63:]) if len(rets) >= 63 else qm.volatility(rets),
        "avg_daily_value": float(np.mean(c[-20:] * v[-20:])),
        "vwap20": float(ind.vwap(h, l, c, v, window=20).iloc[-1]),
        "structure": ind.market_structure(c),
    }
    m = ind.macd(c)
    f["macd_hist"] = float(m["hist"].iloc[-1])
    f["macd_hist_prev"] = float(m["hist"].iloc[-2])
    bb = ind.bollinger(c)
    f["bb_pct_b"] = float(bb["pct_b"].iloc[-1])
    f["bb_bandwidth"] = float(bb["bandwidth"].iloc[-1])
    f["bb_bandwidth_median"] = float(bb["bandwidth"].iloc[-120:].median())
    f.update({k: v for k, v in ind.breakout(c, h, v).items()})
    lv = ind.support_resistance(h, l, c)
    f["support"] = lv.support[:3]
    f["resistance"] = lv.resistance[:3]
    if benchmark is not None and len(benchmark.bars) > 64:
        bc = np.array([b.close for b in benchmark.bars])
        f["rel_strength_3m"] = ind.relative_strength(c, bc, 63)
    else:
        f["rel_strength_3m"] = None
    return f


def build_plan(f: dict, cost_pct_round_trip: float, horizon: str = "2-8 weeks") -> TradePlan | None:
    """Long-only plan. Stop = below nearest support or 2 ATR, whichever is tighter
    but at least 1 ATR away. Targets = nearest resistance and a 2.5R / 4R ladder."""
    price, atr = f["close"], f["atr14"]
    if not atr or atr <= 0:
        return None
    supports = [s for s in f["support"] if s < price - 0.5 * atr]
    stop_atr = price - 2 * atr
    stop = max(stop_atr, supports[0] - 0.25 * atr) if supports else stop_atr
    stop = min(stop, price - atr)
    risk = price - stop
    res = [r for r in f["resistance"] if r > price + atr]
    t1 = res[0] if res else price + 2.5 * risk
    t1 = max(t1, price + 2.2 * risk)   # first target at least 2.2R so R:R survives costs
    t2 = max(price + 4 * risk, t1 + risk)
    cost = price * cost_pct_round_trip / 100
    rr = (t1 - price - cost) / (risk + cost)
    entry_conditions = [f"Buy at or below {price * 1.01:.2f} (1% above last close {price:.2f})"]
    if f.get("breakout") and not f.get("volume_confirmed"):
        entry_conditions.append("Wait for a close above the breakout level on above-average volume")
    if f["rsi14"] > 70:
        entry_conditions.append("RSI overbought: prefer entry on a pull-back towards the 20-day average "
                                f"({f['sma20']:.2f})")
    return TradePlan(
        entry_price=round(price, 4), entry_conditions=entry_conditions, stop_price=round(stop, 4),
        targets=[round(t1, 4), round(t2, 4)],
        invalidation=[f"Daily close below {stop:.2f}", "Close back below the 50-day average "
                      f"({f['sma50']:.2f}) within the first week", "Adverse news on the catalyst"],
        holding_period=horizon, risk_reward=round(rr, 2), cost_pct_round_trip=round(cost_pct_round_trip, 3),
        potential_upside_pct=round((t1 / price - 1) * 100 - cost_pct_round_trip, 2),
        potential_downside_pct=round((stop / price - 1) * 100 - cost_pct_round_trip, 2))


def analyse(series: PriceSeries, cost_pct_round_trip: float, catalysts: list[Catalyst] | None = None,
            benchmark: PriceSeries | None = None, market_regime: str | None = None,
            min_adv: float = 500_000) -> ShortTermAnalysis:
    f = features(series, benchmark)
    signals, concerns = [], []
    # Momentum & price action: 3m and 6m returns and relative strength
    mom_parts = []
    if f["ret_3m"] is not None:
        mom_parts.append(linear(f["ret_3m"], -0.10, 0.25))
    if f["ret_6m"] is not None:
        mom_parts.append(linear(f["ret_6m"], -0.10, 0.40))
    if f["rel_strength_3m"] is not None:
        mom_parts.append(linear(f["rel_strength_3m"], -0.10, 0.15))
    mom = float(np.mean(mom_parts)) if mom_parts else None
    if f["ret_3m"] and f["ret_3m"] > 0.4:
        concerns.append(f"already up {f['ret_3m']*100:.0f}% in 3 months: risk of chasing")
        mom = min(mom, 70) if mom is not None else None
    # Technical setup
    tech = 50.0
    trend_ok = f["sma200"] is None or f["close"] > f["sma200"]
    if f["close"] > f["sma50"] > (f["sma200"] or 0):
        tech += 15
        signals.append("price above rising 50/200-day averages")
    if not trend_ok:
        tech -= 20
        concerns.append("below 200-day average (long-term downtrend)")
    if f["macd_hist"] > 0 and f["macd_hist"] > f["macd_hist_prev"]:
        tech += 10
        signals.append("MACD histogram positive and rising")
    if 45 <= f["rsi14"] <= 68:
        tech += 10
    elif f["rsi14"] > 75:
        tech -= 15
        concerns.append(f"RSI {f['rsi14']:.0f}: overbought")
    elif f["rsi14"] < 30:
        concerns.append(f"RSI {f['rsi14']:.0f}: oversold (falling-knife risk)")
    if f.get("breakout") and f.get("volume_confirmed"):
        tech += 15
        signals.append("breakout above prior 55-day high on strong volume")
    if f.get("breakdown"):
        tech -= 25
        concerns.append("breakdown below prior 55-day low")
    if f["bb_bandwidth"] < 0.7 * f["bb_bandwidth_median"]:
        signals.append("volatility squeeze (narrow Bollinger Bands)")
        tech += 5
    if f["structure"] == "uptrend":
        tech += 5
    elif f["structure"] == "downtrend":
        tech -= 10
    if f["close"] > f["vwap20"]:
        tech += 5
    tech = max(0, min(100, tech))
    # Liquidity
    liq = linear(np.log10(max(f["avg_daily_value"], 1)), np.log10(min_adv), np.log10(min_adv * 100))
    # Catalysts
    if catalysts:
        net = sum(c.strength * c.direction for c in catalysts)
        cat = linear(net, -1.0, 1.0)
        cat_expl = "; ".join(c.description for c in catalysts)
    else:
        cat, cat_expl = None, "no verified catalyst supplied"
    plan = build_plan(f, cost_pct_round_trip) if trend_ok or f.get("breakout") else None
    rr = linear(plan.risk_reward, 1.0, 3.5) if plan else None
    if plan is None:
        concerns.append("no valid long setup (downtrend without breakout)")
    regime_score = {"risk_on": 80.0, "neutral": 55.0, "risk_off": 25.0}.get(market_regime or "", None)
    factors = {
        "momentum": FactorInput(mom, f"3m {f['ret_3m']*100 if f['ret_3m'] is not None else float('nan'):.1f}%, "
                                     f"6m {f['ret_6m']*100 if f['ret_6m'] is not None else float('nan'):.1f}%, "
                                     f"rel. strength {f['rel_strength_3m'] if f['rel_strength_3m'] is not None else 'n/a'}"),
        "catalyst": FactorInput(cat, cat_expl),
        "risk_reward": FactorInput(rr, f"risk/reward to first target after costs: {plan.risk_reward if plan else 'n/a'}"),
        "liquidity": FactorInput(liq, f"20-day average traded value {f['avg_daily_value']:,.0f}"),
        "technical_setup": FactorInput(tech, "; ".join(signals) or "no strong technical signal"),
        "market_conditions": FactorInput(regime_score, f"market regime: {market_regime or 'unknown'}"),
    }
    return ShortTermAnalysis(f, factors, plan, signals, concerns)
