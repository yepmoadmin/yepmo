"""FastAPI service for the dashboard. Single-user, research mode.

Security:
- Binds to localhost by default. If SCOUT_API_TOKEN is set, every state-
  changing request must send it in the X-Scout-Token header; the server
  refuses to start on a non-local address without a token.
- No endpoint can place real trades (none exist), change the risk policy, or
  return secrets. Provider status reports only whether keys are configured.
"""
from __future__ import annotations

import hmac
import os
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from scout.app import build_context, latest_prices, load_universe
from scout.config import ROOT, Settings
from scout.journal import learning
from scout.journal.paper import PaperBroker
from scout.journal.store import Journal
from scout.models import Horizon
from scout.risk.engine import stress_test

app = FastAPI(title="Investment Scout", version="1.0.0", docs_url="/api/docs")
SETTINGS = Settings()
JOURNAL = Journal(SETTINGS.db_path)
DASH = ROOT / "dashboard"


def require_token(x_scout_token: str | None = Header(default=None)):
    expected = os.environ.get("SCOUT_API_TOKEN", "")
    if expected and not (x_scout_token and hmac.compare_digest(x_scout_token, expected)):
        raise HTTPException(status_code=401, detail="missing or invalid X-Scout-Token")


def _ctx():
    return build_context(SETTINGS, journal=JOURNAL)


def _rec_summary(p: dict) -> dict:
    keys = ("recommendation_id", "asset_name", "ticker", "exchange", "asset_class", "current_price", "currency",
            "price_timestamp", "recommendation_date", "investment_horizon", "holding_period", "recommendation_type",
            "opportunity_score", "classification", "confidence", "evidence_quality", "expected_return_pct",
            "estimated_downside_pct", "risk_reward", "investment_thesis", "data_label")
    return {k: p.get(k) for k in keys}


@app.get("/api/health")
def health():
    ok, msg = JOURNAL.verify_chain()
    return {"status": "ok", "mode": SETTINGS.mode, "journal_integrity": msg if ok else f"FAILED: {msg}",
            "time": datetime.now(timezone.utc).isoformat()}


@app.get("/api/overview")
def overview():
    ctx = _ctx()
    val = ctx.portfolio.value(ctx.prices, ctx.fx_to_base)
    recs = [e["payload"] for e in JOURNAL.events("recommendation")]
    latest: dict[str, dict] = {}
    for r in recs:
        latest[(r["ticker"], r["investment_horizon"])] = r
    best = sorted(latest.values(), key=lambda r: -r["opportunity_score"])[:8]
    emergency = (JOURNAL.events("emergency") or [{"payload": {"active": False}}])[-1]["payload"]
    return {
        "portfolio": {"total_value": val.total_value, "cash": val.cash, "unrealised_pnl": val.unrealised_pnl,
                      "realised_pnl": val.realised_pnl, "allocation": val.allocation, "missing_prices": val.missing_prices},
        "best_opportunities": [_rec_summary(r) for r in best],
        "new_buys": [_rec_summary(r) for r in recs[-50:] if r["recommendation_type"] == "BUY"][-5:],
        "alerts": [e["payload"] for e in JOURNAL.events("alert")][-10:][::-1],
        "stress": stress_test(val) if val.positions else {},
        "emergency": emergency,
        "providers": ctx.data.status(),
        "macro": {"cash_rate": ctx.macro.cash_rate_annual_pct, "gilt_yield": ctx.macro.gilt_yield_annual_pct,
                  "regime": ctx.macro.regime},
        "scans": [e["payload"] | {"ts": e["ts"]} for e in JOURNAL.events("scan")][-5:][::-1],
    }


@app.get("/api/recommendations")
def recommendations(horizon: str | None = None, limit: int = 100):
    out = [_rec_summary(e["payload"]) for e in JOURNAL.events("recommendation")]
    if horizon:
        out = [r for r in out if r["investment_horizon"] == horizon]
    return out[-limit:][::-1]


@app.get("/api/recommendations/{rid}")
def recommendation(rid: str):
    ev = JOURNAL.events("recommendation", ref=rid)
    if not ev:
        raise HTTPException(404, "not found")
    return ev[-1]["payload"]


@app.get("/api/alerts")
def alerts():
    return [e["payload"] for e in JOURNAL.events("alert")][::-1]


@app.get("/api/journal")
def journal(kind: str | None = None, limit: int = 200):
    return [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "ref": e["ref"], "hash": e["hash"][:12]}
            for e in JOURNAL.events(kind)][-limit:][::-1]


@app.get("/api/portfolio")
def portfolio():
    ctx = _ctx()
    v = ctx.portfolio.value(ctx.prices, ctx.fx_to_base)
    return {"valuation": {k: getattr(v, k) for k in ("base_currency", "cash", "invested_value", "total_value", "realised_pnl",
                                                      "unrealised_pnl", "dividends", "fees_paid", "net_contributions",
                                                      "missing_prices", "allocation")},
            "positions": [p.__dict__ for p in v.positions]}


