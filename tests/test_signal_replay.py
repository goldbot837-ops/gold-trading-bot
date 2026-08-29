"""
tests/test_signal_replay.py — Unit tests for deterministic signal replay and audit reconstruction.
"""

import pytest
from advanced.signal_lifecycle_engine import (
    replay_signal,
    POSITION_CLOSED,
    STOP_TP1_LOCK,
    EXIT_TRAILING_STOP_PROFIT,
)


def test_replay_signal_full_reconstruction():
    original_signal = {
        "signal_id": "SIG_REPLAY_TEST_101",
        "symbol": "XAUUSD",
        "direction": "LONG",
        "entry_zone": {"low": 4581.50, "high": 4583.00},
        "initial_sl": 4572.51,
        "tp1": 4592.09,
        "tp2": 4605.86,
        "tp3": 4642.14,
    }

    observations = [
        {"observation_id": "OBS_1", "timestamp_utc": "2026-08-28T10:06:00Z", "price": 4582.43, "high": 4583.50, "low": 4581.80},
        {"observation_id": "OBS_2", "timestamp_utc": "2026-08-28T10:15:00Z", "price": 4593.00, "high": 4594.00, "low": 4582.00},
        {"observation_id": "OBS_3", "timestamp_utc": "2026-08-28T10:30:00Z", "price": 4606.50, "high": 4607.00, "low": 4591.00},
        {"observation_id": "OBS_4", "timestamp_utc": "2026-08-28T11:00:00Z", "price": 4608.00, "high": 4610.00, "low": 4602.00},
        {"observation_id": "OBS_5", "timestamp_utc": "2026-08-28T11:30:00Z", "price": 4590.00, "high": 4602.00, "low": 4588.00},
    ]

    reconstructed = replay_signal(original_signal, observations)

    assert reconstructed["position_state"] == POSITION_CLOSED
    assert reconstructed["targets"]["tp1"] is True
    assert reconstructed["targets"]["tp2"] is True
    assert reconstructed["targets"]["tp3"] is False
    assert reconstructed["stop_state"] == STOP_TP1_LOCK
    assert reconstructed["exit_reason"] == EXIT_TRAILING_STOP_PROFIT
    assert reconstructed["is_win"] is True
    assert len(reconstructed["reconstructed_events"]) >= 5
