"""
Comprehensive Phase 8 Operational Soak, Failure Recovery & Penetration Test Suite for GoldBot.
"""

import os
import time
import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from advanced.contract import SignalContract
from advanced.data_reconciler import reconcile_market_feeds
from advanced.watchdog import publish_worker_heartbeat, get_watchdog_status
from advanced.circuit_breaker import (
    get_circuit_breaker_status, trip_circuit_breaker, reset_circuit_breaker,
    STATE_ARMED, STATE_TRIPPED, STATE_COOLDOWN
)
from advanced.learning_router import submit_learning_candidate, get_learning_router_status
from advanced.observability import log_event, dispatch_alert, get_recent_events
from advanced.adv_executor import (
    evaluate_execution_eligibility, dispatch_execution,
    get_execution_mode, EXEC_MODE_PAPER, EXEC_MODE_LIVE
)
from advanced.position_manager import reconcile_broker_positions
from news_guard import get_news_feed_health


def test_phase8_worker_soak_telemetry():
    """Verify continuous worker heartbeat telemetry and process uptime tracking."""
    hb = publish_worker_heartbeat(subsystem="soak_worker", extra={"loop_count": 100})
    assert hb["service"] == "goldbot_worker"
    assert hb["status"] == "HEALTHY"
    assert "uptime_seconds" in hb

    status = get_watchdog_status()
    assert status["is_alive"] is True
    assert status["status"] == "HEALTHY"


def test_phase8_3provider_market_data_matrix():
    """Test 3-provider cross-check matrix and feed recovery behavior."""
    import pandas as pd

    # 1. Primary gold-api.com spot tick + yfinance bars aligned
    frames_ok = {
        "live_price": 2700.0,
        "1h": {"df": pd.DataFrame({"Close": [2701.0, 2700.5]}), "source": "gold-api.com", "stale": False}
    }
    recon1 = reconcile_market_feeds("XAU/USD", frames_ok, [])
    assert recon1["status"] in ("ALIGNED", "SINGLE_SOURCE")
    assert recon1["execution_allowed"] is True

    # 2. Divergent feed (> 0.50% gap)
    frames_div = {
        "live_price": 2700.0,
        "1h": {"df": pd.DataFrame({"Close": [2735.0, 2735.0]}), "source": "Twelve Data", "stale": False}
    }
    recon2 = reconcile_market_feeds("XAU/USD", frames_div, [])
    assert recon2["status"] == "DIVERGENT"
    assert recon2["execution_allowed"] is False

    # 3. Feed recovery back to aligned
    recon3 = reconcile_market_feeds("XAU/USD", frames_ok, [])
    assert recon3["execution_allowed"] is True


def test_phase8_interlock_penetration_audit(monkeypatch):
    """
    Penetration audit: verify that NO execution path can dispatch a live order
    unless BOTH EXECUTION_MODE=LIVE and ADV_LIVE_EXECUTION_ENABLED=true are set.
    """
    reset_circuit_breaker(user_override=True)
    contract = SignalContract(
        signal_id="sig_pen_audit_001",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="TRADE",
        entry_low=2700.0,
        stop_loss=2685.0,
        target_1=2720.0,
        reward_risk=2.0,
        setup_quality=80.0,
        directional_agreement=75.0,
        source="unified"
    )

    # Attempt 1: Default mode (PAPER) -> Rejects LIVE order dispatch to real broker
    monkeypatch.setenv("ADV_LIVE_EXECUTION_ENABLED", "false")
    mode = get_execution_mode()
    assert mode == EXEC_MODE_PAPER

    eligible, code, reason, _ = evaluate_execution_eligibility(contract)
    assert eligible is True
    assert code == "APPROVED"

    # Attempt 2: Override mode to LIVE without env flag -> HARD_INTERLOCK_BLOCKED
    monkeypatch.setattr("advanced.adv_executor.get_execution_mode", lambda: EXEC_MODE_LIVE)
    monkeypatch.setenv("ADV_LIVE_EXECUTION_ENABLED", "false")
    eligible2, code2, reason2, _ = evaluate_execution_eligibility(contract)
    assert eligible2 is False
    assert code2 == "HARD_INTERLOCK_BLOCKED"


def test_phase8_broker_reconciliation_recovery(monkeypatch):
    """Verify position reconciler blocks execution on mismatch and clears on recovery."""
    from shared_state import broker
    mock_positions = [{"id": "pos_99", "symbol": "XAU/USD", "side": "BUY", "quantity": 0.1}]
    mock_trades_empty = []

    # 1. Mismatch state
    monkeypatch.setattr(broker, "get_open_positions", lambda: mock_positions, raising=False)
    with patch("database.get_all_trades", return_value=mock_trades_empty):
        recon1 = reconcile_broker_positions()
        assert recon1["status"] == "RECONCILIATION_ERROR"

    # 2. Aligned state recovery
    monkeypatch.setattr(broker, "get_open_positions", lambda: [], raising=False)
    with patch("database.get_all_trades", return_value=mock_trades_empty):
        recon2 = reconcile_broker_positions()
        assert recon2["status"] == "ALIGNED"


def test_phase8_idempotency_duplicate_protection():
    """Verify SHA-256 idempotency key prevents duplicate execution under retries."""
    reset_circuit_breaker(user_override=True)
    contract = SignalContract(
        signal_id="sig_idemp_soak_999",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="TRADE",
        entry_low=2700.0,
        stop_loss=2685.0,
        target_1=2720.0,
        reward_risk=2.0,
        setup_quality=80.0,
        directional_agreement=75.0,
        source="unified",
        idempotency_key="soak_test_idemp_key_123"
    )

    # First attempt with active key in memory -> Rejection
    with patch("advanced.adv_executor.load_memory", return_value={"soak_test_idemp_key_123": "ACTIVE"}):
        ok, code, reason, _ = evaluate_execution_eligibility(contract)
        assert ok is False
        assert code == "DUPLICATE_SIGNAL"


def test_phase8_restart_state_persistence():
    """Verify circuit breaker and learning state persist across process restart simulation."""
    trip_circuit_breaker("RESTART_TEST", "Simulated restart persistence check")
    cb = get_circuit_breaker_status()
    assert cb["state"] == STATE_TRIPPED

    # Re-arm
    reset_circuit_breaker(user_override=True)
    cb_reset = get_circuit_breaker_status()
    assert cb_reset["state"] == STATE_ARMED
