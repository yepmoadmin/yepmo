"""SIMULATED end-to-end replay. Walks forward through synthetic price history,
running scan -> council -> risk -> alerts -> paper trades -> monitoring at each
step with point-in-time data. Every output is labelled SIMULATED. It proves
the machinery works; it says nothing about real-world performance."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from scout.alerts import AlertManager
from scout.config import ROOT, load_toml
from scout.data.providers import PointInTimeProvider, ProviderChain, SimulatedProvider
from scout.journal import learning
from scout.journal.paper import PaperBroker
from scout.journal.store import Journal
from scout.models import Asset, AssetClass, Catalyst, Horizon, Label, SourceRef, SourceTier
from scout.monitor import queue_from_recommendation, run_cycle
from scout.pipeline import Context, MacroContext, evaluate
from scout.portfolio import Portfolio, Transaction, TxType
from scout.risk.engine import RiskPolicy

SIM_UNIVERSE = [
    ("SIMA", 0.35, 0.22), ("SIMB", 0.15, 0.18), ("SIMC", -0.10, 0.30), ("SIMD", 0.25, 0.25), ("SIME", 0.05, 0.15),
    ("SIMF", 0.45, 0.28),
]


class MultiSim(SimulatedProvider):
    def __init__(self, params, end, days=700):
        super().__init__(days=days, end=end)
        self.params = params

    def _fetch_history(self, symbol, start, end):
        drift, vol = self.params.get(symbol, (0.07, 0.16))
        self.drift, self.vol = drift, vol
        return super()._fetch_history(symbol, start, end)


def run(journal_path=":memory:", steps: int = 40, step_days: int = 7, seed_catalysts: bool = True) -> dict:
    end = datetime.now(timezone.utc).replace(hour=16, minute=30, second=0, microsecond=0)
    params = {s: (d, v) for s, d, v in SIM_UNIVERSE} | {"SIMIDX": (0.07, 0.15)}
    base = MultiSim(params, end)
    j = Journal(journal_path)
    profile = load_toml(ROOT / "config/profile.toml")
    profile["_allow_simulated"] = True
    profile["allowed_asset_classes"] = profile["allowed_asset_classes"] + ["equity"]
    policy = RiskPolicy.load(ROOT / "config/risk_policy.toml")
    broker = PaperBroker(j, profile.get("simulator_starting_balance", 10_000))
    pf = Portfolio(profile.get("base_currency", "GBP"))
    pf.add(Transaction(ts=end - timedelta(days=2000), type=TxType.DEPOSIT, amount=profile.get("simulator_starting_balance", 10_000)))
    assets = [Asset(symbol=s, name=f"Simulated Co {s[-1]}", asset_class=AssetClass.EQUITY, exchange="LSE", currency="GBP",
                    country="UK", sector=f"sector{i % 3}") for i, (s, _, _) in enumerate(SIM_UNIVERSE)]
    macro = MacroContext(cash_rate_annual_pct=4.0, gilt_yield_annual_pct=4.2, regime="neutral", simulated=True,
                         points=["SIMULATED macro inputs"])
    mgr = AlertManager(j, weekly_cap=profile.get("alert_cap_per_week", 2))
    start = end - timedelta(days=steps * step_days)
    counts = {"evaluations": 0, "buys": 0, "watch": 0, "alerts_sent": 0}
    for k in range(steps + 1):
        now = start + timedelta(days=k * step_days)
        pit = PointInTimeProvider(base, now)
        ctx = Context(ProviderChain([pit]), pf, {}, policy, profile, macro, journal=j, benchmark_symbol="SIMIDX", now=now)
        run_cycle(ctx, broker, now, benchmark_symbol="SIMIDX")
        alerts = []
        for a in assets:
            cats = None
            if seed_catalysts:
                cats = [Catalyst(description="SIMULATED catalyst", strength=0.6, direction=1, label=Label.SIMULATED,
                                 source=SourceRef(name="SIMULATED", tier=SourceTier.SIMULATED, retrieved_at=now))]
            ev = evaluate(a, Horizon.SHORT, ctx, catalysts=cats)
            counts["evaluations"] += 1
            if ev.recommendation and ev.decision.value == "BUY":
                counts["buys"] += 1
                queue_from_recommendation(ctx, ev.recommendation)
                from scout.alerts import from_recommendation
                al = from_recommendation(ev.recommendation, now)
                if al:
                    alerts.append(al)
            elif ev.recommendation and ev.score and 65 <= ev.score.final_score < 75:
                counts["watch"] += 1
                queue_from_recommendation(ctx, ev.recommendation, ghost=True)
        counts["alerts_sent"] += len(mgr.submit(alerts, now)["sent"])
    final_pit = PointInTimeProvider(base, end)
    prices = {}
    for s in [a.symbol for a in assets] + ["SIMIDX"]:
        prices[s] = final_pit.history(s).last.close
    closed = broker.closed_trades("auto_follow")
    return {
        "label": "SIMULATED - synthetic prices, not evidence of real performance",
        "counts": counts,
        "auto_follow": broker.mark_to_market("auto_follow", prices),
        "shadow_index": broker.mark_to_market("shadow_index", prices),
        "ghost_closed": len(broker.closed_trades("ghost")),
        "closed_trades": len(closed),
        "performance": learning.performance(closed),
        "calibration": learning.calibration(closed),
        "journal_chain": j.verify_chain(),
    }
