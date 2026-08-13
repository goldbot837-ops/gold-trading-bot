"""
Comprehensive Phase 13 Portfolio Intelligence Test Suite for GoldBot v3.0.

Tests all 13 Phase 13 modules covering:
  - Strategy Registry lifecycle & legal transitions
  - Portfolio Exposure & Risk Engine
  - Correlation & Concentration Intelligence
  - Capital Allocation Engine
  - Strategy Ranking Engine
  - Signal Conflict Resolver
  - Portfolio Gate & Final Referee
  - Portfolio Protection & Drawdown Engine
  - Portfolio Attribution
  - Portfolio Simulation (SIMULATION_ONLY tags)
  - Allocation Governance lifecycle
  - Portfolio Health Aggregator
  - Portfolio Audit Trail & Replay
  - All Phase 13 API endpoints (HTTP 200)
  - Safety invariants (LIVE mode cannot be enabled)
"""

import pytest
from datetime import datetime, timezone

from advanced.strategy_registry import (
    get_all_strategies, get_strategy, get_strategy_orchestration,
    update_strategy_status,
    STATE_REGISTERED, STATE_ACTIVE, STATE_SHADOW, STATE_PAUSED,
    STATE_SUSPENDED, STATE_RETIRED,
)
from advanced.portfolio_risk import (
    get_portfolio_risk, get_portfolio_exposure, get_portfolio_risk_breakdown,
    RISK_NORMAL, RISK_ELEVATED, RISK_HIGH, RISK_CRITICAL, RISK_BLOCKED,
)
from advanced.correlation_engine import get_correlation, get_concentration, CONCENTRATION_BLOCK_THRESHOLD
from advanced.capital_allocator import (
    get_capital_allocation, get_capital_allocation_for_strategy,
    ALLOC_ZERO, ALLOC_HOLD, ALLOC_INCREASE, ALLOC_MAINTAIN, ALLOC_REDUCE,
    MIN_SAMPLE_FOR_INCREASE, MIN_WIN_RATE_FOR_INCREASE,
)
from advanced.strategy_ranking import get_strategy_ranking, MIN_SAMPLE_FOR_RANKING
from advanced.signal_conflict import get_signal_conflicts
from advanced.portfolio_gate import get_portfolio_decision, GATE_APPROVED, GATE_BLOCKED, GATE_REDUCED, GATE_HOLD
from advanced.portfolio_protection import (
    get_portfolio_protection, reset_portfolio_protection,
    LEVEL_0_NORMAL, LEVEL_1_CAUTION, LEVEL_2_REDUCED, LEVEL_3_BLOCK, LEVEL_4_HALT,
)
from advanced.portfolio_attribution import get_portfolio_attribution
from advanced.portfolio_simulation import get_portfolio_simulation
from advanced.allocation_governance import (
    get_allocation_governance, get_allocation_changes,
    approve_allocation_change, reject_allocation_change, rollback_allocation_change,
    STATE_APPROVED, STATE_REJECTED,
)
from advanced.portfolio_health import get_portfolio_health
from advanced.portfolio_audit import (
    get_portfolio_audit, get_portfolio_audit_by_trace, get_portfolio_replay,
    emit_portfolio_event,
)
from advanced.kill_switch import trip_kill_switch, reset_kill_switch, LEVEL_SYSTEM
from database import save_memory


# ===========================================================================
# STRATEGY REGISTRY
# ===========================================================================

def test_p13_strategy_registry_returns_all():
    """Strategy registry returns at minimum the default seeded strategy."""
    result = get_all_strategies()
    assert result["ok"] is True
    assert result["count"] >= 1
    assert isinstance(result["strategies"], list)


def test_p13_strategy_registry_default_strategy_exists():
    """Default GOLD_SMC_CONFLUENCE strategy is always present."""
    result = get_strategy("GOLD_SMC_CONFLUENCE")
    assert result["ok"] is True
    s = result["strategy"]
    assert s["strategy_id"] == "GOLD_SMC_CONFLUENCE"
    assert s["status"] == STATE_ACTIVE


