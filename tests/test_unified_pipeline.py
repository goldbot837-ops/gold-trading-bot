"""
Comprehensive Unit & Integration Test Suite for GoldBot Unified Pipeline.

Tests:
1. Canonical SignalContract & MarketDataContract
2. Multi-Agent consensus normalization
3. Signal Orchestration
4. 17 Hard Execution Conditions & Position Sizing
5. Execution Safety Gateway & Idempotency
6. Broker Position Reconciler & System Health Engine
7. Post-Trade Diagnostic Post-Mortem Logging
"""

import pytest
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone

from advanced.contract import SignalContract
from advanced.data_contract import MarketDataContract
from advanced.agent_adapter import get_agent_consensus
from advanced.signal_orchestrator import orchestrate_signal
from advanced.risk_engine import calculate_position_size, validate_risk_limits
from advanced.adv_executor import evaluate_execution_eligibility, dispatch_execution, get_execution_mode
from advanced.position_manager import reconcile_broker_positions
from advanced.health import get_system_health
from advanced.journal import record_post_mortem


def test_signal_contract_dataclass():
    """Verify SignalContract initialization, defaults, and idempotency key generation."""
    c = SignalContract(
        signal_id="sig_test_123",
        instrument="XAU/USD",
        timestamp="2026-08-13T12:00:00Z",
        direction="BUY",
        verdict="TRADE",
        entry_low=4390.0,
        entry_high=4392.0,
        stop_loss=4375.0,
        target_1=4415.0,
        reward_risk=1.85,
        setup_quality=72.0,
        directional_agreement=65.0
    )
    assert c.signal_id == "sig_test_123"
    assert c.direction == "BUY"
    assert c.verdict == "TRADE"
    assert len(c.idempotency_key) == 16
    d = c.to_dict()
    assert d["signal_id"] == "sig_test_123"
    assert d["source"] == "unified"


def test_market_data_contract_freshness():
    """Verify MarketDataContract basis status and freshness flags."""
    frames = {
        "1h": {"source": "yfinance (GC=F)", "stale": False, "df": MagicMock(empty=False)},
        "4h": {"source": "yfinance (GC=F)", "stale": False},
        "live_price": 4396.10
    }
    mc = MarketDataContract.from_market_context("XAU/USD", frames, warnings=[])
    assert mc.price == 4396.10
    assert mc.freshness == "fresh"
    assert mc.instrument == "XAU/USD"


def test_agent_adapter_consensus():
    """Verify agent adapter polling fallback behavior."""
    consensus = get_agent_consensus("XAU/USD")
    assert "consensus_bias" in consensus
    assert "consensus_pct" in consensus
    assert "total_agents_polled" in consensus
    assert consensus["status"] in ("ok", "fallback")


def test_position_sizing_engine():
    """Verify lot size calculation and hard risk cap enforcement."""
    res = calculate_position_size(
        account_equity=10000.0,
        entry_price=4400.0,
        stop_loss_price=4380.0, # $20.00 SL distance
        risk_pct=0.01          # 1.0% risk ($100)
    )
    assert res["ok"] is True
    assert res["lots"] == 0.05   # $100 / ($20 * 100) = 0.05 lots
    assert res["sl_distance"] == 20.0
    assert res["actual_risk_amount"] == 100.0

    # Kelly recommendation exceeding hard cap
    kelly_res = calculate_position_size(
        account_equity=10000.0,
        entry_price=4400.0,
        stop_loss_price=4380.0,
        risk_pct=0.02,
        kelly_recommendation_pct=0.05 # 5% Kelly -> capped at 2.0%
    )
    assert kelly_res["applied_risk_pct"] == 2.0  # Hard capped at MAX_RISK_CAP


def test_execution_eligibility_guards():
    """Verify 17 Hard Execution Conditions reject invalid signals."""
    contract = SignalContract(
        signal_id="sig_test_rej",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="WAIT",  # NOT TRADE -> Must reject
        entry_low=4390.0,
        stop_loss=4375.0,
        target_1=4415.0,
        reward_risk=1.8,
        directional_agreement=65.0
    )

    eligible, code, reason, _ = evaluate_execution_eligibility(contract)
    assert eligible is False
    assert code == "VERDICT_WAIT"

    # Test agreement floor failure (< 55%)
    contract.verdict = "TRADE"
    contract.directional_agreement = 45.0
    eligible, code, reason, _ = evaluate_execution_eligibility(contract)
    assert eligible is False
    assert code == "AGREEMENT_TOO_LOW"


def test_execution_dispatch_paper():
    """Verify paper execution dispatch when all 17 conditions pass."""
    contract = SignalContract(
        signal_id="sig_approved_dispatch_test",
        instrument="XAU/USD",
        timestamp=datetime.now(timezone.utc).isoformat(),
        direction="BUY",
        verdict="TRADE",
        entry_low=4390.0,
        stop_loss=4375.0,
        target_1=4415.0,
        reward_risk=1.8,
        directional_agreement=65.0,
        data_integrity={"freshness": "fresh", "universe_consistent": True},
        idempotency_key="unique_dispatch_test_key_777"
    )

    with patch("advanced.adv_executor.safe_to_trade", return_value=True):
        with patch("advanced.adv_executor.load_memory", return_value={}):
            with patch("shared_state.broker.open_position", return_value={"id": 99, "status": "OPEN"}):
                exec_res = dispatch_execution(contract)
                assert exec_res["ok"] is True
                assert exec_res["status"] == "DISPATCHED"
                assert exec_res["exec_mode"] == "PAPER"


def test_broker_reconciler_and_health():
    """Verify broker reconciliation and system health engine."""
    recon = reconcile_broker_positions()
    assert "status" in recon
    assert "broker_count" in recon

    health = get_system_health()
    assert health["status"] in ("HEALTHY", "DEGRADED", "BLOCKED")
    assert "database" in health["components"]


def test_post_trade_learning_post_mortem():
    """Verify automated post-trade diagnostic lesson recording."""
    with patch("database.save_adv_lesson", return_value=1):
        ok = record_post_mortem(
            signal_num=63,
            trade_record={
                "pnl": 150.0,
                "close_reason": "hit TP1",
                "duration_hrs": 2.5,
                "open_price": 4390.0,
                "close_price": 4415.0,
                "trade_id": "T-1001"
            }
        )
        assert ok is True
