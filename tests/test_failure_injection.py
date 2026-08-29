"""
tests/test_failure_injection.py — Unit tests for failure injection and data validation safety.
"""

import pytest
from datetime import datetime, timezone, timedelta
from advanced.market_data_provider import (
    is_observation_valid,
    check_data_freshness,
    MarketDataProvider,
    CompositeMarketDataProvider,
)
from advanced.signal_lifecycle_engine import SignalLifecycleEngine, POSITION_WAITING_ENTRY


class FaultyProviderRateLimit(MarketDataProvider):
    name = "FAULTY_429"

    def get_latest_observation(self, symbol="XAUUSD"):
        # Simulates 429 rate limit
        return None


class FaultyProviderCorruptPrice(MarketDataProvider):
    name = "FAULTY_CORRUPT"

    def get_latest_observation(self, symbol="XAUUSD"):
        return {
            "symbol": symbol,
            "provider": self.name,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "price": -50.0,  # Invalid negative price
            "high": 4500.0,
            "low": 4600.0,   # Inverted range
            "data_quality": "CORRUPT",
        }


def test_corrupt_observation_rejection():
    corrupt_obs = FaultyProviderCorruptPrice().get_latest_observation("XAUUSD")
    assert is_observation_valid(corrupt_obs) is False


def test_stale_data_rejection():
    stale_dt = datetime.now(timezone.utc) - timedelta(seconds=600)
    assert check_data_freshness(stale_dt, max_age_seconds=300) is False


def test_lifecycle_engine_ignores_invalid_and_stale_data():
    signal = {
        "signal_id": "SIG_FAIL_001",
        "symbol": "XAUUSD",
        "direction": "LONG",
        "entry_zone": {"low": 4581.50, "high": 4583.00},
        "initial_sl": 4572.51,
        "tp1": 4592.09,
    }
    engine = SignalLifecycleEngine(signal)

    # Invalid observation with negative price
    invalid_obs = {"price": -10.0, "high": -5.0, "low": -15.0, "timestamp_utc": datetime.now(timezone.utc).isoformat()}
    events = engine.process_observation(invalid_obs)
    assert len(events) == 0
    assert engine.position_state == POSITION_WAITING_ENTRY


def test_composite_provider_resilience_under_all_faulty_providers():
    composite = CompositeMarketDataProvider(providers=[FaultyProviderRateLimit(), FaultyProviderCorruptPrice()])
    obs = composite.get_latest_observation("XAUUSD", force_fresh=True)
    assert obs is None  # Fails safely without raising unhandled exceptions
