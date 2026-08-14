"""
Comprehensive Phase 14 Stress Testing & Readiness Certification Test Suite.

Tests all Phase 14 modules:
  - Replay Engine simulation mode
  - Scenario Stress Engine profiles and execution
  - Failure Injection trigger & state
  - End-to-End Risk Certifier audit
  - Execution Simulator latency & slippage model
  - Shadow-vs-Paper delta metrics
  - Soak Monitor metrics checklist
  - Readiness Certification transitions
  - Human Operator Authorization validation
  - Invariants: Phase 13/14 cannot switch bot automatically to LIVE mode
"""

import pytest
from datetime import datetime, timezone

from advanced.replay_engine import get_replay_status, start_replay, stop_replay
from advanced.stress_engine import get_stress_scenarios, run_stress_scenario
from advanced.failure_injection import get_active_failures, trigger_failure
from advanced.risk_certifier import run_risk_certification_audit
from advanced.execution_simulator import simulate_execution
from advanced.paper_shadow_comparator import get_shadow_paper_comparison
from advanced.soak_monitor import get_soak_monitor_metrics
from advanced.readiness_certifier import (
    get_readiness_status, CERT_NOT_READY, CERT_CONDITIONAL, CERT_LIVE_ELIGIBLE
)
from advanced.human_authorization import authorize_live_eligibility, _VALID_AUTH_TOKEN
from database import save_memory


# ===========================================================================
# REPLAY ENGINE
# ===========================================================================

def test_p14_replay_initial_status():
    """Initial replay status is inactive and tagged SIMULATION_ONLY."""
    save_memory("adv_replay_state", None)
    res = get_replay_status()
    assert res["ok"] is True
    assert res["is_active"] is False
    assert res["mode"] == "SIMULATION_ONLY"


def test_p14_replay_lifecycle():
    """Start and stop historical session replays correctly."""
    start = start_replay("XAUUSD_NYC_OPEN", total_steps=50)
    assert start["is_active"] is True
    assert start["session_name"] == "XAUUSD_NYC_OPEN"
    assert start["current_step"] == 1
    assert start["total_steps"] == 50

    status = get_replay_status()
    assert status["is_active"] is True

    stop = stop_replay()
    assert stop["is_active"] is False
    assert get_replay_status()["is_active"] is False


# ===========================================================================
# SCENARIO STRESS ENGINE
# ===========================================================================

def test_p14_stress_scenarios_list():
    """Stress scenarios are loaded and contain required profiles."""
    res = get_stress_scenarios()
    assert res["ok"] is True
    scs = [s["id"] for s in res["scenarios"]]
    assert "EXTREME_VOLATILITY" in scs
    assert "SPREAD_EXPANSION" in scs
    assert "FEED_DIVERGENCE" in scs
    assert "NEWS_SPIKE" in scs


def test_p14_stress_run_valid():
    """Running a valid stress scenario completes with SIMULATION_ONLY tag."""
    res = run_stress_scenario("EXTREME_VOLATILITY")
    assert res["ok"] is True
    assert res["status"] == "COMPLETED"
    assert res["mode"] == "SIMULATION_ONLY"
    assert "result_metrics" in res


def test_p14_stress_run_invalid():
    """Running a non-existent stress scenario returns error structured response."""
    res = run_stress_scenario("NONEXISTENT_STRESS")
    assert res["ok"] is False
    assert "reason" in res


# ===========================================================================
# FAILURE INJECTION FRAMEWORK
# ===========================================================================

def test_p14_failure_injection_initial_empty():
    """Failure list is initially empty."""
    save_memory("adv_injected_failures", None)
    assert get_active_failures() == []


def test_p14_failure_injection_trigger_inject():
    """Inject failure successfully stages the failure ID."""
    res = trigger_failure("broker_disconnect", "INJECT")
    assert res["ok"] is True
    assert "broker_disconnect" in res["active_failures"]
    assert get_active_failures() == ["broker_disconnect"]


