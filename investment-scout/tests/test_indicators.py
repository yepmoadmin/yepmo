import numpy as np
import pandas as pd
import pytest

from scout import indicators as ind


def test_sma_ema():
    x = np.arange(1, 11, dtype=float)
    assert ind.sma(x, 3).iloc[-1] == pytest.approx(9.0)
    assert np.isnan(ind.sma(x, 3).iloc[1])
    assert ind.ema([1.0] * 30, 10).iloc[-1] == pytest.approx(1.0)


def test_rsi_extremes_and_known_case():
    assert ind.rsi(np.arange(1, 40, dtype=float)).iloc[-1] == pytest.approx(100.0)
    assert ind.rsi(np.arange(40, 1, -1, dtype=float)).iloc[-1] == pytest.approx(0.0)
    alt = np.array([10, 11] * 20, dtype=float)
    assert 40 < ind.rsi(alt).iloc[-1] < 60


def test_macd_bollinger_vwap_atr():
    c = np.linspace(100, 150, 120)
    mac = ind.macd(c)
    assert mac["macd"].iloc[-1] > 0 and np.isnan(mac["macd"].iloc[10])
    bb = ind.bollinger(np.full(30, 50.0))
    assert bb["upper"].iloc[-1] == pytest.approx(50.0)
    v = ind.vwap([2, 4], [0, 2], [1, 3], [100, 300])
    assert v.iloc[-1] == pytest.approx((1 * 100 + 3 * 300) / 400)
    a = ind.atr(np.full(30, 11.0), np.full(30, 9.0), np.full(30, 10.0), 14)
    assert a.iloc[-1] == pytest.approx(2.0)


def test_no_look_ahead_indicators():
    """Appending future data must not change past indicator values."""
    rng = np.random.default_rng(3)
    c = 100 * np.cumprod(1 + rng.normal(0, 0.01, 300))
    base = ind.rsi(c[:200]).iloc[-1], ind.macd(c[:200])["hist"].iloc[-1], ind.bollinger(c[:200])["mid"].iloc[-1]
    ext = ind.rsi(c).iloc[199], ind.macd(c)["hist"].iloc[199], ind.bollinger(c)["mid"].iloc[199]
    assert np.allclose(base, ext)


def test_breakout_uses_prior_bars_only():
    c = np.r_[np.full(60, 100.0), 105.0]
    h = c * 1.001
    v = np.r_[np.full(60, 1000.0), 3000.0]
    out = ind.breakout(c, h, v, n=55)
    assert out["breakout"] and out["volume_confirmed"]


def test_support_resistance_and_structure():
    t = np.arange(300)
    c = 100 + 10 * np.sin(t / 10)
    lv = ind.support_resistance(c + 0.5, c - 0.5, c, lookback=200)
    assert all(s < c[-1] for s in lv.support) and all(r > c[-1] for r in lv.resistance)
    assert ind.market_structure(np.linspace(100, 200, 300) + 5 * np.sin(t / 5)) in ("uptrend", "range")


def test_relative_strength():
    a = np.linspace(100, 120, 100)
    b = np.linspace(100, 110, 100)
    assert ind.relative_strength(a, b, 63) > 0