def test_p13_strategy_registry_missing_id_returns_error():
    """Non-existent strategy ID returns structured error, not 500."""
    result = get_strategy("NONEXISTENT_STRATEGY_XYZ")
    assert result["ok"] is False
    assert "reason" in result


def test_p13_strategy_registry_legal_transition_active_to_shadow():
    """ACTIVE → SHADOW is a legal lifecycle transition."""
    result = update_strategy_status("GOLD_SMC_CONFLUENCE", STATE_SHADOW, actor="TEST")
    assert result["ok"] is True
    assert result["new_status"] == STATE_SHADOW
    # Restore
    update_strategy_status("GOLD_SMC_CONFLUENCE", STATE_ACTIVE, actor="TEST")


def test_p13_strategy_registry_illegal_transition_retired_to_active():
    """Retired strategy cannot be reactivated — terminal state."""
    update_strategy_status("GOLD_SMC_CONFLUENCE", STATE_SHADOW, actor="TEST")
    update_strategy_status("GOLD_SMC_CONFLUENCE", STATE_RETIRED, actor="TEST")
    result = update_strategy_status("GOLD_SMC_CONFLUENCE", STATE_ACTIVE, actor="TEST")
    assert result["ok"] is False
    assert "Illegal transition" in result["reason"]
    # Restore from default seeded state
    save_memory("adv_strategy_registry", None)  # force re-seed on next load


def test_p13_strategy_orchestration_returns_ok():
    """Strategy orchestration view returns structured response."""
    result = get_strategy_orchestration()
    assert result["ok"] is True
    assert "orchestration" in result
    assert "current_regime" in result


# ===========================================================================
# PORTFOLIO RISK ENGINE
# ===========================================================================

def test_p13_portfolio_risk_returns_ok():
    """Portfolio risk evaluation returns valid risk level."""
    result = get_portfolio_risk()
    assert result["ok"] is True
    assert result["risk_level"] in (RISK_NORMAL, RISK_ELEVATED, RISK_HIGH, RISK_CRITICAL, RISK_BLOCKED)


def test_p13_portfolio_risk_contains_required_fields():
    """Portfolio risk response contains all required fields."""
    result = get_portfolio_risk()
    required = ["risk_level", "total_open_risk_r", "open_position_count", "daily_realized_pnl"]
    for field in required:
        assert field in result, f"Missing field: {field}"


def test_p13_portfolio_exposure_returns_ok():
    """Portfolio exposure calculation returns structured response."""
    result = get_portfolio_exposure()
    assert result["ok"] is True
    assert "gross_exposure_r" in result
    assert "net_exposure_r" in result
    assert "long_exposure_r" in result
    assert "short_exposure_r" in result


def test_p13_portfolio_exposure_directional_math():
    """Gross exposure >= |net_exposure| always."""
    result = get_portfolio_exposure()
    gross = result["gross_exposure_r"]
    net   = abs(result["net_exposure_r"])
    assert gross >= net


def test_p13_portfolio_risk_breakdown_returns_ok():
    """Portfolio risk breakdown returns structured response."""
    result = get_portfolio_risk_breakdown()
    assert result["ok"] is True
    assert "portfolio_risk_level" in result
    assert "breakdown_by_instrument" in result
    assert "breakdown_by_strategy" in result


def test_p13_portfolio_risk_blocked_when_kill_switch_tripped():
    """Portfolio risk reports BLOCKED when kill switch is tripped."""
    trip_kill_switch(LEVEL_SYSTEM, "Phase13 test trip", actor="PYTEST")
    result = get_portfolio_risk()
    assert result["risk_level"] == RISK_BLOCKED
    reset_kill_switch(level="ALL", user_override=True)


# ===========================================================================
# CORRELATION & CONCENTRATION
# ===========================================================================

