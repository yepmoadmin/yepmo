"""Monitoring cycle ("monitor first, then hunt"): fill pending paper orders at
the next available price, check stops/targets/holding periods, close trades,
and raise position and portfolio risk alerts."""
from __future__ import annotations

from datetime import datetime, timedelta

from scout import alerts as al
from scout.costs import one_way_cost
from scout.data.providers import DataUnavailable
from scout.journal.paper import PaperBroker
from scout.models import Asset, Recommendation, RecommendationType
from scout.pipeline import Context


def queue_from_recommendation(ctx: Context, rec: Recommendation, ghost: bool = False) -> None:
    """Record a paper order for the auto-follow (or ghost) account. It fills at
    the first price strictly after the recommendation timestamp."""
    if ctx.journal is None:
        return
    if rec.recommendation_type != RecommendationType.BUY and not ghost:
        return
    months = rec.bull_scenario.horizon_months
    value = rec.suggested_position.value if rec.suggested_position else 0.0
    ctx.journal.append("paper_order", {
        "account": "ghost" if ghost else "auto_follow", "symbol": rec.ticker, "recommendation_id": rec.recommendation_id,
        "decision_ts": rec.recommendation_date.isoformat(), "value": value,
        "stop": rec.stop_level, "target": rec.targets[0] if rec.targets else None, "horizon_days": int(months * 30.4),
        "confidence": _confidence_prob(rec), "score": rec.opportunity_score, "strategy": rec.investment_horizon.value,
        "asset_class": rec.asset_class.value, "asset": {"symbol": rec.ticker, "name": rec.asset_name,
                                                        "asset_class": rec.asset_class.value, "exchange": rec.exchange,
                                                        "currency": rec.currency}}, ref=rec.recommendation_id)


def _confidence_prob(rec: Recommendation) -> float:
    """Stated probability of beating the benchmark, used for calibration: the
    bull-case probability (an empirical base rate for short-term ideas)."""
    return round(rec.bull_scenario.probability, 3)


def run_cycle(ctx: Context, broker: PaperBroker, now: datetime, benchmark_symbol: str | None = None,
              shadow: bool = True) -> dict:
    j = ctx.journal
    filled, closed, out_alerts = [], [], []
    done = {e["payload"]["order_ref"] for e in j.events("paper_fill")}
    for e in j.events("paper_order"):
        if e["ref"] in done:
            continue
        o = e["payload"]
        decision_ts = datetime.fromisoformat(o["decision_ts"])
        bar = _next_bar(ctx, o["symbol"], decision_ts)
        if bar is None:
            continue
        asset = Asset(**{**o["asset"], "asset_class": o["asset"]["asset_class"]})
        costs = ctx.profile.get("costs", {})
        price = bar.open
        if o["account"] == "ghost":
            units = 1.0
        else:
            units = int(o["value"] / price * 1e6) / 1e6
            units = min(units, max(0.0, broker.cash(o["account"]) - 50) / price)
        if units <= 0:
            j.append("paper_fill", {"order_ref": e["ref"], "status": "skipped", "reason": "no paper cash"}, ref=e["ref"], ts=now)
            continue
        cost = one_way_cost(asset, units * price, costs, base_currency=ctx.profile.get("base_currency", "GBP")).total
        bench_entry = None
        if benchmark_symbol:
            bb = _next_bar(ctx, benchmark_symbol, decision_ts)
            bench_entry = bb.open if bb else None
        horizon_end = bar.ts + timedelta(days=o["horizon_days"])
        tid = broker.open(o["account"], o["symbol"], units, price, bar.ts, cost if o["account"] != "ghost" else 0.0,
                          decision_ts=decision_ts, recommendation_id=o["recommendation_id"], horizon_end=horizon_end,
                          stop=o["stop"], target=o["target"], price_source=f"next bar open {bar.ts.isoformat()}",
                          benchmark_symbol=benchmark_symbol, benchmark_entry=bench_entry, confidence=o["confidence"],
                          score=o["score"], strategy=o["strategy"], asset_class=o["asset_class"])
        j.append("paper_fill", {"order_ref": e["ref"], "status": "filled", "trade_id": tid}, ref=e["ref"], ts=now)
        filled.append(tid)
        if shadow and o["account"] == "auto_follow" and benchmark_symbol and bench_entry:
            sh_units = units * price / bench_entry
            if sh_units * bench_entry <= broker.cash("shadow_index"):
                broker.open("shadow_index", benchmark_symbol, sh_units, bench_entry, bar.ts, 0.0, decision_ts=decision_ts,
                            recommendation_id=o["recommendation_id"], horizon_end=horizon_end,
                            price_source="Shadow Index: same cash, same day")
    # triggers
    prices = {}
    for p in broker.open_positions():
        try:
            s = ctx.data.history(p.symbol)
            prices[p.symbol] = (s.last.close, s.last.ts)
        except DataUnavailable:
            pass
    for tid, reason in broker.check_triggers(prices, now):
        pos = next(p for p in broker.open_positions() if p.trade_id == tid)
        px, ts = prices[pos.symbol]
        if pos.stop and "stop" in reason:
            px = min(px, pos.stop)   # assume no better than the stop; gaps can be worse
        if ts.isoformat() <= pos.entry_ts:
            continue
        bench_exit = prices.get(pos.benchmark_symbol, (None,))[0] if pos.benchmark_symbol else None
        if pos.benchmark_symbol and bench_exit is None:
            try:
                bench_exit = ctx.data.history(pos.benchmark_symbol).last.close
            except DataUnavailable:
                bench_exit = None
        cost = 0.0 if pos.account == "ghost" else pos.units * px * 0.001
        closed.append((tid, broker.close(tid, px, ts, cost, reason, benchmark_exit=bench_exit)))
        out_alerts += al.position_alerts(pos.symbol, px, pos.stop, pos.target, now)
    # holdings near exits
    for p in broker.open_positions("auto_follow"):
        if p.symbol in prices:
            out_alerts += al.position_alerts(p.symbol, prices[p.symbol][0], p.stop, p.target, now)
    return {"filled": filled, "closed": closed, "alerts": out_alerts}


def _next_bar(ctx: Context, symbol: str, after: datetime):
    for p in ctx.data.providers:
        if hasattr(p, "next_bar_after") and p.configured():
            return p.next_bar_after(symbol, after)
    try:
        s = ctx.data.history(symbol)
    except DataUnavailable:
        return None
    return next((b for b in s.bars if b.ts > after), None)
