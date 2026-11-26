"""Command-line interface. Mirrors the Investment Scout commands:

  python -m scout.cli scan [--horizon short|long] [--watchlist|--portfolio]
  python -m scout.cli ask SYMBOL [--horizon short|long]
  python -m scout.cli status | scorecard | digest | review | stress-test | lessons | providers
  python -m scout.cli deposit AMOUNT
  python -m scout.cli add-holding SYMBOL UNITS PRICE --class etf --exchange LSE --currency GBP [--sector ..]
  python -m scout.cli sim-buy SYMBOL AMOUNT | sim-sell TRADE_ID
  python -m scout.cli my-call SYMBOL yes|no CONFIDENCE "biggest risk"
  python -m scout.cli add-lesson MISTAKE|SUCCESS "rule" [--asset-class ..] [--horizon ..]
  python -m scout.cli halt "reason" | resume
  python -m scout.cli verify-journal
  python -m scout.cli backtest SYMBOL
  python -m scout.cli demo            # SIMULATED end-to-end replay
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from scout.alerts import AlertManager
from scout.app import build_context, latest_prices, load_universe
from scout.config import Settings
from scout.journal import learning
from scout.journal.paper import PaperBroker
from scout.journal.store import Journal
from scout.models import Asset, AssetClass, Horizon
from scout.portfolio import Transaction, TxType
from scout.risk.engine import stress_test


def _now():
    return datetime.now(timezone.utc)


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


def _header():
    from zoneinfo import ZoneInfo
    print(f"Investment Scout - {datetime.now(ZoneInfo('Europe/London')):%A %d %B %Y %H:%M} UK")
    print("Research only. Not regulated financial advice. No return is guaranteed.\n")


def cmd_scan(a, s: Settings):
    from scout.scanner import portfolio_scan, scan, watchlist_scan
    ctx = build_context(s)
    uni = load_universe(s.profile_path.parent / "universe.toml")
    profile = ctx.profile
    mgr = AlertManager(ctx.journal, profile.get("alert_cap_per_week", 2), tuple(profile.get("quiet_hours", ["22:00", "07:00"])),
                       s.timezone)
    hz = (Horizon(a.horizon),)
    if a.watchlist:
        rep = watchlist_scan(ctx, uni, horizons=hz, alert_manager=mgr)
    elif a.portfolio:
        rep = portfolio_scan(ctx, uni, horizons=hz, alert_manager=mgr)
    else:
        rep = scan(ctx, [x for x, _ in uni], horizons=hz, alert_manager=mgr)
    print(rep.headline())
    for e in rep.evaluations:
        sc = f"{e.score.final_score:.0f}" if e.score else "--"
        print(f"  {e.symbol:8} {e.horizon.value:5} {e.decision.value:9} score {sc:>3}  {'; '.join(e.reasons)[:110]}")
    for al in rep.alerts.get("sent", []):
        print(f"ALERT {al.category.value}: {al.title} - {al.message}")


def cmd_ask(a, s):
    from scout.pipeline import evaluate
    ctx = build_context(s)
    uni = {x.symbol: x for x, _ in load_universe(s.profile_path.parent / "universe.toml")}
    asset = uni.get(a.symbol) or Asset(symbol=a.symbol, name=a.symbol, asset_class=AssetClass(a.asset_class),
                                       exchange=a.exchange, currency=a.currency)
    ev = evaluate(asset, Horizon(a.horizon), ctx)
    print(f"{ev.symbol}: {ev.decision.value}")
    for r in ev.reasons:
        print(f"  - {r}")
    if ev.recommendation:
        _print(ev.recommendation.model_dump(mode="json", exclude={"council": {"opinions"}}))


def cmd_status(a, s):
    ctx = build_context(s)
    val = ctx.portfolio.value(ctx.prices, ctx.fx_to_base)
    _print({"total_value": round(val.total_value, 2), "cash": round(val.cash, 2), "unrealised_pnl": round(val.unrealised_pnl, 2),
            "realised_pnl": round(val.realised_pnl, 2), "missing_prices": val.missing_prices, "allocation": val.allocation,
            "positions": [p.__dict__ for p in val.positions]})


def cmd_scorecard(a, s):
    j = Journal(s.db_path)
    b = PaperBroker(j)
    syms = {p.symbol for p in b.open_positions()}
    ctx = build_context(s, journal=j)
    prices, missing = latest_prices(ctx.data, syms)
    out = {acc: b.mark_to_market(acc, prices) for acc in ("auto_follow", "picks", "shadow_index")}
    closed = b.closed_trades("auto_follow")
    out["closed_trades"] = len(closed)
    out["performance"] = learning.performance(closed)
    out["calibration"] = learning.calibration(closed)
    out["unpriced"] = missing
    _print(out)


def cmd_deposit(a, s):
    j = Journal(s.db_path)
    j.append("portfolio_tx", Transaction(ts=_now(), type=TxType.DEPOSIT, amount=a.amount).model_dump(mode="json"))
    print(f"Recorded deposit of {a.amount:.2f}")


def cmd_add_holding(a, s):
    j = Journal(s.db_path)
    ctx = build_context(s, journal=j)
    asset = Asset(symbol=a.symbol, name=a.name or a.symbol, asset_class=AssetClass(a.asset_class), exchange=a.exchange,
                  currency=a.currency, sector=a.sector, country=a.country, theme=a.theme)
    tx = Transaction(ts=_now(), type=TxType.BUY, symbol=a.symbol, units=a.units, price=a.price, fx_to_base=a.fx, fees=a.fees)
    ctx.portfolio.register_asset(asset)
    ctx.portfolio.add(tx)  # validates cash etc.
    j.append("portfolio_asset", asset.model_dump(mode="json"), ref=a.symbol)
    j.append("portfolio_tx", tx.model_dump(mode="json"), ref=a.symbol)
    print(f"Recorded {a.units} {a.symbol} @ {a.price}")


def cmd_sim_buy(a, s):
    from scout.data.providers import DataUnavailable
    j = Journal(s.db_path)
    ctx = build_context(s, journal=j)
    try:
        series = ctx.data.history(a.symbol)
    except DataUnavailable as e:
        sys.exit(f"Cannot SIM BUY: no verified price ({e})")
    j.append("paper_order", {"account": "picks", "symbol": a.symbol, "recommendation_id": None,
                             "decision_ts": _now().isoformat(), "value": a.amount, "stop": None, "target": None,
                             "horizon_days": 90, "confidence": None, "score": None, "strategy": "investor_pick",
                             "asset_class": "equity", "asset": {"symbol": a.symbol, "name": a.symbol, "asset_class": "equity",
                                                                "exchange": "LSE", "currency": series.currency}},
             ref=f"pick-{a.symbol}-{_now():%Y%m%d%H%M%S}")
    print(f"Queued SIM BUY {a.symbol} {a.amount:.2f}. It fills at the next price after now (no look-ahead).")


def cmd_sim_sell(a, s):
    j = Journal(s.db_path)
    b = PaperBroker(j)
    ctx = build_context(s, journal=j)
    pos = next((p for p in b.open_positions() if p.trade_id == a.trade_id), None)
    if not pos:
        sys.exit("trade not open")
    series = ctx.data.history(pos.symbol)
    _print(b.close(a.trade_id, series.last.close, series.last.ts, 0.0, "investor SIM SELL"))


def cmd_my_call(a, s):
    j = Journal(s.db_path)
    j.append("decision", {"symbol": a.symbol, "buy": a.call == "yes", "confidence": a.confidence, "biggest_risk": a.risk},
             ref=a.symbol)
    print("Logged your call before the system's verdict.")


def cmd_add_lesson(a, s):
    j = Journal(s.db_path)
    scope = {k: v for k, v in {"asset_class": a.asset_class, "horizon": a.horizon, "sector": a.sector}.items() if v}
    j.append("lesson", {"tag": a.tag, "rule": a.rule, "applies_to": scope, "provisional": True})
    print("Lesson recorded (provisional until enough calls support it).")


def cmd_lessons(a, s):
    _print([e["payload"] | {"ts": e["ts"]} for e in Journal(s.db_path).events("lesson")])


def cmd_halt(a, s):
    Journal(s.db_path).append("emergency", {"active": True, "reason": a.reason})
    print("EMERGENCY RESTRICTION ACTIVE: no new BUY recommendations until 'resume'.")


def cmd_resume(a, s):
    Journal(s.db_path).append("emergency", {"active": False, "reason": "resumed by investor"})
    print("Restriction lifted.")


def cmd_verify(a, s):
    ok, msg = Journal(s.db_path).verify_chain()
    print(("OK: " if ok else "TAMPERING DETECTED: ") + msg)
    sys.exit(0 if ok else 1)


def cmd_stress(a, s):
    ctx = build_context(s)
    _print(stress_test(ctx.portfolio.value(ctx.prices, ctx.fx_to_base)))


def cmd_providers(a, s):
    ctx = build_context(s)
    _print({"providers": ctx.data.status(),
            "keys_configured": {k: Settings.has_secret(k) for k in
                                ("ALPHAVANTAGE_API_KEY", "FMP_API_KEY", "FRED_API_KEY", "ANTHROPIC_API_KEY")}})


def cmd_backtest(a, s):
    from scout import backtest
    ctx = build_context(s)
    series = ctx.data.history(a.symbol)
    bench = ctx.data.history(ctx.benchmark_symbol) if ctx.benchmark_symbol else None
    r = backtest.run(series, bench)
    _print({"trades": len(r.trades), "total_return_pct": r.total_return_pct, "benchmark_return_pct": r.benchmark_return_pct,
            "hit_rate": r.hit_rate, "max_drawdown_pct": r.max_drawdown_pct, "exposure_pct": r.exposure_pct, "notes": r.notes})


def cmd_digest(a, s):
    j = Journal(s.db_path)
    from datetime import timedelta
    cutoff = (_now() - timedelta(days=7)).isoformat()
    recs = [e for e in j.events("recommendation") if e["ts"] >= cutoff][-20:]
    _print({"recent_recommendations": [{"id": e["ref"], "ticker": e["payload"]["ticker"],
                                        "type": e["payload"]["recommendation_type"], "score": e["payload"]["opportunity_score"]}
                                       for e in recs],
            "alerts": [e["payload"]["title"] for e in j.events("alert")][-10:],
            "near_misses": [e["ref"] for e in recs if 65 <= e["payload"]["opportunity_score"] < 75],
            "lessons": [e["payload"]["rule"] for e in j.events("lesson")][-3:]})


def cmd_review(a, s):
    j = Journal(s.db_path)
    b = PaperBroker(j)
    closed = b.closed_trades("auto_follow")
    _print({"performance": learning.performance(closed), "by_strategy": learning.breakdown(closed, "strategy"),
            "by_asset_class": learning.breakdown(closed, "asset_class"), "calibration": learning.calibration(closed),
            "decision_journal_entries": len(j.events("decision")),
            "note": "Weight changes need 30+ scored calls and investor approval (see RISK_POLICY.md)."})


def cmd_demo(a, s):
    from scout import demo
    _print(demo.run(journal_path=a.db, steps=a.steps))


def main(argv=None):
    p = argparse.ArgumentParser(prog="scout", description="Investment Scout (research mode)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("scan"); sp.add_argument("--horizon", default="short", choices=["short", "long"])
    sp.add_argument("--watchlist", action="store_true"); sp.add_argument("--portfolio", action="store_true"); sp.set_defaults(f=cmd_scan)
    sp = sub.add_parser("ask"); sp.add_argument("symbol"); sp.add_argument("--horizon", default="short", choices=["short", "long"])
    sp.add_argument("--asset-class", default="equity"); sp.add_argument("--exchange", default="LSE"); sp.add_argument("--currency", default="GBP")
    sp.set_defaults(f=cmd_ask)
    for name, f in (("status", cmd_status), ("scorecard", cmd_scorecard), ("lessons", cmd_lessons), ("resume", cmd_resume),
                    ("verify-journal", cmd_verify), ("stress-test", cmd_stress), ("providers", cmd_providers),
                    ("digest", cmd_digest), ("review", cmd_review)):
        sub.add_parser(name).set_defaults(f=f)
    sp = sub.add_parser("deposit"); sp.add_argument("amount", type=float); sp.set_defaults(f=cmd_deposit)
    sp = sub.add_parser("add-holding"); sp.add_argument("symbol"); sp.add_argument("units", type=float); sp.add_argument("price", type=float)
    sp.add_argument("--class", dest="asset_class", default="equity"); sp.add_argument("--exchange", default="LSE")
    sp.add_argument("--currency", default="GBP"); sp.add_argument("--sector", default="unknown"); sp.add_argument("--country", default="unknown")
    sp.add_argument("--theme"); sp.add_argument("--name"); sp.add_argument("--fx", type=float, default=1.0); sp.add_argument("--fees", type=float, default=0.0)
    sp.set_defaults(f=cmd_add_holding)
    sp = sub.add_parser("sim-buy"); sp.add_argument("symbol"); sp.add_argument("amount", type=float); sp.set_defaults(f=cmd_sim_buy)
    sp = sub.add_parser("sim-sell"); sp.add_argument("trade_id"); sp.set_defaults(f=cmd_sim_sell)
    sp = sub.add_parser("my-call"); sp.add_argument("symbol"); sp.add_argument("call", choices=["yes", "no"])
    sp.add_argument("confidence", type=float); sp.add_argument("risk"); sp.set_defaults(f=cmd_my_call)
    sp = sub.add_parser("add-lesson"); sp.add_argument("tag", choices=["MISTAKE", "SUCCESS"]); sp.add_argument("rule")
    sp.add_argument("--asset-class"); sp.add_argument("--horizon"); sp.add_argument("--sector"); sp.set_defaults(f=cmd_add_lesson)
    sp = sub.add_parser("halt"); sp.add_argument("reason"); sp.set_defaults(f=cmd_halt)
    sp = sub.add_parser("backtest"); sp.add_argument("symbol"); sp.set_defaults(f=cmd_backtest)
    sp = sub.add_parser("demo"); sp.add_argument("--steps", type=int, default=40); sp.add_argument("--db", default=":memory:"); sp.set_defaults(f=cmd_demo)
    a = p.parse_args(argv)
    if a.cmd not in ("demo",):
        _header()
    a.f(a, Settings())


if __name__ == "__main__":
    main()