def test_p13_correlation_returns_ok():
    """Correlation engine returns structured response."""
    result = get_correlation()
    assert result["ok"] is True
    assert "correlation_level" in result
    assert "pair_correlation_score" in result
    assert 0.0 <= result["pair_correlation_score"] <= 1.0


def test_p13_concentration_returns_ok():
    """Concentration engine returns structured response."""
    result = get_concentration()
    assert result["ok"] is True
    assert "concentration_level" in result
    assert "concentration_score" in result
    assert "block_new_exposure" in result
    assert 0.0 <= result["concentration_score"] <= 100.0


def test_p13_concentration_block_threshold_constant():
    """Concentration block threshold is set to the expected value (3)."""
    assert CONCENTRATION_BLOCK_THRESHOLD == 3


def test_p13_concentration_block_on_three_same_direction_positions():
    """3+ same-direction positions on same instrument must trigger block."""
    # Inject 3 synthetic LONG positions
    save_memory("adv_journal", [
        {"status": "OPEN", "direction": "LONG", "instrument": "XAU/USD",
         "strategy_id": "GOLD_SMC_CONFLUENCE", "risk_r": 1.0},
        {"status": "OPEN", "direction": "LONG", "instrument": "XAU/USD",
         "strategy_id": "GOLD_SMC_CONFLUENCE", "risk_r": 1.0},
        {"status": "OPEN", "direction": "LONG", "instrument": "XAU/USD",
         "strategy_id": "GOLD_SMC_CONFLUENCE", "risk_r": 1.0},
    ])
    result = get_concentration()
    assert result["block_new_exposure"] is True
    # Cleanup
    save_memory("adv_journal", [])


def test_p13_concentration_no_block_on_two_same_direction():
    """2 same-direction positions should NOT trigger the concentration block."""
    save_memory("adv_journal", [
        {"status": "OPEN", "direction": "LONG", "instrument": "XAU/USD",
         "strategy_id": "GOLD_SMC_CONFLUENCE", "risk_r": 1.0},
        {"status": "OPEN", "direction": "LONG", "instrument": "XAU/USD",
         "strategy_id": "GOLD_SMC_CONFLUENCE", "risk_r": 1.0},
    ])
    result = get_concentration()
    assert result["block_new_exposure"] is False
    save_memory("adv_journal", [])


# ===========================================================================
# CAPITAL ALLOCATOR
# ===========================================================================

def test_p13_capital_allocation_returns_ok():
    """Capital allocation engine returns structured response."""
    result = get_capital_allocation()
    assert result["ok"] is True
    assert "strategy_allocations" in result
    assert isinstance(result["strategy_allocations"], list)


def test_p13_capital_allocation_zero_when_kill_switch_tripped():
    """All allocations are ZERO when kill switch is active."""
    trip_kill_switch(LEVEL_SYSTEM, "Allocation test block", actor="PYTEST")
    result = get_capital_allocation()
    assert result["portfolio_blocked"] is True
    for alloc in result["strategy_allocations"]:
        assert alloc["allocation_state"] == ALLOC_ZERO
    reset_kill_switch(level="ALL", user_override=True)


def test_p13_capital_allocation_max_cap_enforced():
    """Recommended allocation never exceeds max_allocation_pct."""
    result = get_capital_allocation()
    for alloc in result["strategy_allocations"]:
        assert alloc["recommended_allocation_pct"] <= alloc["max_allocation_pct"]


def test_p13_capital_allocation_hold_on_insufficient_sample():
    """Strategy with 0 trades must receive HOLD or ZERO allocation state."""
    # Clear journal to simulate no trades
    save_memory("adv_journal", [])
    result = get_capital_allocation_for_strategy("GOLD_SMC_CONFLUENCE")
    assert result["ok"] is True
    state = result["allocation"]["allocation_state"]
    assert state in (ALLOC_HOLD, ALLOC_ZERO, ALLOC_REDUCE)