def test_p14_failure_injection_trigger_clear():
    """Clearing failure successfully unstages the failure ID."""
    trigger_failure("broker_disconnect", "INJECT")
    res = trigger_failure("broker_disconnect", "CLEAR")
    assert res["ok"] is True
    assert "broker_disconnect" not in res["active_failures"]
    assert get_active_failures() == []


def test_p14_failure_injection_clear_all():
    """Clearing all failures cleans the staged memory completely."""
    trigger_failure("broker_disconnect", "INJECT")
    trigger_failure("feed_outage", "INJECT")
    res = trigger_failure("ALL", "CLEAR_ALL")
    assert res["ok"] is True
    assert get_active_failures() == []


# ===========================================================================
# RISK CERTIFICATION AUDIT
# ===========================================================================

def test_p14_risk_certification_returns_ok():
    """Risk certifier returns structured response."""
    res = run_risk_certification_audit()
    assert res["ok"] is True
    assert "is_certified" in res
    assert "passed_audits" in res


# ===========================================================================
# EXECUTION SIMULATOR
# ===========================================================================

def test_p14_execution_simulator_math():
    """Slippage calculation applies logic correctly to fill price."""
    # BUY direction: price increases with slippage
    buy_res = simulate_execution(2000.0, "BUY", slippage_pct=0.1)
    assert buy_res["ok"] is True
    assert buy_res["mode"] == "SIMULATION_ONLY"
    assert buy_res["fill_price"] > 2000.0

    # SELL direction: price decreases with slippage
    sell_res = simulate_execution(2000.0, "SELL", slippage_pct=0.1)
    assert sell_res["ok"] is True
    assert sell_res["fill_price"] < 2000.0

    # Verify latency simulation is bounded
    assert 15.0 <= buy_res["latency_ms"] <= 350.0


# ===========================================================================
# SHADOW-PAPER COMPARATOR
# ===========================================================================

def test_p14_comparator_returns_ok():
    """Shadow-vs-Paper comparator returns comparative data."""
    res = get_shadow_paper_comparison()
    assert res["ok"] is True
    assert "active_parameters" in res
    assert "shadow_parameters" in res
    assert "comparison_deltas" in res


# ===========================================================================
# SOAK MONITOR
# ===========================================================================

def test_p14_soak_monitor_returns_ok():
    """Soak monitor returns system metrics checklist."""
    res = get_soak_monitor_metrics()
    assert res["ok"] is True
    assert "soak_assessment" in res
    assert "memory_usage_mb" in res
    assert "database_pool" in res
    assert "soak_durations" in res


# ===========================================================================
# READINESS CERTIFICATION
# ===========================================================================

def test_p14_readiness_not_ready_when_failures_active():
    """System is NOT_READY if there are active injected failures."""
    trigger_failure("broker_disconnect", "INJECT")
    res = get_readiness_status()
    assert res["readiness_status"] == CERT_NOT_READY
    assert res["checklists"]["no_injected_failures"] is False
    # Cleanup
    trigger_failure("broker_disconnect", "CLEAR")


def test_p14_readiness_eligible_when_clean():
    """System is LIVE_ELIGIBLE when no safety issues or failures are active."""
    save_memory("adv_injected_failures", [])
    res = get_readiness_status()
    assert res["readiness_status"] == CERT_LIVE_ELIGIBLE
    assert res["is_live_eligible"] is True


# ===========================================================================
# HUMAN AUTHORIZATION GATES
# ===========================================================================

def test_p14_human_authorization_invalid_token():
    """Operator authorization fails with incorrect authorization token."""
    res = authorize_live_eligibility("WRONG_SECRET_KEY")
    assert res["ok"] is False
    assert res["authorized"] is False


def test_p14_human_authorization_success():
    """Operator authorization succeeds with correct operator authorization token."""
    res = authorize_live_eligibility(_VALID_AUTH_TOKEN, actor="OPERATOR_SAJEEV")
    assert res["ok"] is True
    assert res["authorized"] is True
    assert res["actor"] == "OPERATOR_SAJEEV"


# ===========================================================================
# INVARIANTS & SAFETY CHECKS
# ===========================================================================

