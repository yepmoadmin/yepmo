"""Global opportunity discovery: scheduled, event-triggered, user-requested,
watchlist and portfolio scans. Ranks by score and evidence; a trending list
alone never produces a recommendation (every candidate goes through the full
pipeline)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from scout import alerts as al
from scout.models import Asset, Horizon, RecommendationType
from scout.pipeline import Context, Evaluation, evaluate


@dataclass
class ScanReport:
    mode: str
    started_at: datetime
    evaluations: list[Evaluation]
    alerts: dict = field(default_factory=dict)

    @property
    def ranked(self) -> list[Evaluation]:
        return sorted([e for e in self.evaluations if e.score], key=lambda e: (-e.score.final_score, -e.score.evidence_quality))

    @property
    def buys(self) -> list[Evaluation]:
        return [e for e in self.ranked if e.decision == RecommendationType.BUY]

    def headline(self) -> str:
        if not self.buys:
            return "No idea cleared the bar. Doing nothing is a valid outcome."
        b = self.buys[0]
        return f"{len(self.buys)} idea(s) cleared the bar; top: {b.symbol} score {b.score.final_score:.0f}"


def scan(ctx: Context, universe: list[Asset], mode: str = "scheduled", horizons=(Horizon.SHORT,),
         fundamentals: dict | None = None, alert_manager: al.AlertManager | None = None) -> ScanReport:
    now = ctx.now or datetime.now(timezone.utc)
    fundamentals = fundamentals or {}
    evals = []
    for asset in universe:
        for h in horizons:
            fkw = fundamentals.get(asset.symbol, {}) if h == Horizon.LONG else {}
            evals.append(evaluate(asset, h, ctx, **fkw))
    rep = ScanReport(mode, now, evals)
    if alert_manager:
        cands = []
        prev_scores = _previous_scores(ctx)
        for e in evals:
            if e.recommendation:
                a = al.from_recommendation(e.recommendation, now)
                if a:
                    cands.append(a)
            if e.score and (e.symbol, e.horizon.value) in prev_scores:
                t = al.thesis_change_alert(e.symbol, prev_scores[(e.symbol, e.horizon.value)], e.score.final_score, now)
                if t:
                    cands.append(t)
        rep.alerts = alert_manager.submit(cands, now)
    if ctx.journal is not None:
        ctx.journal.append("scan", {"mode": mode, "n": len(evals), "headline": rep.headline(),
                                    "decisions": {f"{e.symbol}:{e.horizon.value}": e.decision.value for e in evals}}, ts=now)
    return rep


def _previous_scores(ctx: Context) -> dict:
    """Second-to-last score per symbol/strategy (the last one was just written by this scan)."""
    if ctx.journal is None:
        return {}
    hist: dict = {}
    for e in ctx.journal.events("score"):
        hist.setdefault((e["ref"], e["payload"]["strategy"]), []).append(e["payload"]["score"])
    return {k: v[-2] for k, v in hist.items() if len(v) >= 2}


def watchlist_scan(ctx: Context, universe: list[tuple[Asset, bool]], **kw) -> ScanReport:
    return scan(ctx, [a for a, w in universe if w], mode="watchlist", **kw)


def portfolio_scan(ctx: Context, universe: list[tuple[Asset, bool]], **kw) -> ScanReport:
    held = {s for s, p in ctx.portfolio.positions().items() if p.units > 0}
    return scan(ctx, [a for a, _ in universe if a.symbol in held], mode="portfolio", **kw)


def event_scan(ctx: Context, universe: list[tuple[Asset, bool]], symbols: list[str], event: str, **kw) -> ScanReport:
    """Triggered by an event (earnings, central-bank decision, large move)."""
    rep = scan(ctx, [a for a, _ in universe if a.symbol in symbols], mode=f"event:{event}", **kw)
    return rep
