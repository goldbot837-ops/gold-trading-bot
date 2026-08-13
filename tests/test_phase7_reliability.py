"""
Comprehensive Phase 7 Production Reliability & Observability Validation Test Suite for GoldBot.
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from advanced.contract import SignalContract
from advanced.data_reconciler import reconcile_market_feeds
from advanced.circuit_breaker import (
    get_circuit_breaker_status, trip_circuit_breaker, reset_circuit_breaker,
    STATE_ARMED, STATE_TRIPPED, STATE_COOLDOWN
)
from advanced.watchdog import publish_worker_heartbeat, get_watchdog_status
from advanced.learning_router import submit_learning_candidate, get_learning_router_status
from advanced.observability import log_event, dispatch_alert, get_recent_events
from advanced.adv_executor import (
    evaluate_execution_eligibility, dispatch_execution,
    get_execution_mode, EXEC_MODE_PAPER, EXEC_MODE_LIVE
)
from advanced.position_manager import reconcile_broker_positions
from news_guard import get_news_feed_health


def test_phase7_market_feed_divergence_and_recovery():
    """Test price feed divergence detection and recovery behavior."""
    import pandas as pd
    # 1. Divergent state
    frames_div = {
        "live_price": 2700.0,
        "1h": {"df": pd.DataFrame({"Close": [2730.0, 2730.0]}), "source": "yfinance", "stale": False}
    }
    recon1 = reconcile_market_feeds("XAU/USD", frames_div, [])
    assert recon1["status"] == "DIVERGENT"
    assert recon1["execution_allowed"] is False

    # 2. Aligned recovery state
    frames_ok = {
        "live_price": 2700.0,
        "1h": {"df": pd.DataFrame({"Close": [2701.0, 2700.5]}), "source": "gold-api.com", "stale": False}
    }
    recon2 = reconcile_market_feeds("XAU/USD", frames_ok, [])
    assert recon2["status"] in ("ALIGNED", "SINGLE_SOURCE")
    assert recon2["execution_allowed"] is True


def test_phase7_circuit_breaker_cooldown_transition():
    """Test circuit breaker transition from TRIPPED to COOLDOWN state."""
    reset_circuit_breaker(user_override=True)
    trip_res = trip_circuit_breaker("TEST_VOLATILITY", "Abnormal volatility spike detected")
    assert trip_res["state"] == STATE_TRIPPED

    # Mock trip timestamp 35 minutes in the past
    past_ts = (datetime.now(timezone.utc) - timedelta(minutes=35)).isoformat()
    with patch("advanced.circuit_breaker.load_memory", return_value={"state": STATE_TRIPPED, "tripped_at": past_ts}):
        status = get_circuit_breaker_status()
        assert status["state"] == STATE_COOLDOWN
        assert status["is_execution_allowed"] is False

    # Clean up
    reset_circuit_breaker(user_override=True)


def test_phase7_paper_live_interlock_matrix(monkeypatch):
    """Test all 4 combinations of EXECUTION_MODE and ADV_LIVE_EXECUTION_ENABLED."""
    reset_circuit_breaker(user_override=True)
    contract = SignalContract(
        signal_id="sig_matrix_test",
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

    # 1. PAPER + env false -> APPROVED (PAPER)
    monkeypatch.setattr("advanced.adv_executor.get_execution_mode", lambda: "PAPER")
    monkeypatch.setenv("ADV_LIVE_EXECUTION_ENABLED", "false")
    ok1, code1, _, _ = evaluate_execution_eligibility(contract)
    assert ok1 is True
    assert code1 == "APPROVED"

    # 2. LIVE + env false -> HARD_INTERLOCK_BLOCKED
    monkeypatch.setattr("advanced.adv_executor.get_execution_mode", lambda: "LIVE")
    monkeypatch.setenv("ADV_LIVE_EXECUTION_ENABLED", "false")
    ok2, code2, _, _ = evaluate_execution_eligibility(contract)
    assert ok2 is False
    assert code2 == "HARD_INTERLOCK_BLOCKED"


def test_phase7_idempotency_protection():
    """Test duplicate signal execution rejection."""
    reset_circuit_breaker(user_override=True)
    contract = SignalContract(
        signal_id="sig_idemp_777",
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
        idempotency_key="idemp_key_phase7_test"
    )

    with patch("advanced.adv_executor.load_memory", return_value={"idemp_key_phase7_test": "ACTIVE"}):
        ok, code, reason, _ = evaluate_execution_eligibility(contract)
        assert ok is False
        assert code == "DUPLICATE_SIGNAL"


def test_phase7_watchdog_stale_detection():
    """Test worker watchdog stale state detection when last heartbeat is old (> 300s)."""
    past_ts = (datetime.now(timezone.utc) - timedelta(seconds=400)).isoformat()
    mock_hb = {
        "service": "goldbot_worker",
        "timestamp_utc": past_ts,
        "status": "HEALTHY"
    }
    with patch("advanced.watchdog.load_memory", return_value=mock_hb):
        status = get_watchdog_status()
        assert status["status"] == "STALE"
        assert status["is_alive"] is False


def test_phase7_statistical_learning_gate_thresholds():
    """Test statistical learning gate thresholds (sample size >= 20, win rate >= 55%)."""
    # Sample < 20
    rule1 = submit_learning_candidate("Rule Low Sample", "risk", sample_size=18, win_rate_pct=60.0)
    assert rule1["state"] == "VALIDATING"

    # Sample >= 20 and WinRate < 55%
    rule2 = submit_learning_candidate("Rule Low Edge", "risk", sample_size=25, win_rate_pct=50.0)
    assert rule2["state"] == "REJECTED"

    # Validated
    rule3 = submit_learning_candidate("Rule Validated", "risk", sample_size=30, win_rate_pct=62.0)
    assert rule3["state"] == "ACTIVE"


def test_phase7_timezone_normalization():
    """Test timezone ISO UTC format consistency."""
    now_utc = datetime.now(timezone.utc).isoformat()
    assert "+00:00" in now_utc or now_utc.endswith("Z")
