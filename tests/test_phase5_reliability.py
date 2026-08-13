"""
Comprehensive Pytest Suite for GoldBot Phase 5 Production Reliability & Safety Architecture.
"""

import pytest
from datetime import datetime, timezone

from advanced.data_reconciler import reconcile_market_feeds
from advanced.watchdog import publish_worker_heartbeat, get_watchdog_status
from advanced.circuit_breaker import (
    get_circuit_breaker_status, trip_circuit_breaker, reset_circuit_breaker,
    STATE_ARMED, STATE_TRIPPED, STATE_COOLDOWN
)
from advanced.learning_router import submit_learning_candidate, get_learning_router_status
from advanced.observability import log_event, dispatch_alert, get_recent_events
from advanced.adv_executor import evaluate_execution_eligibility, EXEC_MODE_PAPER, EXEC_MODE_LIVE
from advanced.contract import SignalContract
from news_guard import get_news_feed_health


def test_dual_feed_reconciler_aligned():
    frames = {
        "live_price": 2700.0,
        "1h": {"df": None, "source": "gold-api.com", "stale": False}
    }
    import pandas as pd
    frames["1h"]["df"] = pd.DataFrame({"Close": [2701.0, 2700.5]})

    recon = reconcile_market_feeds("XAU/USD", frames, [])
    assert recon["status"] in ("ALIGNED", "SINGLE_SOURCE", "DEGRADED")
    assert recon["execution_allowed"] is True
    assert recon["divergence_pct"] < 0.50


def test_dual_feed_reconciler_divergent():
    frames = {
        "live_price": 2700.0,
        "1h": {"df": None, "source": "yfinance", "stale": False}
    }
    import pandas as pd
    frames["1h"]["df"] = pd.DataFrame({"Close": [2750.0, 2750.0]})  # > 1.8% divergence!

    recon = reconcile_market_feeds("XAU/USD", frames, [])
    assert recon["status"] == "DIVERGENT"
    assert recon["execution_allowed"] is False
    assert recon["divergence_pct"] > 0.50


def test_watchdog_heartbeat():
    publish_worker_heartbeat(subsystem="test_worker")
    status = get_watchdog_status()
    assert status["is_alive"] is True
    assert status["status"] == "HEALTHY"


def test_circuit_breaker_lifecycle():
    # 1. Re-arm
    reset_circuit_breaker(user_override=True)
    cb1 = get_circuit_breaker_status()
    assert cb1["state"] == STATE_ARMED
    assert cb1["is_execution_allowed"] is True

    # 2. Trip
    trip_circuit_breaker("TEST_DRAWDOWN", "Simulated daily drawdown limit exceeded")
    cb2 = get_circuit_breaker_status()
    assert cb2["state"] == STATE_TRIPPED
    assert cb2["is_execution_allowed"] is False

    # 3. Reset
    reset_circuit_breaker()
    cb3 = get_circuit_breaker_status()
    assert cb3["state"] == STATE_ARMED


def test_learning_statistical_gate():
    # Submit candidate below sample floor (10 < 20)
    c1 = submit_learning_candidate("Rule 1", "strategy", sample_size=10, win_rate_pct=65.0)
    assert c1["state"] == "VALIDATING"
    assert c1["is_active"] is False

    # Submit candidate with sample >= 20 and win_rate >= 55%
    c2 = submit_learning_candidate("Rule 2", "strategy", sample_size=25, win_rate_pct=60.0)
    assert c2["state"] == "ACTIVE"
    assert c2["is_active"] is True

    status = get_learning_router_status()
    assert status["min_sample_size_required"] == 20


def test_observability_event_logging():
    evt = log_event("TEST_EVENT", "WARNING", "Observability test event message", subsystem="test")
    assert evt["event_type"] == "TEST_EVENT"
    assert evt["severity"] == "WARNING"

    events = get_recent_events(limit=10)
    assert events["count"] > 0


def test_hard_paper_live_interlock(monkeypatch):
    reset_circuit_breaker()
    contract = SignalContract(
        signal_id="test_sig_001",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="TRADE",
        entry_low=2700.0,
        entry_high=2702.0,
        stop_loss=2685.0,
        target_1=2720.0,
        target_2=2735.0,
        target_3=2750.0,
        reward_risk=2.0,
        setup_quality=75.0,
        directional_agreement=70.0,
        source="unified"
    )

    # In default PAPER mode, eligibility succeeds
    monkeypatch.setenv("ADV_LIVE_EXECUTION_ENABLED", "false")
    ok, code, reason, _ = evaluate_execution_eligibility(contract)
    assert ok is True
    assert code == "APPROVED"


def test_news_feed_health():
    nh = get_news_feed_health()
    assert nh["status"] in ("NEWS_HEALTHY", "NEWS_DEGRADED", "NEWS_STALE", "NEWS_UNAVAILABLE")
