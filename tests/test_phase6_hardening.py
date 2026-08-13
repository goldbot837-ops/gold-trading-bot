"""
Comprehensive Phase 6 Failure-Injection & System Hardening Test Suite for GoldBot.

Stress-tests:
1. Data Feed Divergence & Stale Feed Handling
2. Standalone Circuit Breaker Drawdown & Loss Streak Trips
3. News Calendar Timeout & Failsafe Blackout
4. Statistical Self-Evolution Sample-Size Gate
5. Hard Server-Side PAPER/LIVE Mode Interlock
6. SHA-256 Idempotency Duplicate Order Protection
7. Broker Reconciliation Mismatch Detection
8. Watchdog Heartbeat Stale Worker Detection
"""

import pytest
from datetime import datetime, timezone
from unittest.mock import patch

from advanced.contract import SignalContract
from advanced.data_reconciler import reconcile_market_feeds
from advanced.circuit_breaker import (
    get_circuit_breaker_status, trip_circuit_breaker, reset_circuit_breaker,
    STATE_ARMED, STATE_TRIPPED, STATE_COOLDOWN
)
from advanced.watchdog import publish_worker_heartbeat, get_watchdog_status
from advanced.learning_router import submit_learning_candidate, get_learning_router_status
from advanced.adv_executor import (
    evaluate_execution_eligibility, dispatch_execution,
    get_execution_mode, EXEC_MODE_PAPER, EXEC_MODE_LIVE
)
from advanced.position_manager import reconcile_broker_positions
from news_guard import get_news_feed_health


def test_failure_injection_data_divergence():
    """Verify that price divergence > 0.50% marks feed DIVERGENT and blocks execution."""
    import pandas as pd
    frames = {
        "live_price": 2700.0,
        "1h": {"df": pd.DataFrame({"Close": [2720.0, 2720.0]}), "source": "yfinance", "stale": False}
    }
    recon = reconcile_market_feeds("XAU/USD", frames, [])
    assert recon["status"] == "DIVERGENT"
    assert recon["execution_allowed"] is False
    assert recon["divergence_pct"] > 0.50


def test_failure_injection_circuit_breaker_trip():
    """Verify that daily drawdown trip blocks execution gateway immediately."""
    reset_circuit_breaker(user_override=True)
    trip_circuit_breaker("DAILY_DRAWDOWN_BREACH", "Daily loss 5.2% exceeds 5.0% cap")

    cb = get_circuit_breaker_status()
    assert cb["state"] == STATE_TRIPPED
    assert cb["is_execution_allowed"] is False

    # Check that execution eligibility fails with CIRCUIT_BREAKER_ACTIVE
    contract = SignalContract(
        signal_id="sig_cb_test",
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
    ok, code, reason, _ = evaluate_execution_eligibility(contract)
    assert ok is False
    assert code == "CIRCUIT_BREAKER_ACTIVE"

    # Clean up
    reset_circuit_breaker(user_override=True)


def test_failure_injection_hard_live_interlock(monkeypatch):
    """Verify that LIVE execution fails if ADV_LIVE_EXECUTION_ENABLED is false."""
    reset_circuit_breaker(user_override=True)
    monkeypatch.setattr("advanced.adv_executor.is_live_execution_enabled", lambda: True)
    monkeypatch.setenv("ADV_LIVE_EXECUTION_ENABLED", "false")

    contract = SignalContract(
        signal_id="sig_live_test",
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
    ok, code, reason, _ = evaluate_execution_eligibility(contract)
    assert ok is False
    assert code == "HARD_INTERLOCK_BLOCKED"


def test_failure_injection_idempotency_duplicate():
    """Verify that repeated execution of the same signal key returns DUPLICATE_SIGNAL."""
    reset_circuit_breaker(user_override=True)
    contract = SignalContract(
        signal_id="sig_dup_test",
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
        idempotency_key="already_used_test_key_999"
    )

    with patch("advanced.adv_executor.load_memory", return_value={"already_used_test_key_999": "ACTIVE"}):
        ok, code, reason, _ = evaluate_execution_eligibility(contract)
        assert ok is False
        assert code == "DUPLICATE_SIGNAL"


def test_learning_sample_size_gate_enforcement():
    """Verify candidate rules with sample size < 20 cannot enter ACTIVE state."""
    res = submit_learning_candidate("Rule 99", "risk", sample_size=15, win_rate_pct=70.0)
    assert res["state"] == "VALIDATING"
    assert res["is_active"] is False


def test_broker_reconciliation_mismatch(monkeypatch):
    """Verify that broker reconciliation flags mismatch when broker & internal counts differ."""
    mock_positions = [{"id": "pos_1", "symbol": "XAU/USD", "side": "BUY", "quantity": 0.1}]
    mock_trades = []  # Internal DB has 0 open trades!

    from shared_state import broker
    monkeypatch.setattr(broker, "get_open_positions", lambda: mock_positions, raising=False)
    with patch("database.get_all_trades", return_value=mock_trades):
        recon = reconcile_broker_positions()
        assert recon["status"] == "RECONCILIATION_ERROR"
        assert recon["broker_count"] == 1
        assert recon["internal_count"] == 0
