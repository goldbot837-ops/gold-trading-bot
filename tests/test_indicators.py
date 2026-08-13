"""Tests for the Phase-2 indicator functions in advanced/indicators.py.

Covers the momentum / volatility / volume indicators added for the evidence
layer: macd_series, bollinger_bands, bollinger_squeeze, vwap, volume_ratio and
detect_divergence. Uses synthetic OHLCV frames — no network access.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd

import advanced.indicators as ind


def _ohlcv(n=120, base=100.0, drift=0.0, vol=0.01, seed=0):
    """Synthetic OHLCV frame with realistic volume (700-1300)."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-01", periods=n, freq="1h")
    change = rng.normal(drift, vol, n)
    close = base * np.exp(np.cumsum(change))
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0, vol * 0.4, n))
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.integers(700, 1300, n).astype(float)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low,
                         "Close": close, "Volume": volume}, index=idx)


# ── MACD ─────────────────────────────────────────────────────────────────────

def test_macd_returns_three_series():
    df = _ohlcv(drift=0.001)
    macd, signal, hist = ind.macd_series(df["Close"])
    assert len(macd) == len(df) == len(signal) == len(hist)


def test_macd_bullish_in_uptrend():
    """In a steady uptrend the MACD line ends above its signal (positive hist)."""
    df = _ohlcv(drift=0.002, vol=0.003, seed=3)
    macd, signal, hist = ind.macd_series(df["Close"])
    assert macd.iloc[-1] > signal.iloc[-1]
    assert hist.iloc[-1] > 0


def test_macd_matches_reference_formula():
    """MACD must equal EMA(12) − EMA(26) — spot-check the definition."""
    closes = pd.Series(np.linspace(100, 130, 60))
    macd, signal, hist = ind.macd_series(closes)
    expected = (closes.ewm(span=12, adjust=False).mean()
                - closes.ewm(span=26, adjust=False).mean()).iloc[-1]
    assert abs(macd.iloc[-1] - expected) < 1e-9
    assert abs(hist.iloc[-1] - (macd.iloc[-1] - signal.iloc[-1])) < 1e-9


# ── Bollinger Bands & squeeze ────────────────────────────────────────────────

def test_bollinger_bands_ordering():
    """upper >= middle >= lower, once the warm-up NaN rows are dropped."""
    df = _ohlcv()
    bb = ind.bollinger_bands(df["Close"])
    assert (bb["upper"].dropna() >= bb["middle"].dropna()).all()
    assert (bb["middle"].dropna() >= bb["lower"].dropna()).all()
    assert (bb["bandwidth"].dropna() >= 0).all()


def test_bollinger_squeeze_detects_tight_range():
    """Bandwidth collapsing from wide to tight must register as a squeeze."""
    t = np.linspace(0, 8, 20)
    closes = pd.Series(np.concatenate([100 + 4.0 * np.sin(t),
                                       100 + 0.1 * np.sin(t * 8)]))
    bb = ind.bollinger_bands(closes)
    is_sq, cur, avg, ratio = ind.bollinger_squeeze(bb, lookback=20)
    assert is_sq is True
    assert ratio is not None and ratio < 0.5
    assert cur < avg


def test_bollinger_squeeze_none_uniform_wide():
    closes = pd.Series(100.0 + 5.0 * np.sin(np.linspace(0, 10, 40)))
    bb = ind.bollinger_bands(closes)
    assert ind.bollinger_squeeze(bb, lookback=20)[0] is False


def test_bollinger_squeeze_insufficient_history():
    closes = pd.Series(np.linspace(100, 110, 10))
    bb = ind.bollinger_bands(closes)
    is_sq, cur, avg, ratio = ind.bollinger_squeeze(bb, lookback=20)
    assert is_sq is False
    assert ratio is None


# ── VWAP ─────────────────────────────────────────────────────────────────────

def test_vwap_lies_between_global_low_and_high():
    """VWAP is a cumulative weighted mean of typical prices — it sits within
    the global low/high envelope of the whole frame, not just the last bar."""
    df = _ohlcv()
    vw = ind.vwap(df)
    assert len(vw) == len(df)
    assert (vw >= df["Low"].min()).all()
    assert (vw <= df["High"].max()).all()


def test_vwap_equals_typical_when_volume_constant():
    """With constant volume, VWAP degenerates to the typical-price mean."""
    df = _ohlcv()
    df["Volume"] = 1000.0
    vw = ind.vwap(df)
    typical = (df["High"] + df["Low"] + df["Close"]) / 3
    assert abs(vw.iloc[-1] - typical.mean()) < 0.01


# ── Volume ratio ─────────────────────────────────────────────────────────────

