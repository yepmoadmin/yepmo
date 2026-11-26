"""Application wiring: build the research context from configuration files,
the journal and the data providers. Used by the CLI, API and scheduler."""
from __future__ import annotations

from datetime import datetime, timezone

from scout.config import Settings, load_toml
from scout.data.providers import DataUnavailable, ProviderChain, default_chain
from scout.journal.store import Journal
from scout.models import Accessibility, Asset, AssetClass, SourceRef, SourceTier
from scout.pipeline import Context, MacroContext
from scout.portfolio import Portfolio, Transaction
from scout.risk.engine import RiskPolicy


def load_universe(path) -> list[tuple[Asset, bool]]:
    data = load_toml(path)
    out = []
    for a in data.get("asset", []):
        watch = bool(a.pop("watchlist", False))
        a.pop("data_symbol", None)
        a["asset_class"] = AssetClass(a["asset_class"])
        if "accessibility" in a:
            a["accessibility"] = Accessibility(a["accessibility"])
        out.append((Asset(**a), watch))
    return out


STOOQ_SUFFIX = {"LSE": ".uk", "NYSE": ".us", "NASDAQ": ".us", "XETRA": ".de"}


def data_symbol_map(path) -> dict[str, str]:
    """Provider ticker for each universe symbol (e.g. VWRL on LSE -> vwrl.uk on Stooq)."""
    out = {}
    for a in load_toml(path).get("asset", []):
        out[a["symbol"]] = a.get("data_symbol") or a["symbol"].lower() + STOOQ_SUFFIX.get(a.get("exchange", ""), "")
    return out


def load_macro(path) -> MacroContext:
    try:
        d = load_toml(path)
    except FileNotFoundError:
        return MacroContext()

    def num(k):
        v = d.get(k, "")
        return float(v) if str(v).strip() not in ("", "None") else None
    m = MacroContext(cash_rate_annual_pct=num("cash_rate_annual_pct"), gilt_yield_annual_pct=num("gilt_yield_annual_pct"),
                     regime=(d.get("regime") or None))
    as_of = d.get("as_of") or None
    ts = datetime.fromisoformat(as_of).replace(tzinfo=timezone.utc) if as_of else datetime.now(timezone.utc)
    for k in ("cash_rate_source", "gilt_yield_source"):
        if d.get(k):
            m.sources.append(SourceRef(name=k.replace("_source", ""), tier=SourceTier.PRIMARY, url=d[k], retrieved_at=ts))
    if m.regime:
        m.points.append(f"Regime '{m.regime}' is the investor's labelled judgement as of {as_of or 'unknown'}")
    return m


def load_portfolio(journal: Journal, base: str) -> Portfolio:
    p = Portfolio(base)
    for e in journal.events("portfolio_asset"):
        pay = dict(e["payload"])
        pay["asset_class"] = AssetClass(pay["asset_class"])
        p.register_asset(Asset(**pay))
    for e in journal.events("portfolio_tx"):
        p.transactions.append(Transaction(**e["payload"]))
    p.transactions.sort(key=lambda t: t.ts)
    return p


def latest_prices(chain: ProviderChain, symbols) -> tuple[dict[str, float], list[str]]:
    prices, missing = {}, []
    for s in symbols:
        try:
            prices[s] = chain.history(s).last.close
        except DataUnavailable:
            missing.append(s)
    return prices, missing


def build_context(settings: Settings | None = None, journal: Journal | None = None, chain: ProviderChain | None = None,
                  macro: MacroContext | None = None) -> Context:
    settings = settings or Settings()
    journal = journal or Journal(settings.db_path)
    profile = load_toml(settings.profile_path)
    profile["_allow_simulated"] = settings.allow_simulated
    policy = RiskPolicy.load(settings.risk_policy_path)
    if chain is None:
        chain = default_chain(settings)
        uni_path = settings.profile_path.parent / "universe.toml"
        if uni_path.exists():
            for p in chain.providers:
                if hasattr(p, "symbol_map"):
                    p.symbol_map.update(data_symbol_map(uni_path))
    portfolio = load_portfolio(journal, profile.get("base_currency", "GBP"))
    held = [s for s, p in portfolio.positions().items() if p.units > 0]
    prices, _ = latest_prices(chain, held)
    lessons = [e["payload"] for e in journal.events("lesson")]
    halt = any(e["payload"].get("active") for e in journal.events("emergency")[-1:])
    return Context(data=chain, portfolio=portfolio, prices=prices, policy=policy, profile=profile,
                   macro=macro or load_macro(settings.profile_path.parent / "macro.toml"),
                   benchmark_symbol=profile.get("benchmark"), journal=journal, lessons=lessons, emergency_halt=halt)