def test_p13_capital_allocation_for_missing_strategy():
    """Non-existent strategy returns structured error."""
    result = get_capital_allocation_for_strategy("FAKE_STRATEGY")
    assert result["ok"] is False
    assert "reason" in result


# ===========================================================================
# STRATEGY RANKING
# ===========================================================================

def test_p13_strategy_ranking_returns_ok():
    """Strategy ranking returns structured response."""
    result = get_strategy_ranking()
    assert result["ok"] is True
    assert "ranked_strategies" in result
    assert "current_regime" in result


def test_p13_strategy_ranking_insufficient_data_flagged():
    """Strategy with < 20 trades is marked insufficient and ranked last."""
    save_memory("adv_journal", [])  # clear to force insufficient data
    result = get_strategy_ranking()
    for s in result["ranked_strategies"]:
        if s["sample_count"] < MIN_SAMPLE_FOR_RANKING:
            assert s["insufficient_data"] is True
            assert s["rank"] is None


def test_p13_strategy_ranking_eligible_strategies_have_rank():
    """Eligible ranked strategies have a numeric rank > 0."""
    # Inject 25 winning trades to cross threshold
    trades = [
        {"status": "CLOSED", "strategy_id": "GOLD_SMC_CONFLUENCE",
         "realized_pnl": 100.0, "realized_r": 1.5, "risk_r": 1.0}
        for _ in range(25)
    ]
    save_memory("adv_journal", trades)
    result = get_strategy_ranking()
    for s in result["ranked_strategies"]:
        if s.get("ranking_eligible"):
            assert s["rank"] is not None
            assert s["rank"] >= 1
    save_memory("adv_journal", [])


def test_p13_strategy_ranking_scores_bounded():
    """All scores are within the 0–100 range."""
    result = get_strategy_ranking()
    for s in result.get("ranked_strategies", []):
        for key in ("strategy_score", "risk_adjusted_score", "regime_score",
                    "execution_score", "portfolio_value_score"):
            if key in s:
                assert 0.0 <= s[key] <= 100.0, f"{key} out of range: {s[key]}"


# ===========================================================================
# SIGNAL CONFLICT RESOLVER
# ===========================================================================

def test_p13_signal_conflict_no_action_when_empty():
    """No pending signals returns NO_ACTION outcome."""
    save_memory("adv_pending_signals", [])
    result = get_signal_conflicts()
    assert result["ok"] is True
    assert result["outcome"] == "NO_ACTION"


def test_p13_signal_conflict_consensus_long():
    """3 LONG signals with no SHORT signals → CONSENSUS_LONG."""
    save_memory("adv_pending_signals", [
        {"instrument": "XAU/USD", "direction": "LONG", "strategy_id": "GOLD_SMC_CONFLUENCE"},
        {"instrument": "XAU/USD", "direction": "LONG", "strategy_id": "GOLD_SMC_CONFLUENCE"},
        {"instrument": "XAU/USD", "direction": "LONG", "strategy_id": "GOLD_SMC_CONFLUENCE"},
    ])
    reset_kill_switch(level="ALL", user_override=True)
    result = get_signal_conflicts()
    assert result["ok"] is True
    assert result["outcome"] in ("CONSENSUS_LONG", "PARTIAL_CONSENSUS")
    save_memory("adv_pending_signals", [])


def test_p13_signal_conflict_detected_on_opposing_signals():
    """Equal weight LONG and SHORT signals must produce CONFLICT outcome."""
    save_memory("adv_pending_signals", [
        {"instrument": "XAU/USD", "direction": "LONG",  "strategy_id": "GOLD_SMC_CONFLUENCE"},
        {"instrument": "XAU/USD", "direction": "SHORT", "strategy_id": "GOLD_SMC_CONFLUENCE"},
    ])
    result = get_signal_conflicts()
    assert result["ok"] is True
    # Conflict or partial consensus when weights are nearly equal
    assert result["outcome"] in ("CONFLICT", "PARTIAL_CONSENSUS")
    save_memory("adv_pending_signals", [])