def test_volume_ratio_returns_tuple():
    out = ind.volume_ratio(_ohlcv())
    assert isinstance(out, tuple) and len(out) == 3


def test_volume_ratio_spikes_above_average():
    df = _ohlcv()
    df.loc[df.index[-1], "Volume"] = 3000.0
    cur, avg, ratio = ind.volume_ratio(df)
    assert cur == 3000.0
    assert ratio > 1.0


def test_volume_ratio_baseline_is_about_one():
    df = _ohlcv()
    cur, avg, ratio = ind.volume_ratio(df)
    assert 0.5 <= ratio <= 2.0


# ── RSI divergence ───────────────────────────────────────────────────────────

def _padded(tail_price, tail_ind, lead=13):
    """Prepend a monotone lead-in so the array clears the 20-bar minimum."""
    price = np.concatenate([np.linspace(10.0, 12.0, lead), tail_price])
    ind_ = np.concatenate([np.linspace(45.0, 50.0, lead), tail_ind])
    return price, ind_


def test_divergence_bullish():
    """Price lower-low + indicator higher-low → bullish divergence."""
    price = np.array([12, 13, 11, 12, 14, 13, 10, 12, 15], dtype=float)
    rsi = np.array([50, 55, 45, 60, 65, 55, 48, 62, 70], dtype=float)
    p, i = _padded(price, rsi)
    out = ind.detect_divergence(p, i)
    assert out["type"] == "bullish"
    assert "price LL" in out["detail"]


def test_divergence_bearish():
    """Price higher-high + indicator lower-high → bearish divergence."""
    price = np.array([10, 9, 11, 8, 7, 12, 13, 12, 14], dtype=float)
    rsi = np.array([55, 50, 60, 52, 48, 55, 58, 56, 54], dtype=float)
    p, i = _padded(price, rsi)
    out = ind.detect_divergence(p, i)
    assert out["type"] == "bearish"
    assert "price HH" in out["detail"]


def test_divergence_none_short_series():
    out = ind.detect_divergence(np.array([1.0, 2.0, 3.0]),
                                np.array([1.0, 2.0, 3.0]))
    assert out["type"] == "none"


def test_divergence_none_on_noise():
    df = _ohlcv(seed=5)
    closes = df["Close"]
    rsi = ind.rsi_series(closes)
    assert ind.detect_divergence(closes, rsi)["type"] == "none"


# ── Session-aware RVOL ───────────────────────────────────────────────────────

def test_session_rvol_sufficient_sample():
    """Generates multi-day 1H bars with distinct session volume patterns."""
    idx = pd.date_range("2026-01-01 00:00", periods=120, freq="1h", tz="UTC")
    # Base volume: Asian (hours 0-6)=1000, London (hours 7-11)=2500, NY (hours 12-16)=5000, Off=500
    vols = []
    for dt in idx:
        h = dt.hour
        if 0 <= h < 7:
            vols.append(1000.0)
        elif 7 <= h < 12:
            vols.append(2500.0)
        elif 12 <= h < 17:
            vols.append(5000.0)
        else:
            vols.append(500.0)
    # Set the latest bar (which is hour 23 or whatever final hour) to high volume
    df = pd.DataFrame({
        "Open": np.linspace(100, 110, 120),
        "High": np.linspace(101, 111, 120),
        "Low": np.linspace(99, 109, 120),
        "Close": np.linspace(100, 110, 120),
        "Volume": vols
    }, index=idx)
    # Test with Asian final bar
    df.index = pd.date_range("2026-01-01 00:00", periods=120, freq="1h", tz="UTC")
    # Make last bar at 04:00 UTC (Asian) with volume 2000 (2x baseline)
    res = ind.session_rvol(df, min_samples=5)
    assert res["sample_sufficient"] is True
    assert res["sample_count"] >= 5
    assert res["rvol"] is not None
    assert res["baseline_type"] == "session_historical"


def test_session_rvol_insufficient_sample_returns_neutral():
    """Short series with < 5 bars in the session must return sample_sufficient=False."""
    idx = pd.date_range("2026-01-01 00:00", periods=3, freq="1h", tz="UTC")
    df = pd.DataFrame({
        "Open": [100, 101, 102],
        "High": [101, 102, 103],
        "Low": [99, 100, 101],
        "Close": [100, 101, 102],
        "Volume": [1000, 1100, 1500]
    }, index=idx)
    res = ind.session_rvol(df, min_samples=5)
    assert res["sample_sufficient"] is False
    assert res["rvol"] is None
    assert "Insufficient" in res["interpretation"]


def test_session_rvol_empty_df():
    res = ind.session_rvol(pd.DataFrame())
    assert res["sample_sufficient"] is False
    assert res["rvol"] is None