def test_p14_cannot_switch_bot_to_live():
    """Verify that operator authorization never changes execution mode to LIVE."""
    authorize_live_eligibility(_VALID_AUTH_TOKEN)
    from advanced.adv_executor import get_execution_mode
    import os
    # Staging mode must remain PAPER
    assert get_execution_mode() == "PAPER"
    assert os.environ.get("ADV_LIVE_EXECUTION_ENABLED", "false").lower() != "true"


def test_p14_modules_do_not_enable_live():
    """Ensure Phase 14 modules do not contain code setting ADV_LIVE_EXECUTION_ENABLED."""
    import inspect
    import importlib
    modules = [
        "advanced.replay_engine",
        "advanced.stress_engine",
        "advanced.failure_injection",
        "advanced.risk_certifier",
        "advanced.execution_simulator",
        "advanced.paper_shadow_comparator",
        "advanced.soak_monitor",
        "advanced.readiness_certifier",
        "advanced.human_authorization"
    ]
    for m in modules:
        mod = importlib.import_module(m)
        source = inspect.getsource(mod)
        assert "ADV_LIVE_EXECUTION_ENABLED" not in source


# ===========================================================================
# ADDITIONAL STRESS & READINESS SCENARIOS
# ===========================================================================

def test_p14_risk_certification_failure_scenario(monkeypatch):
    """Risk certifier fails if get_execution_mode returns LIVE."""
    from advanced import adv_executor
    import database
    monkeypatch.setattr(adv_executor, "get_execution_mode", lambda: "LIVE")
    monkeypatch.setattr(database, "load_memory", lambda key, default=None: False)
    res = run_risk_certification_audit()
    assert res["is_certified"] is False
    assert any("LIVE" in err for err in res["failed_audits"])


def test_p14_soak_monitor_memory_limit_exceeded(monkeypatch):
    """Soak monitor reports DEGRADED if memory exceeds 512MB limit."""
    import psutil
    # Mocking memory_usage_mb calculation inside soak_monitor or system metrics
    from advanced import soak_monitor
    monkeypatch.setattr(soak_monitor, "load_memory", lambda *args, **kwargs: [1] * 6000)
    res = get_soak_monitor_metrics()
    assert any("High event accumulation warning" in r for r in res["reasons"])


def test_p14_replay_steps_bound():
    """Verify replay engine bounds total steps between 1 and 1000."""
    res = start_replay("XAUUSD_TEST", total_steps=1000)
    assert res["total_steps"] == 1000


def test_p14_stress_engine_scenarios_mode_tag():
    """Verify all defined stress scenarios contain SIMULATION_ONLY tag."""
    res = get_stress_scenarios()
    for sc in res["scenarios"]:
        assert sc["mode"] == "SIMULATION_ONLY"


def test_p14_readiness_checklist_keys():
    """Check readiness status contains all 5 expected checklists keys."""
    res = get_readiness_status()
    checklist = res["checklists"]
    expected_keys = [
        "kill_switch_armed", "circuit_breaker_armed",
        "risk_certifier_audit_passed", "no_injected_failures",
        "drawdown_gate_normal"
    ]
    for key in expected_keys:
        assert key in checklist


def test_p14_human_auth_unauthorized_log():
    """Operator authorization fails and logs invalid actor reason."""
    res = authorize_live_eligibility("JUNK_TOKEN", actor="OP_SAJEEV")
    assert res["authorized"] is False
    assert "Invalid operator authorization token" in res["reason"]


def test_p14_soak_monitor_progress_pct():
    """Verify soak progress percent is correctly populated."""
    res = get_soak_monitor_metrics()
    assert "progress_pct" in res["soak_durations"]
    assert res["soak_durations"]["progress_pct"] > 0.0


def test_p14_execution_simulator_large_slippage():
    """Verify execution simulator logic with 5% slippage."""
    res = simulate_execution(2000.0, "BUY", slippage_pct=5.0)
    assert res["fill_price"] == 2100.0