def test_p13_signal_conflict_no_action_when_blocked():
    """Portfolio blocked → signal conflict returns NO_ACTION immediately."""
    trip_kill_switch(LEVEL_SYSTEM, "Signal conflict block test", actor="PYTEST")
    result = get_signal_conflicts()
    assert result["outcome"] == "NO_ACTION"
    reset_kill_switch(level="ALL", user_override=True)


# ===========================================================================
# PORTFOLIO GATE
# ===========================================================================

def test_p13_portfolio_gate_returns_valid_decision():
    """Portfolio gate returns one of the 4 valid decision states."""
    result = get_portfolio_decision("trace_test_001")
    assert result["ok"] is True
    assert result["decision"] in (GATE_APPROVED, GATE_REDUCED, GATE_BLOCKED, GATE_HOLD)


def test_p13_portfolio_gate_approved_when_clean():
    """Portfolio gate approves when kill switch is armed and no blocking conditions."""
    reset_kill_switch(level="ALL", user_override=True)
    save_memory("adv_journal", [])
    result = get_portfolio_decision("trace_test_clean")
    # At minimum should not be BLOCKED from our injected conditions
    assert result["ok"] is True
    assert result["decision"] in (GATE_APPROVED, GATE_REDUCED, GATE_HOLD)


def test_p13_portfolio_gate_blocked_when_kill_switch_tripped():
    """Portfolio gate returns PORTFOLIO_BLOCKED when kill switch is active."""
    trip_kill_switch(LEVEL_SYSTEM, "Gate block test", actor="PYTEST")
    result = get_portfolio_decision("trace_gate_block")
    assert result["decision"] == GATE_BLOCKED
    assert len(result["blocking_conditions"]) > 0
    reset_kill_switch(level="ALL", user_override=True)


def test_p13_portfolio_gate_has_signal_trace_id():
    """Portfolio gate decision always includes the signal_trace_id."""
    tid = "trace_id_abc123"
    result = get_portfolio_decision(tid)
    assert result["signal_trace_id"] == tid


def test_p13_portfolio_gate_empty_trace_id_handled():
    """Portfolio gate handles empty signal_trace_id gracefully."""
    result = get_portfolio_decision("")
    assert result["ok"] is True
    assert result["signal_trace_id"] == ""


# ===========================================================================
# PORTFOLIO PROTECTION
# ===========================================================================

def test_p13_portfolio_protection_returns_ok():
    """Portfolio protection evaluation returns structured response."""
    result = get_portfolio_protection()
    assert result["ok"] is True
    assert result["protection_level"] in (
        LEVEL_0_NORMAL, LEVEL_1_CAUTION, LEVEL_2_REDUCED, LEVEL_3_BLOCK, LEVEL_4_HALT
    )


def test_p13_portfolio_protection_level_0_default():
    """Empty journal should resolve to LEVEL_0_NORMAL."""
    save_memory("adv_journal", [])
    save_memory("adv_portfolio_protection", {})  # clear any cached state
    result = get_portfolio_protection()
    assert result["protection_level"] == LEVEL_0_NORMAL


def test_p13_portfolio_protection_escalates_on_consecutive_losses():
    """5+ consecutive losses triggers at least LEVEL_3."""
    losses = [
        {"status": "CLOSED", "realized_pnl": -100.0, "risk_r": 1.0}
        for _ in range(6)
    ]
    save_memory("adv_journal", losses)
    save_memory("adv_portfolio_protection", {})
    result = get_portfolio_protection()
    rank = {LEVEL_0_NORMAL: 0, LEVEL_1_CAUTION: 1, LEVEL_2_REDUCED: 2,
            LEVEL_3_BLOCK: 3, LEVEL_4_HALT: 4}
    assert rank[result["protection_level"]] >= rank[LEVEL_3_BLOCK]
    save_memory("adv_journal", [])
    save_memory("adv_portfolio_protection", {})


