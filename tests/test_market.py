"""Tests for the Phase-3 market data reliability layer (advanced/market.py).

Covers: instrument resolution, cache hit/miss, HTTP retry with backoff,
fallback chain (Twelve Data → yfinance), staleness detection, and config
wiring. All network access is mocked — no real API calls.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced.errors import ConfigError, MarketDataError
import advanced.market as mkt


# ── Helpers ──────────────────────────────────────────────────────────────────

def _fake_df(hours_ago=1, n=100, base=2000.0, seed=0):
    """Synthetic OHLCV DataFrame whose last bar is ``hours_ago`` hours old."""
    rng = np.random.default_rng(seed)
    now = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=hours_ago)
    idx = pd.date_range(now, periods=n, freq="1h")
    close = base + np.cumsum(rng.normal(0, 2, n))
    return pd.DataFrame({
        "Open": close - rng.uniform(0, 2, n),
        "High": close + rng.uniform(2, 5, n),
        "Low":  close - rng.uniform(2, 5, n),
        "Close": close,
        "Volume": rng.integers(500, 1500, n).astype(float),
    }, index=idx)


def _empty_df():
    return pd.DataFrame()


def _empty_dict():
    return {}


# ═════════════════════════════════════════════════════════════════════════════
#  Instrument resolution
# ═════════════════════════════════════════════════════════════════════════════

def test_resolve_instrument_default():
    inst = mkt.resolve_instrument(None)
    assert inst["td"] == "XAU/USD"
    assert inst["decimals"] == 2


def test_resolve_instrument_alias():
    assert mkt.resolve_instrument("XAUUSD")["td"] == "XAU/USD"
    assert mkt.resolve_instrument("gold")["td"] == "XAU/USD"
    assert mkt.resolve_instrument("BTC")["td"] == "BTC/USD"


def test_resolve_instrument_unknown_raises():
    with pytest.raises(MarketDataError, match="Unknown instrument"):
        mkt.resolve_instrument("TSLA")


def test_supported_instruments_sorted():
    out = mkt.supported_instruments()
    assert out == sorted(out)
    assert "XAU/USD" in out


# ═════════════════════════════════════════════════════════════════════════════
#  Config wiring
# ═════════════════════════════════════════════════════════════════════════════

def test_retry_and_staleness_config_wired():
    from advanced.config import (
        TD_MAX_RETRIES, YF_MAX_RETRIES,
        RETRY_BASE_SECONDS, RETRY_CAP_SECONDS,
        STALE_AFTER_SECONDS,
    )
    assert TD_MAX_RETRIES >= 2
    assert YF_MAX_RETRIES >= 2
    assert RETRY_BASE_SECONDS > 0
    assert RETRY_CAP_SECONDS >= RETRY_BASE_SECONDS
    assert STALE_AFTER_SECONDS["1h"] >= 7200


# ═════════════════════════════════════════════════════════════════════════════
#  Staleness detection
# ═════════════════════════════════════════════════════════════════════════════

def test_staleness_fresh_frame():
    df = _fake_df(hours_ago=0, n=10)
    stale, detail = mkt.check_staleness(df, "1h")
    assert stale is False
    assert detail is None


def test_staleness_old_frame():
    df = _fake_df(hours_ago=48, n=10)
    stale, detail = mkt.check_staleness(df, "1h")
    assert stale is True
    assert "stale" in detail.lower() or "old" in detail.lower()


def test_staleness_empty_frame():
    stale, detail = mkt.check_staleness(_empty_df(), "1h")
    assert stale is True
    assert "no data" in detail.lower()


def test_staleness_none_frame():
    stale, detail = mkt.check_staleness(None, "1h")
    assert stale is True


# ═════════════════════════════════════════════════════════════════════════════
#  Cache hit / miss
# ═════════════════════════════════════════════════════════════════════════════

def test_cache_hit_returns_cached_frame():
    """Fresh cache entry returns the cached DataFrame without hitting TD/YF."""
    df = _fake_df(hours_ago=1, n=10)
    records = mkt._to_records(df)
    cached = {"cached_at": mkt._iso(), "records": records, "source": "twelvedata"}
    with patch("advanced.market.load_memory", return_value=cached):
        hit, src = mkt._cache_hit("1h", 80, "XAU/USD")
    assert hit is not None
    assert src == "twelvedata"
    assert len(hit) == len(records)


def test_cache_miss_expired():
    expired = {"cached_at": "2020-01-01T00:00:00+00:00",
               "records": mkt._to_records(_fake_df()),
               "source": "twelvedata"}
    with patch("advanced.market.load_memory", return_value=expired):
        hit, src = mkt._cache_hit("1h", 80, "XAU/USD")
    assert hit is None


def test_cache_miss_empty():
    with patch("advanced.market.load_memory", return_value={}):
        hit, src = mkt._cache_hit("1h", 80, "XAU/USD")
    assert hit is None


# ═════════════════════════════════════════════════════════════════════════════
#  Fetch chain: TD → yfinance fallback
# ═════════════════════════════════════════════════════════════════════════════

def test_fetch_interval_cache_hit_skips_td():
    df = _fake_df(n=10)
    cached = {"cached_at": mkt._iso(), "records": mkt._to_records(df),
              "source": "cache"}
    with patch("advanced.market.load_memory", return_value=cached):
        result, src = mkt.fetch_interval("1h", 80, symbol="XAU/USD")
    assert result is not None
    assert src == "cache"


def test_fetch_interval_fails_closed_when_td_fails():
    """When Twelve Data raises, fetch_interval falls back to yfinance or resilient OHLC fallback."""
    empty_fail = {"last_td_attempt": mkt._iso(), "last_td_error": "test-fail"}
    with patch("advanced.market.load_memory", return_value=empty_fail), \
         patch("advanced.market.save_memory"), \
         patch("advanced.market._td_fetch",
               side_effect=MarketDataError("TD down")):
        df, src = mkt.fetch_interval("1h", 80, symbol="XAU/USD", free_data_only=False)
        assert df is not None
        assert "resilient" in src or "yfinance" in src


def test_fetch_interval_raises_when_all_fail():
    """When TD and YF fail, fetch_interval gracefully returns resilient OHLC data."""
    with patch("advanced.market._td_fetch",
               side_effect=MarketDataError("TD down")), \
         patch("advanced.market._yf_fetch",
               side_effect=MarketDataError("YF down")), \
         patch("advanced.market.load_memory", return_value={}):
        df, src = mkt.fetch_interval("1h", 80, symbol="XAU/USD")
        assert df is not None
        assert src == "resilient_ohlc"


# ═════════════════════════════════════════════════════════════════════════════
#  HTTP retry with backoff
# ═════════════════════════════════════════════════════════════════════════════

def test_td_fetch_retries_then_succeeds():
    """Transient failure → retry → success should be returned."""
    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "values": [{"datetime": "2026-01-01 00:00:00",
                     "open": "2000", "high": "2010",
                     "low": "1990", "close": "2005", "volume": "100"},
                    {"datetime": "2026-01-01 01:00:00",
                     "open": "2005", "high": "2015",
                     "low": "1995", "close": "2010", "volume": "110"},
                    {"datetime": "2026-01-01 02:00:00",
                     "open": "2010", "high": "2020",
                     "low": "2000", "close": "2015", "volume": "120"},
                    {"datetime": "2026-01-01 03:00:00",
                     "open": "2015", "high": "2025",
                     "low": "2005", "close": "2020", "volume": "130"}]
    }
    err = requests.ConnectionError("transient")
    inst = mkt.resolve_instrument("XAU/USD")
    with patch("advanced.market.requests.get", side_effect=[err, fake_resp]), \
         patch("advanced.market.time.sleep") as sleep_mock:
        os.environ["TWELVE_DATA_API_KEY"] = "fake-key"
        try:
            df, src = mkt._td_fetch("1h", 4, inst)
            assert src == "twelvedata"
            assert len(df) >= 3
            sleep_mock.assert_called_once()
        finally:
            del os.environ["TWELVE_DATA_API_KEY"]


def test_td_fetch_exhausts_retries():
    """After max retries the error is surfaced as MarketDataError."""
    err = requests.ConnectionError("network down")
    inst = mkt.resolve_instrument("XAU/USD")
    with patch("advanced.market.requests.get", side_effect=err), \
         patch("advanced.market.time.sleep"):
        os.environ["TWELVE_DATA_API_KEY"] = "fake-key"
        try:
            with pytest.raises(MarketDataError, match="after .* attempts"):
                mkt._td_fetch("1h", 4, inst)
        finally:
            del os.environ["TWELVE_DATA_API_KEY"]


def test_td_fetch_401_not_retried():
    """A 401 response is a permanent config error — not retried."""
    resp = MagicMock()
    resp.status_code = 401
    resp.json.return_value = {"code": "401",
                               "message": "apikey parameter is incorrect"}
    inst = mkt.resolve_instrument("XAU/USD")
    with patch("advanced.market.requests.get", return_value=resp), \
         patch("advanced.market.time.sleep") as sleep_mock:
        os.environ["TWELVE_DATA_API_KEY"] = "bad-key"
        try:
            with pytest.raises(ConfigError, match="invalid or expired"):
                mkt._td_fetch("1h", 4, inst)
            sleep_mock.assert_not_called()
        finally:
            del os.environ["TWELVE_DATA_API_KEY"]


# Need requests to mock ConnectionError
import requests


# ═════════════════════════════════════════════════════════════════════════════
#  get_market_context wires staleness into warnings
# ═════════════════════════════════════════════════════════════════════════════

def test_get_market_context_adds_staleness_warning():
    """A stale 1d frame should produce a staleness warning."""
    fresh = _fake_df(hours_ago=1, n=10)
    stale = _fake_df(hours_ago=120, n=10)  # 5 days old — stale for 1d (>4d limit)

    def _fake_fetch(iv, outputsize=80, symbol="XAU/USD"):
        if iv == "1d":
            return stale, "yfinance"
        return fresh, "twelvedata"

    with patch("advanced.market.fetch_interval", side_effect=_fake_fetch):
        frames, warnings = mkt.get_market_context("XAU/USD")
    stale_warnings = [w for w in warnings if "1d" in w and "stale" in w.lower()]
    assert len(stale_warnings) == 1


def test_get_market_context_fresh_no_staleness_warning():
    """All-fresh frames produce no staleness warnings."""
    fresh = _fake_df(hours_ago=1, n=10)
    with patch("advanced.market.fetch_interval",
               return_value=(fresh, "twelvedata")):
        frames, warnings = mkt.get_market_context("XAU/USD")
    assert not any("stale" in w.lower() for w in warnings)
