"""
tests/test_event_idempotency.py — Tests processing identical market observations 100 times.
"""

import pytest
from advanced.signal_lifecycle_engine import SignalLifecycleEngine, POSITION_OPEN


def test_event_idempotency():
    signal_data = {
        "signal_id": "SIG_IDEMPOTENCY_001",
        "version": 1,
        "symbol": "XAUUSD",
        "direction": "LONG",
        "entry_zone": {"low": 4580.0, "high": 4585.0},
        "initial_sl": 4570.0,
        "current_sl": 4570.0,
        "tp1": 4595.0,
        "tp2": 4610.0,
        "tp3": 4640.0,
    }

    engine = SignalLifecycleEngine(signal_data)

    obs = {
        "observation_id": "OBS_FIXED_1001",
        "timestamp_utc": "2026-08-28T10:06:00Z",
        "price": 4582.0,
        "high": 4584.0,
        "low": 4581.0,
        "provider": "TEST_PROVIDER",
    }

    # Process observation 100 times consecutively
    all_emitted_events = []
    for _ in range(100):
        events = engine.process_observation(obs)
        all_emitted_events.extend(events)

    # Must produce exactly ONE ENTRY_ACTIVATED event across all 100 calls
    assert len(all_emitted_events) == 1
    assert all_emitted_events[0]["event_type"] == "ENTRY_ACTIVATED"
    assert engine.position_state == POSITION_OPEN
    assert len(engine.events) == 1
