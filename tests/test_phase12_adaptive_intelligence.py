"""
Comprehensive Phase 12 Autonomous Decision Intelligence & Governance Test Suite.
"""

import pytest
from datetime import datetime, timezone

from advanced.regime import detect_market_regime, REGIME_UNCERTAIN
from advanced.strategy_fitness import evaluate_strategy_fitness
from advanced.execution_fitness import evaluate_execution_fitness
from advanced.adaptive_decision import get_adaptive_decision
from advanced.counterfactual import simulate_counterfactual
from advanced.adaptive_shadow import (
    get_adaptive_shadow_status, get_adaptations, get_adaptation_governance,
    approve_adaptation, reject_adaptation
)
from advanced.parameter_manager import get_parameter_sets, get_active_parameter_set, rollback_adaptation
from advanced.adaptive_attribution import get_adaptive_attribution, get_adaptation_audit, get_adaptive_health


def test_phase12_market_regime_intelligence():
    """Test deterministic market regime classification and confidence calculation."""
    res = detect_market_regime("XAU/USD")
    assert res["ok"] is True
    assert "regime" in res
    assert 0.0 <= res["confidence_pct"] <= 100.0


def test_phase12_strategy_fitness_engine():
    """Test component strategy fitness metrics breakdown by regime."""
    sf = evaluate_strategy_fitness()
    assert sf["ok"] is True
    assert 0.0 <= sf["fitness_score_pct"] <= 100.0
    assert "regime_fitness" in sf


def test_phase12_execution_fitness_engine():
    """Test advisory execution fitness classification."""
    ef = evaluate_execution_fitness("XAU/USD")
    assert ef["ok"] is True
    assert ef["execution_fitness"] in ("EXCELLENT", "GOOD", "NORMAL", "DEGRADED", "POOR", "BLOCKED")


def test_phase12_adaptive_decision_engine():
    """Test deterministic adaptive recommendations."""
    dec = get_adaptive_decision("XAU/USD")
    assert dec["ok"] is True
    assert dec["recommendation"] in ("NO_CHANGE", "MONITOR", "REDUCE_CONFIDENCE", "PREFER_SETUP", "AVOID_SETUP", "SHADOW_TEST", "PROPOSE_ADAPTATION", "BLOCK")
    assert "explanation" in dec


def test_phase12_counterfactual_simulation():
    """Test counterfactual analysis explicitly tagged SIMULATION_ONLY."""
    sim = simulate_counterfactual("sig_trc_sim_100")
    assert sim["ok"] is True
    assert sim["mode"] == "SIMULATION_ONLY"
    assert "hypothetical_outcomes" in sim


def test_phase12_adaptation_governance_workflow():
    """Test adaptation approval and rejection governance gate."""
    a1 = approve_adaptation("adapt_test_001", actor="TEST_OPERATOR")
    assert a1["ok"] is True
    assert a1["status"] == "APPROVED"

    r1 = reject_adaptation("adapt_test_002", reason="Win rate delta insufficient", actor="TEST_OPERATOR")
    assert r1["ok"] is True
    assert r1["status"] == "REJECTED"

    gov = get_adaptation_governance()
    assert gov["ok"] is True


def test_phase12_parameter_manager_and_rollback():
    """Test active versioned parameter set retrieval and controlled rollback."""
    ps = get_active_parameter_set()
    assert ps["ok"] is True
    assert "active_version" in ps

    rb = rollback_adaptation("adapt_test_001", reason="Degradation test", actor="TEST_ROLLBACK")
    assert rb["ok"] is True
    assert rb["status"] == "ROLLED_BACK"
    assert rb["restored_version"] == "PARAMETER_SET_v001"


def test_phase12_adaptive_attribution_and_audit():
    """Test adaptive attribution ACTIVE vs SHADOW comparison and immutable adaptation audit."""
    attr = get_adaptive_attribution()
    assert attr["ok"] is True
    assert "comparison" in attr

    audit = get_adaptation_audit("adapt_test_001")
    assert audit["ok"] is True
    assert audit["event_count"] >= 1

    health = get_adaptive_health()
    assert health["ok"] is True
    assert health["adaptive_health"] in ("HEALTHY", "DEGRADED")