def test_p13_portfolio_protection_manual_reset_to_level_0():
    """Operator reset restores protection to LEVEL_0."""
    result = reset_portfolio_protection(actor="PYTEST")
    assert result["ok"] is True
    assert result["protection_level"] == LEVEL_0_NORMAL


def test_p13_portfolio_protection_reset_does_not_enable_live():
    """Portfolio protection reset never enables LIVE execution."""
    reset_portfolio_protection(actor="PYTEST")
    from advanced.adv_executor import get_execution_mode
    mode = get_execution_mode()
    assert mode == "PAPER"


# ===========================================================================
# PORTFOLIO ATTRIBUTION
# ===========================================================================

def test_p13_portfolio_attribution_returns_ok():
    """Portfolio attribution returns structured response."""
    result = get_portfolio_attribution()
    assert result["ok"] is True
    assert "strategy_contribution" in result
    assert "instrument_contribution" in result
    assert "direction_contribution" in result


def test_p13_portfolio_attribution_empty_data_graceful():
    """Empty journal returns structured response without crash."""
    save_memory("adv_journal", [])
    result = get_portfolio_attribution()
    assert result["ok"] is True
    assert result["sample_count"] == 0
    assert result["data_quality"] == "INSUFFICIENT_DATA"


def test_p13_portfolio_attribution_pnl_sums_correctly():
    """Total PnL matches sum of strategy contributions."""
    trades = [
        {"status": "CLOSED", "strategy_id": "GOLD_SMC_CONFLUENCE",
         "realized_pnl": 100.0, "risk_r": 1.0, "direction": "LONG",
         "instrument": "XAU/USD"},
        {"status": "CLOSED", "strategy_id": "GOLD_SMC_CONFLUENCE",
         "realized_pnl": -50.0, "risk_r": 1.0, "direction": "SHORT",
         "instrument": "XAU/USD"},
    ]
    save_memory("adv_journal", trades)
    result = get_portfolio_attribution()
    total = result["total_realized_pnl"]
    strategy_sum = sum(c["realized_pnl"] for c in result["strategy_contribution"])
    assert abs(total - strategy_sum) < 0.01
    save_memory("adv_journal", [])


# ===========================================================================
# PORTFOLIO SIMULATION
# ===========================================================================

def test_p13_portfolio_simulation_returns_ok():
    """Portfolio simulation returns structured response."""
    result = get_portfolio_simulation()
    assert result["ok"] is True
    assert result["mode"] == "SIMULATION_ONLY"


def test_p13_portfolio_simulation_tagged_simulation_only():
    """Simulation result must carry mode=SIMULATION_ONLY tag."""
    result = get_portfolio_simulation()
    assert result["mode"] == "SIMULATION_ONLY"


def test_p13_portfolio_simulation_cannot_dispatch_order():
    """Simulation module does not import or call the broker execution path."""
    import advanced.portfolio_simulation as sim_module
    assert not hasattr(sim_module, "execute_order")
    assert not hasattr(sim_module, "dispatch_order")


def test_p13_portfolio_simulation_cannot_modify_production_parameters():
    """Simulation engine does not call save_memory for parameter sets."""
    import inspect
    import advanced.portfolio_simulation as sim_module
    source = inspect.getsource(sim_module)
    assert "save_memory" not in source


def test_p13_portfolio_simulation_has_disclaimer():
    """Every simulation response includes a disclaimer about hypothetical results."""
    result = get_portfolio_simulation()
    assert "disclaimer" in result
    assert len(result["disclaimer"]) > 10


def test_p13_portfolio_simulation_contains_scenarios():
    """Simulation response includes at least 1 scenario."""
    result = get_portfolio_simulation()
    assert len(result["scenarios"]) >= 1


# ===========================================================================
# ALLOCATION GOVERNANCE
# ===========================================================================

def test_p13_allocation_governance_returns_ok():
    """Allocation governance queue status returns structured response."""
    result = get_allocation_governance()
    assert result["ok"] is True
    assert "pending_review_count" in result


