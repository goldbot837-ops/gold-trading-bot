"""
Comprehensive Phase 10 Execution Integrity, Recovery, Forensic Audit & Autonomous Operations Test Suite.
"""

import pytest
from datetime import datetime, timezone
from unittest.mock import patch

from advanced.execution_broker import CanonicalOrderRequest, ExecutionResponse, execution_broker
from advanced.execution_recovery import (
    transition_recovery_state, get_recovery_status, reconcile_order_execution,
    REC_NORMAL, REC_DISPATCHING, REC_ACK_PENDING, REC_RECONCILING, REC_RECOVERED, REC_BLOCKED
)
from advanced.kill_switch import (
    get_kill_switch_status, trip_kill_switch, reset_kill_switch,
    LEVEL_SYSTEM, LEVEL_BROKER, STATE_ARMED, STATE_TRIPPED
)
from advanced.replay import append_audit_event, get_audit_trail, replay_trade_lifecycle
from advanced.contract import SignalContract
from advanced.adv_executor import evaluate_execution_eligibility
from advanced.health import get_system_health


def test_phase10_broker_abstraction_normalization():
    """Verify canonical order submission and normalized ExecutionResponse format."""
    req = CanonicalOrderRequest(
        signal_trace_id="sig_trc_broker_test_001",
        instrument="XAU/USD",
        side="BUY",
        order_type="MARKET",
        quantity_lots=0.1,
        requested_price=2700.0,
        stop_loss=2685.0,
        take_profit=2720.0,
        idempotency_key="idemp_broker_test_001"
    )
    res = execution_broker.submit_order(req)
    assert res.ok is True
    assert res.status == "FILLED"
    assert res.broker == "PAPER_BROKER"
    assert res.signal_trace_id == "sig_trc_broker_test_001"
    assert res.latency_ms >= 0.0


def test_phase10_recovery_state_machine():
    """Test execution recovery state machine transitions and illegal transition rejection."""
    trace_id = "sig_trc_rec_test_777"
    r1 = transition_recovery_state(trace_id, REC_DISPATCHING, reason="Order dispatching")
    assert r1["ok"] is True

    r2 = transition_recovery_state(trace_id, REC_ACK_PENDING, reason="Awaiting ACK")
    assert r2["ok"] is True

    r3 = transition_recovery_state(trace_id, REC_NORMAL, reason="ACK received")
    assert r3["ok"] is True

    # Test illegal transition from NORMAL directly to ACK_PENDING
    r_illegal = transition_recovery_state(trace_id, REC_ACK_PENDING, reason="Illegal step")
    assert r_illegal["ok"] is False


def test_phase10_hierarchical_kill_switch_blocking():
    """Test that tripping ANY hierarchical kill switch level blocks execution gateway."""
    reset_kill_switch(level="ALL", user_override=True)
    status_before = get_kill_switch_status()
    assert status_before["is_execution_allowed"] is True

    # Trip BROKER level
    trip_kill_switch(LEVEL_BROKER, "Broker disconnect timeout", actor="WATCHDOG")
    status_after = get_kill_switch_status()
    assert status_after["is_execution_allowed"] is False

    contract = SignalContract(
        signal_id="sig_ks_test_99",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="TRADE",
        entry_low=2700.0,
        stop_loss=2685.0,
        target_1=2720.0,
        reward_risk=2.0,
        setup_quality=80.0,
        directional_agreement=75.0
    )

    ok, code, reason, _ = evaluate_execution_eligibility(contract)
    assert ok is False
    assert code == "KILL_SWITCH_TRIPPED"

    # Reset switches
    reset_kill_switch(level="ALL", user_override=True)


def test_phase10_forensic_audit_trail_and_replay():
    """Test append-only forensic audit trail and trade replay timeline reconstruction."""
    trace_id = "sig_trc_replay_test_100"
    append_audit_event(trace_id, "SIGNAL_GENERATED", {"instrument": "XAU/USD", "direction": "BUY"})
    append_audit_event(trace_id, "REFEREE_APPROVED", {"setup_quality": 85.0})
    append_audit_event(trace_id, "ORDER_DISPATCHED", {"lots": 0.1, "entry": 2700.0})
    append_audit_event(trace_id, "POSITION_CLOSED", {"realized_r": 2.1, "pnl": 210.0})

    audit = get_audit_trail(trace_id)
    assert audit["event_count"] == 4

    replay = replay_trade_lifecycle(trace_id)
    assert replay["ok"] is True
    assert replay["status"] == "RECONSTRUCTED"
    assert len(replay["timeline"]) == 4


def test_phase10_upgraded_health_aggregator():
    """Verify aggregated health includes kill_switch and execution_broker components."""
    health = get_system_health()
    components = health["components"]
    assert "kill_switch" in components
    assert "execution_broker" in components
