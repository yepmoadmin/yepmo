import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scout.config import load_toml  # noqa: E402
from scout.data.providers import ProviderChain, SimulatedProvider  # noqa: E402
from scout.models import (Asset, AssetClass, Catalyst, Label, PriceBar, PriceSeries, SourceRef,  # noqa: E402
                          SourceTier)
from scout.pipeline import Context, MacroContext  # noqa: E402
from scout.portfolio import Portfolio, Transaction, TxType  # noqa: E402
from scout.risk.engine import RiskPolicy  # noqa: E402

NOW = datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc)   # a Thursday


def src(tier=SourceTier.SECONDARY, name="test source", snippet=None):
    return SourceRef(name=name, tier=tier, retrieved_at=NOW, snippet=snippet)


def make_series(closes, symbol="TST", end=NOW - timedelta(hours=2), label=Label.VERIFIED_FACT, volume=1_000_000,
                tier=SourceTier.SECONDARY):
    closes = list(map(float, closes))
    n = len(closes)
    bars = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        bars.append(PriceBar(ts=end - timedelta(days=n - 1 - i), open=o, high=max(o, c) * 1.002, low=min(o, c) * 0.998,
                             close=c, volume=volume))
    return PriceSeries(symbol=symbol, currency="GBP", bars=bars, source=src(tier), label=label)


class FixedProvider(SimulatedProvider):
    """Serves pre-built series (verified-labelled test fixtures)."""
    name = "fixture"
    tier = SourceTier.SECONDARY

    def __init__(self, series_by_symbol):
        super().__init__()
        self.data = series_by_symbol

    def _fetch_history(self, symbol, start, end):
        from scout.data.providers import DataUnavailable
        if symbol not in self.data:
            raise DataUnavailable(f"no fixture for {symbol}")
        return self.data[symbol]


@pytest.fixture
def policy():
    return RiskPolicy.load(ROOT / "config/risk_policy.toml")


@pytest.fixture
def profile():
    p = load_toml(ROOT / "config/profile.toml")
    p["allowed_asset_classes"] = p["allowed_asset_classes"] + ["equity"]
    return p


@pytest.fixture
def portfolio():
    pf = Portfolio("GBP")
    pf.add(Transaction(ts=NOW - timedelta(days=400), type=TxType.DEPOSIT, amount=100_000))
    return pf


@pytest.fixture
def asset():
    return Asset(symbol="TST", name="Test plc", asset_class=AssetClass.EQUITY, exchange="LSE", currency="GBP",
                 country="UK", sector="industrials")


def uptrend(n=400, drift=0.0012, vol=0.01, seed=5, start=100.0):
    rng = np.random.default_rng(seed)
    return start * np.cumprod(1 + rng.normal(drift, vol, n))


def catalyst(strength=0.8, tier=SourceTier.PRIMARY):
    return Catalyst(description="Contract award announced (test fixture)", strength=strength, direction=1, source=src(tier))


def make_ctx(series_map, portfolio, policy, profile, macro=None, **kw):
    return Context(ProviderChain([FixedProvider(series_map)]), portfolio, {}, policy, profile,
                   macro or MacroContext(cash_rate_annual_pct=4.0, gilt_yield_annual_pct=4.3, regime="risk_on"),
                   now=NOW, **kw)