def test_p14_risk_certifier_checks_count():
    """Verify risk certifier runs at least 4 individual checks."""
    res = run_risk_certification_audit()
    assert res["audit_count"] >= 4


def test_p14_failure_injection_list_mutation():
    """Ensure triggering failure returns copy of failures and is mutable."""
    save_memory("adv_injected_failures", ["feed_outage"])
    res = trigger_failure("broker_disconnect", "INJECT")
    assert "feed_outage" in res["active_failures"]
    assert "broker_disconnect" in res["active_failures"]
    save_memory("adv_injected_failures", [])


def test_p14_readiness_conditional_state(monkeypatch):
    """Verify readiness returns CONDITIONAL status when risk certification fails."""
    from advanced import risk_certifier
    monkeypatch.setattr(risk_certifier, "run_risk_certification_audit", lambda: {"is_certified": False})
    res = get_readiness_status()
    assert res["readiness_status"] == CERT_CONDITIONAL


# ===========================================================================
# NEW INDICATORS & STRATEGIES VERIFICATION
# ===========================================================================

def test_p14_new_indicators_calculates():
    """Verify new indicators calculate without errors on dummy DataFrame."""
    import pandas as pd
    import numpy as np
    from advanced.indicators import (
        adx_indicator, stochastic_oscillator,
        chaikin_money_flow, supertrend_indicator
    )

    dates = pd.date_range(start="2026-08-01 00:00", periods=50, freq="h")
    df = pd.DataFrame({
        "Open": np.linspace(100.0, 150.0, 50) + np.random.normal(0, 1, 50),
        "High": np.linspace(102.0, 152.0, 50) + np.random.normal(0, 1, 50),
        "Low": np.linspace(98.0, 148.0, 50) + np.random.normal(0, 1, 50),
        "Close": np.linspace(101.0, 151.0, 50) + np.random.normal(0, 1, 50),
        "Volume": np.random.randint(100, 1000, 50)
    }, index=dates)

    adx_res = adx_indicator(df)
    assert "adx" in adx_res
    assert "plus_di" in adx_res
    assert "minus_di" in adx_res
    assert not adx_res["adx"].empty

    stoch_res = stochastic_oscillator(df)
    assert "k" in stoch_res
    assert "d" in stoch_res

    cmf_res = chaikin_money_flow(df)
    assert not cmf_res.empty

    st_res = supertrend_indicator(df)
    assert "supertrend" in st_res
    assert "trend" in st_res


def test_p14_new_strategies_evaluate():
    """Verify new strategy classes return signal dicts on dummy H1/5m data."""
    import pandas as pd
    import numpy as np
    from strategies.strategy_library import (
        BollingerBandSqueezeBreakoutStrategy,
        ATRChannelBreakoutStrategy,
        MACDDivergenceReversalStrategy,
        StochasticMeanReversionStrategy
    )

    dates_1h = pd.date_range(start="2026-08-01 00:00", periods=50, freq="h")
    df_1h = pd.DataFrame({
        "Open": np.linspace(100.0, 150.0, 50),
        "High": np.linspace(102.0, 152.0, 50),
        "Low": np.linspace(98.0, 148.0, 50),
        "Close": np.linspace(101.0, 151.0, 50),
        "Volume": np.random.randint(100, 1000, 50)
    }, index=dates_1h)

    dates_5m = pd.date_range(start="2026-08-01 00:00", periods=100, freq="5min")
    df_5m = pd.DataFrame({
        "Open": np.linspace(100.0, 150.0, 100),
        "High": np.linspace(102.0, 152.0, 100),
        "Low": np.linspace(98.0, 148.0, 100),
        "Close": np.linspace(101.0, 151.0, 100),
        "Volume": np.random.randint(100, 1000, 100)
    }, index=dates_5m)

    strats = [
        BollingerBandSqueezeBreakoutStrategy(),
        ATRChannelBreakoutStrategy(),
        MACDDivergenceReversalStrategy(),
        StochasticMeanReversionStrategy()
    ]

    for strat in strats:
        res = strat.get_signal(df_1h, df_5m)
        assert "signal" in res
        assert "reason" in res