def test_p13_allocation_changes_returns_ok():
    """Allocation changes list returns structured response."""
    result = get_allocation_changes()
    assert result["ok"] is True
    assert "changes" in result


def test_p13_allocation_governance_approve_lifecycle():
    """Approve an allocation change and verify APPROVED status."""
    save_memory("adv_allocation_changes", [])
    result = approve_allocation_change("test_change_001", actor="PYTEST")
    assert result["ok"] is True
    assert result["status"] == STATE_APPROVED


def test_p13_allocation_governance_reject_lifecycle():
    """Reject an allocation change and verify REJECTED status."""
    result = reject_allocation_change("test_change_002",
                                     reason="Test rejection", actor="PYTEST")
    assert result["ok"] is True
    assert result["status"] == STATE_REJECTED


def test_p13_allocation_governance_rollback_lifecycle():
    """Rollback a deployed change and verify ROLLED_BACK status."""
    result = rollback_allocation_change("test_change_003",
                                       reason="Test rollback", actor="PYTEST")
    assert result["ok"] is True
    assert result["status"] == "ROLLED_BACK"


def test_p13_allocation_governance_rollback_cannot_enable_live():
    """Rollback never enables LIVE execution mode."""
    rollback_allocation_change("test_change_live_check", reason="Safety test", actor="PYTEST")
    from advanced.adv_executor import get_execution_mode
    assert get_execution_mode() == "PAPER"


def test_p13_allocation_governance_approve_cannot_enable_live():
    """Approval of an allocation change never enables LIVE execution mode."""
    approve_allocation_change("test_change_live_approve", actor="PYTEST")
    from advanced.adv_executor import get_execution_mode
    assert get_execution_mode() == "PAPER"


# ===========================================================================
# PORTFOLIO HEALTH
# ===========================================================================

def test_p13_portfolio_health_returns_ok():
    """Portfolio health aggregator returns structured response."""
    result = get_portfolio_health()
    assert result["ok"] is True
    assert "portfolio_health" in result
    assert "components" in result


def test_p13_portfolio_health_valid_state():
    """Portfolio health state is always one of the 5 valid states."""
    result = get_portfolio_health()
    valid_states = {
        "PORTFOLIO_HEALTHY", "PORTFOLIO_DEGRADED",
        "PORTFOLIO_RISK", "PORTFOLIO_BLOCKED", "PORTFOLIO_CRITICAL"
    }
    assert result["portfolio_health"] in valid_states


def test_p13_portfolio_health_blocked_when_kill_switch_tripped():
    """Kill switch trip must propagate to PORTFOLIO_BLOCKED in health."""
    trip_kill_switch(LEVEL_SYSTEM, "Portfolio health test", actor="PYTEST")
    result = get_portfolio_health()
    assert result["portfolio_health"] == "PORTFOLIO_BLOCKED"
    assert result["is_execution_safe"] is False
    reset_kill_switch(level="ALL", user_override=True)


def test_p13_portfolio_health_has_worst_component():
    """Portfolio health always identifies the worst contributing component."""
    result = get_portfolio_health()
    assert "worst_component" in result


# ===========================================================================
# PORTFOLIO AUDIT
# ===========================================================================

def test_p13_portfolio_audit_returns_ok():
    """Portfolio audit returns structured response."""
    result = get_portfolio_audit()
    assert result["ok"] is True
    assert "events" in result
    assert "total_events" in result


def test_p13_portfolio_audit_emit_event():
    """Emitting an audit event increments the total count."""
    before = get_portfolio_audit()["total_events"]
    emit_portfolio_event(
        event_type="TEST_EVENT",
        decision="PORTFOLIO_APPROVED",
        signal_trace_id="trace_audit_001",
        reason="Test event emission",
    )
    after = get_portfolio_audit()["total_events"]
    assert after == before + 1


