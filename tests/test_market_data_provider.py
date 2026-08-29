"""
tests/test_market_data_provider.py — Unit tests for MarketDataProvider and freshness validation.
"""

import pytest
from datetime import datetime, timezone, timedelta
from advanced.market_data_provider import (
    is_observation_valid,
    check_data_freshness,
    MarketDataProvider,
    CompositeMarketDataProvider,
)


def test_is_observation_valid():
    assert is_observation_valid({"price": 4500.0, "high": 4510.0, "low": 4490.0}) is True
    assert is_observation_valid({"price": -100.0, "high": 4510.0, "low": 4490.0}) is False
    assert is_observation_valid({"price": 4500.0, "high": 4400.0, "low": 4600.0}) is False  # high < low
    assert is_observation_valid(None) is False


def test_check_data_freshness():
    now = datetime.now(timezone.utc)
    fresh_time = now - timedelta(seconds=60)
    stale_time = now - timedelta(seconds=600)

    assert check_data_freshness(fresh_time, max_age_seconds=300) is True
    assert check_data_freshness(stale_time, max_age_seconds=300) is False


class MockProviderSuccess(MarketDataProvider):
    name = "MOCK_SUCCESS"

    def get_latest_observation(self, symbol="XAUUSD"):
        now_dt = datetime.now(timezone.utc)
        return {
            "symbol": symbol,
            "provider": self.name,
            "timestamp_utc": now_dt.isoformat(),
            "price": 4580.0,
            "high": 4585.0,
            "low": 4575.0,
            "data_quality": "VALID",
        }


class MockProviderFail(MarketDataProvider):
    name = "MOCK_FAIL"

    def get_latest_observation(self, symbol="XAUUSD"):
        return None


def test_composite_provider_failover():
    composite = CompositeMarketDataProvider(providers=[MockProviderFail(), MockProviderSuccess()])
    obs = composite.get_latest_observation("XAUUSD", force_fresh=True)
    
    assert obs is not None
    assert obs["provider"] == "MOCK_SUCCESS"
    assert obs["price"] == 4580.0
