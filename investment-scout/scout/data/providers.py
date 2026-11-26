"""Market data provider interface and implementations.

Status of each provider is reported honestly by `status()`: a provider is
'operational' only after a successful fetch in this process, 'configured' when
credentials/flags are present but nothing has been fetched, and
'not_configured' otherwise.

All retrieved content is treated as untrusted data: it is parsed into typed
numbers and never passed to an AI as instructions.
"""
from __future__ import annotations

import csv
import io
import os
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from scout.models import Label, PriceBar, PriceSeries, Quote, SourceRef, SourceTier


class DataUnavailable(Exception):
    """Raised when data cannot be obtained. Callers must downgrade or reject, never guess."""


class MarketDataProvider(ABC):
    name: str = "abstract"
    tier: SourceTier = SourceTier.SECONDARY

    def __init__(self):
        self._last_success: datetime | None = None
        self._last_error: str | None = None

    @abstractmethod
    def configured(self) -> bool: ...

    @abstractmethod
    def _fetch_history(self, symbol: str, start: datetime | None, end: datetime | None) -> PriceSeries: ...

    def history(self, symbol: str, start: datetime | None = None, end: datetime | None = None) -> PriceSeries:
        if not self.configured():
            raise DataUnavailable(f"{self.name} is not configured")
        try:
            s = self._fetch_history(symbol, start, end)
        except DataUnavailable as e:
            self._last_error = str(e)
            raise
        except Exception as e:  # network / parse errors become DataUnavailable
            self._last_error = f"{type(e).__name__}: {e}"
            raise DataUnavailable(f"{self.name} failed for {symbol}: {self._last_error}") from e
        self._last_success = datetime.now(timezone.utc)
        return s

    def status(self) -> dict:
        if not self.configured():
            state = "not_configured"
        elif self._last_success:
            state = "operational"
        else:
            state = "configured_untested"
        return {"provider": self.name, "state": state, "tier": int(self.tier),
                "last_success": self._last_success.isoformat() if self._last_success else None,
                "last_error": self._last_error}


def _parse_ohlcv_csv(text: str, date_col: str = "date") -> list[PriceBar]:
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise DataUnavailable("empty CSV")
    keymap = {k.lower().strip(): k for k in rows[0].keys()}
    need = [date_col, "open", "high", "low", "close", "volume"]
    missing = [k for k in need if k not in keymap]
    if missing:
        raise DataUnavailable(f"CSV missing columns {missing}")
    bars = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(r[keymap[date_col]].strip())
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        try:
            vals = [float(r[keymap[k]]) for k in ("open", "high", "low", "close", "volume")]
        except (ValueError, TypeError):
            continue  # skip malformed rows rather than invent values
        bars.append(PriceBar(ts=ts, open=vals[0], high=vals[1], low=vals[2], close=vals[3], volume=vals[4]))
    bars.sort(key=lambda b: b.ts)
    dedup = []
    for b in bars:
        if dedup and b.ts == dedup[-1].ts:
            continue
        dedup.append(b)
    return dedup


class CSVProvider(MarketDataProvider):
    """Reads <dir>/<SYMBOL>.csv. Use for exports from your broker or a data vendor.
    The tier is declared by the user (default secondary)."""
    name = "local_csv"

    def __init__(self, directory: Path, tier: SourceTier = SourceTier.SECONDARY, label: Label = Label.VERIFIED_FACT,
                 currency: str = "GBP"):
        super().__init__()
        self.directory = Path(directory)
        self.tier = tier
        self.label = label
        self.currency = currency

    def configured(self) -> bool:
        return self.directory.is_dir()

    def _fetch_history(self, symbol, start, end):
        path = self.directory / f"{symbol.upper().replace('/', '_')}.csv"
        if not path.exists():
            raise DataUnavailable(f"no CSV for {symbol} in {self.directory}")
        bars = _parse_ohlcv_csv(path.read_text())
        if start:
            bars = [b for b in bars if b.ts >= start]
        if end:
            bars = [b for b in bars if b.ts <= end]
        if not bars:
            raise DataUnavailable(f"no bars for {symbol} in range")
        retrieved = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        return PriceSeries(symbol=symbol, currency=self.currency, bars=bars, label=self.label,
                           source=SourceRef(name=f"local CSV {path.name}", tier=self.tier, url=None,
                                            retrieved_at=retrieved))


class StooqProvider(MarketDataProvider):
    """Free daily OHLCV from stooq.com (no key). Symbols like 'aapl.us', 'vwrl.uk'.
    Tier 2: aggregated vendor data, not the exchange itself."""
    name = "stooq"
    tier = SourceTier.SECONDARY
    URL = "https://stooq.com/q/d/l/?s={symbol}&i=d"

    def __init__(self, enabled: bool | None = None, client=None):
        super().__init__()
        self.enabled = enabled if enabled is not None else os.environ.get("STOOQ_ENABLED", "false").lower() == "true"
        self.client = client
        self.symbol_map: dict[str, str] = {}

    def configured(self) -> bool:
        return self.enabled

    def _fetch_history(self, symbol, start, end):
        import httpx
        url = self.URL.format(symbol=self.symbol_map.get(symbol, symbol).lower())
        client = self.client or httpx.Client(timeout=20)
        resp = client.get(url, headers={"User-Agent": "investment-scout/1.0"})
        if resp.status_code != 200 or "No data" in resp.text[:100]:
            raise DataUnavailable(f"stooq returned {resp.status_code}")
        bars = _parse_ohlcv_csv(resp.text)
        if start:
            bars = [b for b in bars if b.ts >= start]
        if end:
            bars = [b for b in bars if b.ts <= end]
        if not bars:
            raise DataUnavailable(f"stooq returned no usable rows for {symbol}")
        return PriceSeries(symbol=symbol, currency="unknown", bars=bars,
                           source=SourceRef(name="Stooq daily", tier=self.tier, url=url,
                                            retrieved_at=datetime.now(timezone.utc)))


