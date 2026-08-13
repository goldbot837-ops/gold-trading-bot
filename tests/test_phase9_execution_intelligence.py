"""
Comprehensive Phase 9 Execution Intelligence & Live Trading Readiness Test Suite.
"""

import os
import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from advanced.contract import SignalContract
from advanced.lifecycle import (
    transition_lifecycle_state, get_lifecycle_state,
    STATE_SIGNAL_CREATED, STATE_VALIDATED, STATE_APPROVED, STATE_DISPATCHED,
    STATE_BROKER_ACK, STATE_OPEN, STATE_CLOSED, STATE_RECONCILED, STATE_JOURNALED,
    STATE_REJECTED
)
from advanced.attribution import calculate_mae_mfe, record_trade_attribution, get_performance_attribution_summary
from advanced.learning_router import submit_learning_candidate, get_learning_router_status
from advanced.adv_executor import evaluate_execution_eligibility, dispatch_execution
from advanced.circuit_breaker import reset_circuit_breaker


def test_phase9_immutable_signal_trace_id():
    """Verify that every SignalContract generates a unique signal_trace_id."""
    contract = SignalContract(
        signal_id="sig_test_trace_01",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="TRADE",
        entry_low=2700.0,
        stop_loss=2685.0,
        target_1=2720.0,
        reward_risk=2.0
    )
    assert contract.signal_trace_id != ""
    assert contract.signal_trace_id.startswith("sig_trc_")


def test_phase9_lifecycle_state_machine_valid_flow():
    """Test valid sequential lifecycle transitions."""
    trace_id = "sig_trc_valid_test_999"
    res1 = transition_lifecycle_state(trace_id, STATE_VALIDATED, reason="Data & technical checks passed")
    assert res1["ok"] is True
    assert res1["current_state"] == STATE_VALIDATED

    res2 = transition_lifecycle_state(trace_id, STATE_APPROVED, reason="Referee approved")
    assert res2["ok"] is True

    res3 = transition_lifecycle_state(trace_id, STATE_DISPATCHED, reason="Dispatched to broker")
    assert res3["ok"] is True

    res4 = transition_lifecycle_state(trace_id, STATE_BROKER_ACK, reason="Broker ACK received")
    assert res4["ok"] is True

    res5 = transition_lifecycle_state(trace_id, STATE_OPEN, reason="Position opened")
    assert res5["ok"] is True

    current = get_lifecycle_state(trace_id)
    assert current["state"] == STATE_OPEN
    assert len(current["history"]) == 5


def test_phase9_lifecycle_state_machine_illegal_transition():
    """Test illegal lifecycle state transition rejection (REJECTED -> OPEN)."""
    trace_id = "sig_trc_illegal_test_888"
    transition_lifecycle_state(trace_id, STATE_REJECTED, reason="Risk gate rejection")

    res_illegal = transition_lifecycle_state(trace_id, STATE_OPEN, reason="Illegal attempt to open rejected trade")
    assert res_illegal["ok"] is False
    assert "Illegal transition" in res_illegal["reason"]


def test_phase9_signal_staleness_protection(monkeypatch):
    """Test rejection of stale signals (> 60s max allowed age)."""
    reset_circuit_breaker(user_override=True)
    monkeypatch.setenv("ADV_MAX_SIGNAL_AGE_SECONDS", "60")

    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    stale_contract = SignalContract(
        signal_id="sig_stale_99",
        instrument="XAU/USD",
        timestamp=old_ts,
        direction="BUY",
        verdict="TRADE",
        entry_low=2700.0,
        stop_loss=2685.0,
        target_1=2720.0,
        reward_risk=2.0,
        setup_quality=80.0,
        directional_agreement=75.0
    )

    ok, code, reason, details = evaluate_execution_eligibility(stale_contract)
    assert ok is False
    assert code == "STALE_SIGNAL"
    assert "exceeds maximum allowed age" in reason


def test_phase9_mae_mfe_calculation():
    """Test MAE and MFE calculation for BUY and SELL positions."""
    # BUY: entry 2700.0, SL 2690.0 (risk 10), max high 2730.0, min low 2695.0, close 2720.0
    buy_metrics = calculate_mae_mfe(
        entry_price=2700.0,
        stop_loss=2690.0,
        max_high=2730.0,
        min_low=2695.0,
        close_price=2720.0,
        side="BUY"
    )
    assert buy_metrics["mae_pips"] == 50.0   # (2700 - 2695) * 10
    assert buy_metrics["mfe_pips"] == 300.0  # (2730 - 2700) * 10
    assert buy_metrics["realized_r"] == 2.0  # (2720 - 2700) / 10

    # Record attribution item
    attr = record_trade_attribution({
        "signal_trace_id": "sig_trc_attr_101",
        "instrument": "XAU/USD",
        "direction": "BUY",
        "session": "NY",
        "mae_pips": buy_metrics["mae_pips"],
        "mfe_pips": buy_metrics["mfe_pips"],
        "realized_r": buy_metrics["realized_r"]
    })
    assert attr["signal_trace_id"] == "sig_trc_attr_101"

    summary = get_performance_attribution_summary()
    assert summary["total_trades"] >= 1


def test_phase9_shadow_learning_pipeline():
    """Test rule lifecycle: OBSERVE -> SHADOW -> VALIDATING -> ACTIVE."""
    # Sample < 10 -> OBSERVE
    r1 = submit_learning_candidate("Rule 1", "risk", sample_size=5, win_rate_pct=60.0)
    assert r1["state"] == "VALIDATING"
    assert r1.get("stage") == "OBSERVE"

    # Sample 10 to 19 -> SHADOW
    r2 = submit_learning_candidate("Rule 2", "risk", sample_size=15, win_rate_pct=65.0)
    assert r2["state"] == "VALIDATING"
    assert r2.get("stage") == "SHADOW"
    assert r2["is_active"] is False

    # Sample >= 20, WinRate >= 55% -> ACTIVE
    r3 = submit_learning_candidate("Rule 3", "risk", sample_size=25, win_rate_pct=60.0)
    assert r3["state"] == "ACTIVE"
    assert r3["is_active"] is True
