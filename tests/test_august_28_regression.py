"""
tests/test_august_28_regression.py — Permanent regression test for August 28 XAUUSD signal incident.

Verifies:
  Entry: 4581.50 - 4583.00
  Initial SL: 4572.51
  TP1: 4592.09
  TP2: 4605.86
  TP3: 4642.14

Observed sequence:
  Entry Activated -> TP1 Hit (SL->BE) -> TP2 Hit (SL->TP1 Lock) -> Price Reversal -> Trailing Stop Exit

Must prove:
  TP1 = TRUE
  TP2 = TRUE
  TP3 = FALSE
  EXIT_REASON = TRAILING_STOP_PROFIT
  Assertion Guard blocks any Telegram message text claiming "TP3 reached".
"""

import pytest
from advanced.signal_lifecycle_engine import (
    SignalLifecycleEngine,
    POSITION_CLOSED,
    STOP_TP1_LOCK,
    EXIT_TRAILING_STOP_PROFIT,
)
from telegram_signal_service import assert_telegram_message_consistency


def test_august_28_signal_lifecycle_regression():
    aug28_signal = {
        "signal_id": "SIG_AUG28_4581",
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

    engine = SignalLifecycleEngine(aug28_signal)

    # Step 1: Entry Activation
    obs_1 = {"observation_id": "OBS_1", "timestamp_utc": "2026-08-28T10:06:00Z", "price": 4582.43, "high": 4583.50, "low": 4581.80}
    events_1 = engine.process_observation(obs_1)
    assert any(e["event_type"] == "ENTRY_ACTIVATED" for e in events_1)
    assert engine.actual_entry_price == 4582.43

    # Step 2: TP1 Reached
    obs_2 = {"observation_id": "OBS_2", "timestamp_utc": "2026-08-28T10:15:00Z", "price": 4593.00, "high": 4594.00, "low": 4582.00}
    events_2 = engine.process_observation(obs_2)
    assert engine.target_tp1 is True
    assert engine.current_sl == 4582.43  # Breakeven

    # Step 3: TP2 Reached
    obs_3 = {"observation_id": "OBS_3", "timestamp_utc": "2026-08-28T10:30:00Z", "price": 4606.50, "high": 4607.00, "low": 4591.00}
    events_3 = engine.process_observation(obs_3)
    assert engine.target_tp2 is True
    assert engine.current_sl == 4592.09  # Locked at TP1 level
    assert engine.stop_state == STOP_TP1_LOCK

    # Step 4: High reaches 4610.00 (Short of TP3 4642.14)
    obs_4 = {"observation_id": "OBS_4", "timestamp_utc": "2026-08-28T11:00:00Z", "price": 4608.00, "high": 4610.00, "low": 4602.00}
    engine.process_observation(obs_4)
    assert engine.target_tp3 is False

    # Step 5: Price Reverses & Hits Trailing Stop at 4592.09
    obs_5 = {"observation_id": "OBS_5", "timestamp_utc": "2026-08-28T11:30:00Z", "price": 4590.00, "high": 4602.00, "low": 4588.00}
    events_5 = engine.process_observation(obs_5)
    assert engine.position_state == POSITION_CLOSED
    assert engine.exit_reason == EXIT_TRAILING_STOP_PROFIT
    assert any(e["event_type"] == "SIGNAL_EXITED" for e in events_5)

    # Get Summary State
    summary = engine.get_state_summary()
    assert summary["targets"]["tp1"] is True
    assert summary["targets"]["tp2"] is True
    assert summary["targets"]["tp3"] is False
    assert summary["exit_reason"] == EXIT_TRAILING_STOP_PROFIT
    assert summary["is_win"] is True  # Profitable exit via trailing stop after TP1/TP2

    # Step 6: Consistency Guard Test — Assert Telegram Message Rejection if TP3 claimed
    valid_telegram_msg = (
        "🛡️ <b>XAUUSD Signal SIG_AUG28_4581 Trade Closed</b>\n"
        "Exit Reason: Protective Trailing Stop @ $4,592.09\n"
        "Final Outcome: PROFITABLE EXIT (TP1/TP2 Locked)\n"
        "TP3 Reached: FALSE"
    )
    # Must pass without raising
    assert_telegram_message_consistency(valid_telegram_msg, summary)

    invalid_telegram_msg = (
        "🏆 <b>XAUUSD Signal SIG_AUG28_4581 FINAL TP3 HIT!</b>\n"
        "Target 3 reached @ $4,642.14."
    )
    # Must fail with ValueError
    with pytest.raises(ValueError, match="Consistency Assertion Violation"):
        assert_telegram_message_consistency(invalid_telegram_msg, summary)