class KeyedProviderStub(MarketDataProvider):
    """Interface for keyed vendors (Alpha Vantage, FMP, FRED, broker APIs).
    Reports not_configured without a key; with a key it still refuses until an
    implementation is written and tested, so nothing pretends to be live."""

    def __init__(self, name: str, env_key: str, docs: str, tier: SourceTier = SourceTier.SECONDARY):
        super().__init__()
        self.name, self.env_key, self.docs, self.tier = name, env_key, docs, tier

    def configured(self) -> bool:
        return bool(os.environ.get(self.env_key, "").strip())

    def _fetch_history(self, symbol, start, end):
        raise DataUnavailable(f"{self.name} integration is an interface only; implement and test before use ({self.docs})")


class SimulatedProvider(MarketDataProvider):
    """Deterministic synthetic prices for tests and demos. ALWAYS labelled SIMULATED.
    The pipeline refuses to treat its output as a real recommendation."""
    name = "simulated"
    tier = SourceTier.SIMULATED

    def __init__(self, drift: float = 0.10, vol: float = 0.25, days: int = 400, seed: int = 1,
                 start_price: float = 100.0, end: datetime | None = None, regimes: list[tuple[int, float, float]] | None = None):
        super().__init__()
        self.drift, self.vol, self.days, self.seed, self.start_price = drift, vol, days, seed, start_price
        self.end = end or datetime.now(timezone.utc).replace(hour=16, minute=30, second=0, microsecond=0)
        self.regimes = regimes  # [(n_days, annual_drift, annual_vol), ...] overrides drift/vol

    def configured(self) -> bool:
        return True

    def _fetch_history(self, symbol, start, end):
        rng = np.random.default_rng(self.seed + sum(map(ord, symbol)))
        segments = self.regimes or [(self.days, self.drift, self.vol)]
        rets = np.concatenate([rng.normal(mu / 252, sd / np.sqrt(252), n) for n, mu, sd in segments])
        close = self.start_price * np.cumprod(1 + rets)
        n = len(close)
        bars = []
        for i in range(n):
            ts = self.end - timedelta(days=(n - 1 - i))
            o = close[i - 1] if i else close[0]
            c = close[i]
            spread = abs(rng.normal(0, self.vol / np.sqrt(252) / 2)) * c
            bars.append(PriceBar(ts=ts, open=o, high=max(o, c) + spread, low=max(min(o, c) - spread, 0.01), close=c,
                                 volume=float(rng.integers(500_000, 2_000_000))))
        return PriceSeries(symbol=symbol, currency="GBP", bars=bars, label=Label.SIMULATED,
                           source=SourceRef(name="SIMULATED data generator", tier=SourceTier.SIMULATED,
                                            retrieved_at=datetime.now(timezone.utc)))


def quote_from_series(series: PriceSeries) -> Quote:
    b = series.last
    return Quote(symbol=series.symbol, price=b.close, currency=series.currency, ts=b.ts, source=series.source,
                 label=series.label)


class ProviderChain:
    """Tries providers in order; collects every attempt so failures are visible."""

    def __init__(self, providers: list[MarketDataProvider]):
        self.providers = providers

    def history(self, symbol: str, **kw) -> PriceSeries:
        errors = []
        for p in self.providers:
            if not p.configured():
                continue
            try:
                return p.history(symbol, **kw)
            except DataUnavailable as e:
                errors.append(str(e))
        raise DataUnavailable(f"no provider could supply {symbol}: {errors or 'no providers configured'}")

    def all_histories(self, symbol: str, **kw) -> list[PriceSeries]:
        """Fetch from every configured provider, for cross-source checks."""
        out = []
        for p in self.providers:
            if p.configured():
                try:
                    out.append(p.history(symbol, **kw))
                except DataUnavailable:
                    pass
        return out

    def status(self) -> list[dict]:
        return [p.status() for p in self.providers]


def default_chain(settings) -> ProviderChain:
    providers: list[MarketDataProvider] = [
        CSVProvider(settings.csv_dir),
        StooqProvider(enabled=settings.stooq_enabled),
        KeyedProviderStub("alpha_vantage", "ALPHAVANTAGE_API_KEY", "https://www.alphavantage.co/documentation/"),
        KeyedProviderStub("financial_modeling_prep", "FMP_API_KEY", "https://site.financialmodelingprep.com/developer/docs"),
    ]
    if settings.allow_simulated:
        providers.append(SimulatedProvider())
    return ProviderChain(providers)


class PointInTimeProvider(MarketDataProvider):
    """Wraps another provider and hides every bar after `as_of`.
    Used by replays and backtests to make look-ahead impossible."""

    def __init__(self, inner: MarketDataProvider, as_of: datetime):
        super().__init__()
        self.inner, self.as_of = inner, as_of
        self.name, self.tier = f"pit:{inner.name}", inner.tier
        self._cache: dict[str, PriceSeries] = {}

    def configured(self) -> bool:
        return self.inner.configured()

    def _fetch_history(self, symbol, start, end):
        if symbol not in self._cache:
            self._cache[symbol] = self.inner.history(symbol)
        full = self._cache[symbol]
        bars = [b for b in full.bars if b.ts <= self.as_of]
        if not bars:
            raise DataUnavailable(f"no data for {symbol} before {self.as_of}")
        return full.model_copy(update={"bars": bars})

    def next_bar_after(self, symbol: str, ts: datetime):
        full = self._cache.get(symbol) or self.inner.history(symbol)
        self._cache[symbol] = full
        return next((b for b in full.bars if b.ts > ts and b.ts <= self.as_of), None)
