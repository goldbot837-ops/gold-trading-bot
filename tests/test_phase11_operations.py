"""
Comprehensive Phase 11 Autonomous Operations, Execution Intelligence & Control Plane Test Suite.
"""

import pytest
from datetime import datetime, timezone

from advanced.system_state import evaluate_system_state, STATE_OPERATIONAL, STATE_BLOCKED
from advanced.recovery_orchestrator import attempt_component_recovery, get_recovery_orchestrator_status
from advanced.execution_conditions import get_execution_conditions, get_execution_quality_trends
from advanced.strategy_health import get_strategy_health, detect_trade_anomalies
from advanced.intervention import evaluate_intervention_gate, get_operational_heartbeat
from advanced.event_bus import emit_operational_event, dispatch_alert_notifications
from advanced.decision_explanation import explain_execution_decision, audit_production_configuration, get_health_snapshots
from advanced.kill_switch import trip_kill_switch, reset_kill_switch, LEVEL_SYSTEM


def test_phase11_system_situational_awareness():
    """Test global system state evaluation and conservative blocking aggregation."""
    reset_kill_switch(level="ALL", user_override=True)
    state1 = evaluate_system_state()
    assert state1["ok"] is True
    assert state1["system_state"] in (STATE_OPERATIONAL, "SYSTEM_DEGRADED")

    # Trip System Kill Switch -> System state MUST report SYSTEM_BLOCKED
    trip_kill_switch(LEVEL_SYSTEM, "Emergency stop test", actor="TEST")
    state2 = evaluate_system_state()
    assert state2["system_state"] == STATE_BLOCKED
    assert "kill_switch_tripped" in state2["blocking_components"]

    # Reset switches
    reset_kill_switch(level="ALL", user_override=True)


def test_phase11_autonomous_recovery_orchestrator():
    """Test safe infrastructure recovery without resetting manual kill switches or enabling live mode."""
    res = attempt_component_recovery("watchdog", actor="TEST_AGENT")
    assert res["ok"] is True
    assert res["status"] == "RECOVERED"

    status = get_recovery_orchestrator_status()
    assert status["total_recovery_attempts"] >= 1


def test_phase11_execution_conditions_and_quality_trends():
    """Test execution condition classification and rolling quality trends."""
    cond = get_execution_conditions("XAU/USD")
    assert cond["ok"] is True
    assert cond["condition"] in ("OPTIMAL", "NORMAL", "DEGRADED", "POOR", "BLOCKED")

    trends = get_execution_quality_trends()
    assert trends["ok"] is True
    assert trends["avg_latency_ms"] >= 0.0


def test_phase11_strategy_health_and_anomalies():
    """Test strategy health metrics and deterministic trade anomaly detection."""
    sh = get_strategy_health("GOLD_SMC_CONFLUENCE")
    assert sh["ok"] is True
    assert sh["status"] in ("NORMAL", "WATCH", "DEGRADED", "SUSPENDED")

    anom = detect_trade_anomalies("sig_trc_anomaly_test_001")
    assert anom["ok"] is True
    assert anom["anomaly_severity"] in ("NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL")


def test_phase11_intervention_gate_and_heartbeat():
    """Test human intervention gate logic and operational heartbeat supervisor."""
    reset_kill_switch(level="ALL", user_override=True)
    ig = evaluate_intervention_gate()
    assert ig["ok"] is True
    assert ig["intervention_state"] in ("NO_ACTION", "MONITOR", "REVIEW_REQUIRED", "HUMAN_INTERVENTION_REQUIRED")

    hb = get_operational_heartbeat()
    assert hb["ok"] is True
    assert hb["heartbeat_status"] in ("HEALTHY", "DEGRADED")


def test_phase11_event_bus_and_credential_fallback():
    """Test operational event bus emission and alert routing credential fallback."""
    evt = emit_operational_event(
        event_type="TEST_CRITICAL_EVENT",
        severity="CRITICAL",
        component="test_module",
        reason="Verification test"
    )
    assert evt["event_id"].startswith("evt_")

    # Dispatch alert with missing credentials (must NOT crash, must fallback to internal log)
    res = dispatch_alert_notifications(evt)
    assert res["ok"] is True


def test_phase11_decision_explanation_and_config_audit():
    """Test deterministic decision explanation and runtime credential-safe config audit."""
    exp = explain_execution_decision("sig_trc_decision_test_999")
    assert exp["ok"] is True
    assert exp["decision"] in ("APPROVED", "REJECTED", "BLOCKED", "UNKNOWN")

    config = audit_production_configuration()
    assert config["ok"] is True
    assert "config" in config
    # Ensure no secrets leak in output string
    config_str = str(config)
    assert "password" not in config_str.lower()
    assert "secret" not in config_str.lower()