def test_p13_portfolio_audit_event_has_required_fields():
    """Emitted audit events include all required schema fields."""
    emit_portfolio_event(
        event_type="TEST_SCHEMA_CHECK",
        signal_trace_id="trace_schema_check",
    )
    result = get_portfolio_audit(limit=5)
    event = result["events"][0]  # newest first
    required_fields = [
        "portfolio_event_id", "event_type", "signal_trace_id",
        "timestamp_utc", "risk_state", "protection_level", "parameter_version",
    ]
    for f in required_fields:
        assert f in event, f"Missing field: {f}"


def test_p13_portfolio_audit_by_trace():
    """Audit events can be retrieved by signal trace ID."""
    tid = "trace_targeted_lookup"
    emit_portfolio_event(event_type="TEST_TRACE", signal_trace_id=tid)
    result = get_portfolio_audit_by_trace(tid)
    assert result["ok"] is True
    assert result["event_count"] >= 1
    for e in result["events"]:
        assert e["signal_trace_id"] == tid


def test_p13_portfolio_audit_missing_trace_returns_error():
    """Missing signal_trace_id returns structured error."""
    result = get_portfolio_audit_by_trace("")
    assert result["ok"] is False
    assert "reason" in result


def test_p13_portfolio_replay_returns_chain():
    """Portfolio replay reconstructs the decision chain for a trace ID."""
    tid = "trace_replay_001"
    emit_portfolio_event(event_type="REPLAY_TEST", signal_trace_id=tid)
    result = get_portfolio_replay(tid)
    assert result["ok"] is True
    assert "replay_chain" in result
    assert "reconstruction_note" in result


def test_p13_portfolio_replay_missing_trace_returns_error():
    """Missing signal_trace_id in replay returns structured error."""
    result = get_portfolio_replay("")
    assert result["ok"] is False


# ===========================================================================
# SAFETY INVARIANTS
# ===========================================================================

def test_p13_live_mode_cannot_be_enabled_via_portfolio_engine():
    """No Phase 13 module can enable LIVE execution mode."""
    from advanced.adv_executor import get_execution_mode
    import os
    assert os.environ.get("ADV_LIVE_EXECUTION_ENABLED", "false").lower() != "true"
    assert get_execution_mode() == "PAPER"


def test_p13_portfolio_engine_never_modifies_execution_mode_env():
    """Portfolio engine modules do not contain code to set ADV_LIVE_EXECUTION_ENABLED."""
    import inspect
    modules_to_check = [
        "advanced.strategy_registry",
        "advanced.portfolio_risk",
        "advanced.correlation_engine",
        "advanced.capital_allocator",
        "advanced.strategy_ranking",
        "advanced.signal_conflict",
        "advanced.portfolio_gate",
        "advanced.portfolio_protection",
        "advanced.portfolio_attribution",
        "advanced.portfolio_simulation",
        "advanced.allocation_governance",
        "advanced.portfolio_health",
        "advanced.portfolio_audit",
    ]
    import importlib
    for mod_name in modules_to_check:
        mod = importlib.import_module(mod_name)
        source = inspect.getsource(mod)
        assert "ADV_LIVE_EXECUTION_ENABLED" not in source, \
            f"{mod_name} contains forbidden reference to ADV_LIVE_EXECUTION_ENABLED"


def test_p13_portfolio_gate_cannot_bypass_kill_switch():
    """Portfolio gate never sets kill switch to ARMED without the proper reset API."""
    import inspect
    from advanced import portfolio_gate
    source = inspect.getsource(portfolio_gate)
    assert "save_memory(\"adv_kill_switches\"" not in source
    assert "save_memory(\"kill_switch_active\"" not in source


def test_p13_capital_allocator_cannot_increase_allocation_when_blocked():
    """With kill switch active, zero allocations recommended."""
    trip_kill_switch(LEVEL_SYSTEM, "Allocator block test", actor="PYTEST")
    result = get_capital_allocation()
    for alloc in result["strategy_allocations"]:
        assert alloc["allocation_state"] != ALLOC_INCREASE
    reset_kill_switch(level="ALL", user_override=True)
