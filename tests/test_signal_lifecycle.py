"""
tests/test_signal_lifecycle.py — Unit tests for 4-dimensional SignalLifecycleEngine.
"""

import pytest
from datetime import datetime, timezone
from advanced.signal_lifecycle_engine import (
    SignalLifecycleEngine,
    POSITION_WAITING_ENTRY,
    POSITION_OPEN,
    POSITION_CLOSED,
    STOP_INITIAL,
    STOP_BREAKEVEN,
    STOP_TP1_LOCK,
    EXIT_TP3,
    EXIT_SL,
    EXIT_TRAILING_STOP_PROFIT,
    EXIT_INDETERMINATE,
)


@pytest.fixture
def sample_long_signal():
    return {
        "signal_id": "SIG_TEST_001",
        "version": 1,
        "symbol": "XAUUSD",
        "direction": "LONG",
        "entry_zone": {"low": 4581.50, "high": 4583.00},
        "initial_sl": 4572.51,
        "current_sl": 4572.51,
        "tp1": 4592.09,
        "tp2": 4605.86,
        "tp3": 4642.14,
    }


def test_signal_entry_activation(sample_long_signal):
    engine = SignalLifecycleEngine(sample_long_signal)
    assert engine.position_state == POSITION_WAITING_ENTRY

    # Observation outside entry zone
    obs_before = {"price": 4585.00, "high": 4586.00, "low": 4584.00, "timestamp_utc": "2026-08-28T10:00:00Z"}
    events = engine.process_observation(obs_before)
    assert len(events) == 0
    assert engine.position_state == POSITION_WAITING_ENTRY

    # Observation entering zone
    obs_entry = {"price": 4582.50, "high": 4584.00, "low": 4581.80, "timestamp_utc": "2026-08-28T10:06:00Z"}
    events = engine.process_observation(obs_entry)
    assert len(events) == 1
    assert events[0]["event_type"] == "ENTRY_ACTIVATED"
    assert engine.position_state == POSITION_OPEN
    assert engine.actual_entry_price == 4582.50


def test_target_progression_and_stop_escalation(sample_long_signal):
    engine = SignalLifecycleEngine(sample_long_signal)
    
    # Activate Entry
    engine.process_observation({"price": 4582.50, "high": 4583.00, "low": 4581.50, "timestamp_utc": "2026-08-28T10:06:00Z"})
    assert engine.position_state == POSITION_OPEN

    # Hit TP1 -> Expect TP1_REACHED and STOP_MOVED (Breakeven)
    obs_tp1 = {"price": 4592.50, "high": 4593.00, "low": 4582.00, "timestamp_utc": "2026-08-28T10:15:00Z"}
    events = engine.process_observation(obs_tp1)
    event_types = [e["event_type"] for e in events]
    assert "TP1_REACHED" in event_types
    assert "STOP_MOVED" in event_types
    assert engine.target_tp1 is True
    assert engine.current_sl == 4582.50  # Breakeven SL
    assert engine.stop_state == STOP_BREAKEVEN

    # Hit TP2 -> Expect TP2_REACHED and STOP_MOVED (TP1 Lock)
    obs_tp2 = {"price": 4606.00, "high": 4606.50, "low": 4590.00, "timestamp_utc": "2026-08-28T10:30:00Z"}
    events = engine.process_observation(obs_tp2)
    event_types = [e["event_type"] for e in events]
    assert "TP2_REACHED" in event_types
    assert "STOP_MOVED" in event_types
    assert engine.target_tp2 is True
    assert engine.current_sl == 4592.09  # TP1 lock SL
    assert engine.stop_state == STOP_TP1_LOCK


def test_mfe_mae_calculation(sample_long_signal):
    engine = SignalLifecycleEngine(sample_long_signal)
    
    # Entry at 4582.00
    engine.process_observation({"price": 4582.00, "high": 4583.00, "low": 4578.00, "timestamp_utc": "2026-08-28T10:06:00Z"})
    assert engine.mae == 4.0  # 4582.0 - 4578.0

    # Price moves to 4610.00
    engine.process_observation({"price": 4600.00, "high": 4610.00, "low": 4595.00, "timestamp_utc": "2026-08-28T10:20:00Z"})
    assert engine.mfe == 28.0  # 4610.0 - 4582.0


def test_candle_ambiguity_detection(sample_long_signal):
    engine = SignalLifecycleEngine(sample_long_signal)
    
    # Entry activated
    engine.process_observation({"price": 4582.00, "high": 4583.00, "low": 4581.50, "timestamp_utc": "2026-08-28T10:06:00Z"})

    # Candle spans both TP3 (4642.14) and SL (4572.51) in same 5m bar
    obs_ambiguous = {"price": 4600.00, "high": 4650.00, "low": 4570.00, "timestamp_utc": "2026-08-28T10:10:00Z"}
    events = engine.process_observation(obs_ambiguous)

    assert engine.position_state == POSITION_CLOSED
    assert engine.exit_reason == EXIT_INDETERMINATE
    assert any(e["event_type"] == "SIGNAL_EXITED" for e in events)
