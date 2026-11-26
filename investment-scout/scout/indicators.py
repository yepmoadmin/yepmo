"""Technical indicators (deterministic, vectorised, no look-ahead: each value at
index t uses only data up to and including t)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


def sma(x, n: int) -> pd.Series:
    return pd.Series(x, dtype=float).rolling(n, min_periods=n).mean()


def ema(x, n: int) -> pd.Series:
    return pd.Series(x, dtype=float).ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(close, n: int = 14) -> pd.Series:
    """Wilder's RSI."""
    c = pd.Series(close, dtype=float)
    d = c.diff()
    gain = d.clip(lower=0)
    loss = -d.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    avg_loss = loss.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = avg_gain / avg_loss
    out = 100 - 100 / (1 + rs)
    out[(avg_loss == 0) & avg_gain.notna()] = 100.0
    return out


def macd(close, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    c = pd.Series(close, dtype=float)
    line = c.ewm(span=fast, adjust=False).mean() - c.ewm(span=slow, adjust=False).mean()
    sig = line.ewm(span=signal, adjust=False).mean()
    df = pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})
    df.iloc[: slow - 1] = np.nan
    return df


def bollinger(close, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    c = pd.Series(close, dtype=float)
    mid = c.rolling(n, min_periods=n).mean()
    sd = c.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    return pd.DataFrame({"mid": mid, "upper": upper, "lower": lower,
                         "pct_b": (c - lower) / (upper - lower), "bandwidth": (upper - lower) / mid})


def vwap(high, low, close, volume, window: int | None = None) -> pd.Series:
    """Volume-weighted average price of the typical price. Cumulative, or rolling over `window` bars."""
    tp = (pd.Series(high, dtype=float) + pd.Series(low, dtype=float) + pd.Series(close, dtype=float)) / 3
    v = pd.Series(volume, dtype=float)
    if window:
        return (tp * v).rolling(window).sum() / v.rolling(window).sum()
    return (tp * v).cumsum() / v.cumsum()


def atr(high, low, close, n: int = 14) -> pd.Series:
    h, l, c = (pd.Series(a, dtype=float) for a in (high, low, close))
    prev = c.shift(1)
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1)
    tr.iloc[0] = h.iloc[0] - l.iloc[0]
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def relative_strength(close, benchmark_close, n: int = 63) -> float:
    """Asset return minus benchmark return over the last n bars."""
    a, b = np.asarray(close, float), np.asarray(benchmark_close, float)
    if len(a) <= n or len(b) <= n:
        raise ValueError("not enough history for relative strength")
    return float((a[-1] / a[-1 - n] - 1) - (b[-1] / b[-1 - n] - 1))


@dataclass
class Levels:
    support: list[float]
    resistance: list[float]


def support_resistance(high, low, close, lookback: int = 120, swing: int = 5, tolerance: float = 0.015) -> Levels:
    """Swing-pivot levels, clustered within `tolerance`. Support below, resistance above last close."""
    h = np.asarray(high, float)[-lookback:]
    l = np.asarray(low, float)[-lookback:]
    last = float(np.asarray(close, float)[-1])
    pivots = []
    for i in range(swing, len(h) - swing):
        if h[i] == h[i - swing:i + swing + 1].max():
            pivots.append(h[i])
        if l[i] == l[i - swing:i + swing + 1].min():
            pivots.append(l[i])
    pivots.sort()
    clusters: list[list[float]] = []
    for p in pivots:
        if clusters and abs(p / np.mean(clusters[-1]) - 1) <= tolerance:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    levels = [float(np.mean(c)) for c in clusters if len(c) >= 2] or [float(np.mean(c)) for c in clusters]
    return Levels(support=sorted([x for x in levels if x < last], reverse=True),
                  resistance=sorted([x for x in levels if x > last]))


def breakout(close, high, volume, n: int = 55, vol_mult: float = 1.5) -> dict:
    """Close above prior n-bar high with volume confirmation (prior bars only, no look-ahead)."""
    c, h, v = (np.asarray(a, float) for a in (close, high, volume))
    if len(c) <= n + 1:
        return {"breakout": False, "breakdown": False, "volume_confirmed": False}
    prior_high = h[-n - 1:-1].max()
    prior_low = c[-n - 1:-1].min()
    avg_vol = v[-n - 1:-1].mean()
    return {"breakout": bool(c[-1] > prior_high), "breakdown": bool(c[-1] < prior_low),
            "volume_confirmed": bool(v[-1] >= vol_mult * avg_vol), "prior_high": float(prior_high),
            "prior_low": float(prior_low)}


def market_structure(close, swing: int = 10) -> str:
    """'uptrend' if last two swing highs and lows are rising, 'downtrend' if falling, else 'range'."""
    c = np.asarray(close, float)
    highs, lows = [], []
    for i in range(swing, len(c) - swing):
        w = c[i - swing:i + swing + 1]
        if c[i] == w.max():
            highs.append(c[i])
        if c[i] == w.min():
            lows.append(c[i])
    if len(highs) >= 2 and len(lows) >= 2:
        if highs[-1] > highs[-2] and lows[-1] > lows[-2]:
            return "uptrend"
        if highs[-1] < highs[-2] and lows[-1] < lows[-2]:
            return "downtrend"
    return "range"