@app.get("/api/risk")
def risk():
    ctx = _ctx()
    v = ctx.portfolio.value(ctx.prices, ctx.fx_to_base)
    return {"policy": ctx.policy.data, "stress": stress_test(v) if v.positions else {}, "allocation": v.allocation,
            "emergency": (JOURNAL.events("emergency") or [{"payload": {"active": False}}])[-1]["payload"]}


@app.get("/api/paper")
def paper():
    b = PaperBroker(JOURNAL)
    ctx = _ctx()
    syms = {p.symbol for p in b.open_positions()}
    prices, missing = latest_prices(ctx.data, syms)
    closed = b.closed_trades()
    return {"accounts": {a: b.mark_to_market(a, prices) for a in ("auto_follow", "picks", "shadow_index")},
            "open": [p.__dict__ for p in b.open_positions()], "closed": closed[-100:][::-1], "unpriced": missing}


@app.get("/api/performance")
def performance():
    closed = PaperBroker(JOURNAL).closed_trades("auto_follow")
    return {"performance": learning.performance(closed), "calibration": learning.calibration(closed),
            "by_strategy": learning.breakdown(closed, "strategy"), "by_asset_class": learning.breakdown(closed, "asset_class"),
            "ghost": learning.performance(PaperBroker(JOURNAL).closed_trades("ghost"))}


@app.get("/api/watchlist")
def watchlist():
    return [{"symbol": a.symbol, "name": a.name, "asset_class": a.asset_class.value, "exchange": a.exchange, "watch": w}
            for a, w in load_universe(SETTINGS.profile_path.parent / "universe.toml")]


@app.get("/api/settings")
def settings():
    ctx = _ctx()
    prof = {k: v for k, v in ctx.profile.items() if not k.startswith("_")}
    return {"profile": prof, "risk_policy_version": ctx.policy.version, "providers": ctx.data.status(),
            "keys_configured": {k: Settings.has_secret(k) for k in
                                ("ALPHAVANTAGE_API_KEY", "FMP_API_KEY", "FRED_API_KEY", "ANTHROPIC_API_KEY")},
            "mode": SETTINGS.mode, "simulated_allowed": SETTINGS.allow_simulated}


class ScanRequest(BaseModel):
    horizon: Horizon = Horizon.SHORT
    mode: str = Field(default="user", pattern="^(user|watchlist|portfolio)$")


@app.post("/api/scan", dependencies=[Depends(require_token)])
def run_scan(req: ScanRequest):
    from scout.alerts import AlertManager
    from scout.scanner import portfolio_scan, scan, watchlist_scan
    ctx = _ctx()
    uni = load_universe(SETTINGS.profile_path.parent / "universe.toml")
    mgr = AlertManager(JOURNAL, ctx.profile.get("alert_cap_per_week", 2), tuple(ctx.profile.get("quiet_hours", ["22:00", "07:00"])),
                       SETTINGS.timezone)
    fn = {"watchlist": watchlist_scan, "portfolio": portfolio_scan}.get(req.mode)
    rep = fn(ctx, uni, horizons=(req.horizon,), alert_manager=mgr) if fn else \
        scan(ctx, [a for a, _ in uni], mode="user", horizons=(req.horizon,), alert_manager=mgr)
    return {"headline": rep.headline(),
            "results": [{"symbol": e.symbol, "decision": e.decision.value, "score": e.score.final_score if e.score else None,
                         "reasons": e.reasons} for e in rep.evaluations]}


class EmergencyRequest(BaseModel):
    active: bool
    reason: str = Field(max_length=500)


@app.post("/api/emergency", dependencies=[Depends(require_token)])
def emergency(req: EmergencyRequest):
    JOURNAL.append("emergency", {"active": req.active, "reason": req.reason})
    return {"active": req.active}


class DecisionRequest(BaseModel):
    symbol: str = Field(max_length=20)
    buy: bool
    confidence: float = Field(ge=0, le=100)
    biggest_risk: str = Field(max_length=500)


@app.post("/api/decision", dependencies=[Depends(require_token)])
def decision(req: DecisionRequest):
    JOURNAL.append("decision", req.model_dump(), ref=req.symbol)
    return {"logged": True}


if DASH.exists():
    app.mount("/static", StaticFiles(directory=DASH), name="static")


@app.get("/")
def index():
    return FileResponse(DASH / "index.html")


def main():
    import uvicorn
    host = os.environ.get("SCOUT_API_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost") and not os.environ.get("SCOUT_API_TOKEN"):
        raise SystemExit("Refusing to listen on a non-local address without SCOUT_API_TOKEN")
    uvicorn.run(app, host=host, port=int(os.environ.get("SCOUT_API_PORT", "8000")))


if __name__ == "__main__":
    main()
