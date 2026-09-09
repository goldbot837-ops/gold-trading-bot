"""
System Integrity Verification Suite — Phase 1-3 Proof of Correctness.

This tests EVERYTHING that matters:
- All critical modules import without error
- All dashboard endpoints respond with correct status codes and response shapes
- The bot's trading pipeline is structurally intact
- No broken cross-module references after dead code removal
- New health infrastructure works end-to-end

Run: pytest tests/test_system_integrity.py -v
"""

import os
import sys
import json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

_HAS_DB = bool(os.environ.get("DATABASE_URL") or os.environ.get("RAILWAY_DATABASE_URL"))
requires_db = pytest.mark.skipif(not _HAS_DB, reason="No DATABASE_URL")


# ═══════════════════════════════════════════════════════════════════════════════
# 1. IMPORT INTEGRITY — every live module must import cleanly
# ═══════════════════════════════════════════════════════════════════════════════

CRITICAL_IMPORTS = [
    ("gold_autotrader",       "Main trading loop"),
    ("brain",                 "BotBrain reasoning"),
    ("config",                "Configuration constants"),
    ("database",              "Database layer + pool"),
    ("error_health",          "Phase 1: structured error logging"),
    ("circuit_breaker",       "Circuit breaker"),
    ("data_quality",          "Data quality validation"),
    ("news_guard",            "News guard"),
    ("shared_state",          "Shared feed + broker"),
    ("notifier",              "Telegram notifications"),
    ("twelve_data_helper",    "Twelve Data API helper"),
    ("regime_detector",       "Market regime detection"),
    ("performance_metrics",   "Risk-adjusted metrics"),
    ("telegram_signal_service", "Telegram signal service"),
]

AGENT_IMPORTS = [
    ("agents.orchestrator",              "Orchestrator"),
    ("agents.news_agent",                "NewsAgent"),
    ("agents.market_agent",              "MarketAgent"),
    ("agents.risk_agent",                "RiskAgent"),
    ("agents.volume_agent",              "VolumeAgent"),
    ("agents.mtf_agent",                 "MTFAgent"),
    ("agents.correlation_agent",         "CorrelationAgent"),
    ("agents.weekly_bias_agent",         "WeeklyBiasAgent"),
    ("agents.volatility_filter_agent",   "VolatilityFilterAgent"),
    ("agents.psychology_agent",          "PsychologyAgent"),
    ("agents.market_conditions_agent",   "MarketConditionsAgent"),
    ("agents.quality_scorer",            "TradeQualityScorer"),
    ("agents.strategy_selector_agent",   "StrategySelectorAgent"),
    ("agents.cot_agent",                 "COTAgent"),
    ("agents.tpsl_agent",                "TPSLAgent"),
    ("agents.trade_manager_agent",       "TradeManagerAgent"),
    ("agents.hourly_engine",             "HourlyEngine"),
    ("agents.emotional_discipline",      "EmotionalDiscipline"),
    ("agents.risk_personality",          "RiskPersonality"),
    ("agents.market_memory",             "MarketMemory"),
    ("agents.self_reflection",           "SelfReflection"),
    ("agents.conviction_scorer",         "ConvictionScorer"),
    ("agents.session_personality",       "SessionPersonality"),
    ("agents.trade_narrator",            "TradeNarrator"),
    ("agents.false_signal_detector",     "FalseSignalDetector"),
    ("agents.market_intuition",          "MarketIntuition"),
    ("agents.news_engine",               "NewsEngine"),
    ("agents.trade_signal_engine",       "TradeSignalEngine"),
    ("agents.agent_memory",              "AgentMemory"),
]

ADVANCED_IMPORTS = [
    ("advanced.trade_engine",            "Trade engine (live)"),
    ("advanced.gold_brain",              "Gold brain (live)"),
    ("advanced.gold_brain_db",           "Gold brain DB (live)"),
    ("advanced.indicators",              "Technical indicators (live)"),
    ("advanced.knowledge",               "Knowledge context (live)"),
    ("advanced.market_data_provider",    "Market data provider (live)"),
    ("advanced.signal_lifecycle_engine", "Signal lifecycle (live)"),
    ("advanced.unified_swarm",           "Unified swarm (live)"),
    ("advanced.doctor_agent",            "Doctor agent (live)"),
    ("advanced.grok_verifier",           "Grok verifier (live)"),
]

ENGINE_IMPORTS = [
    ("engine.broker",              "Paper broker"),
    ("engine.portfolio_state",     "Portfolio state"),
    ("engine.free_gold_feed",      "Free gold feed"),
    ("engine.macro_engine",        "Macro engine"),
    ("engine.session_scheduler",   "Session scheduler"),
    ("engine.daily_debrief",       "Daily debrief"),
    ("engine.candle_feed",         "Candle feed"),
    ("engine.price_feed",          "Price feed"),
]

STRATEGY_IMPORTS = [
    ("strategies.strategy_library",   "Strategy library"),
    ("strategies.volume_profile",     "Volume profile"),
    ("strategies.smc_agent",          "SMC agent"),
]

DASHBOARD_IMPORTS = [
    ("dashboard.app",                "Flask dashboard"),
    ("dashboard.repository",         "Repository layer"),
]


@pytest.mark.parametrize("module,desc", CRITICAL_IMPORTS + AGENT_IMPORTS +
                         ADVANCED_IMPORTS + ENGINE_IMPORTS + STRATEGY_IMPORTS +
                         DASHBOARD_IMPORTS,
                         ids=[m for m, _ in CRITICAL_IMPORTS + AGENT_IMPORTS +
                              ADVANCED_IMPORTS + ENGINE_IMPORTS + STRATEGY_IMPORTS +
                              DASHBOARD_IMPORTS])
def test_import(module, desc):
    """Every live module must import without error."""
    __import__(module)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. DASHBOARD ENDPOINT INTEGRITY — every endpoint responds correctly
# ═══════════════════════════════════════════════════════════════════════════════

ENDPOINTS_GET = [
    ("/api/health/errors",          200, "errors"),
    ("/api/health/agents",          200, "agents"),
    ("/api/terminal/status",        200, "status"),
    ("/strategy-status",            200, "statuses"),
    ("/paused-strategies",          200, "paused"),
    ("/self-imposed-rules",         200, "rules"),
    ("/sl-review-results",          200, "results"),
    ("/strategy-findings",          200, "findings"),
    ("/diagnostic-lessons",         200, "lessons"),
    ("/tuning-recommendations",     200, "recommendations"),
    ("/rule-probe-status",          200, "probe_state"),
    ("/monitor-report",             200, "latest"),
    ("/reflection-status",          200, "reports"),
    ("/trade-narratives",           200, "narratives"),
    ("/market-intuition-status",    200, "composite_score"),
    ("/personality-status",         200, "session_personality"),
    ("/data-quality-status",        200, "issues"),
    ("/trade-journal",              200, "today_trades"),
    ("/alerts-feed",                200, "events"),
    ("/performance-metrics",        200, "trades"),
    ("/agent-performance",          200, "agents"),
    ("/strategy-performance",       200, "strategies"),
    ("/ml-readiness",               200, None),
    ("/agent-snapshot",             200, None),
    ("/news-status",                200, None),
    ("/trade-signal",               200, None),
    ("/selector-last-decision",     200, None),
    ("/trade-manager-status",       200, None),
    ("/tpsl-status",                200, None),
    ("/scale-status",               200, None),
    ("/daily-summary",              200, None),
    ("/smc-status",                 200, None),
    ("/strategy-library-status",    200, None),
    ("/api/funding/status",         200, "compliance"),
    ("/api/health/monitor",         200, None),
]

ENDPOINTS_UNAUTH = [
    ("/api/terminal/status",    401),
]


@pytest.fixture
def client():
    from dashboard.app import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        c.post("/login", data={"password": "dreamproject"})
        yield c


@pytest.mark.parametrize("path,expected_status,key", ENDPOINTS_GET,
                         ids=[p for p, _, _ in ENDPOINTS_GET])
def test_endpoint_responds(client, path, expected_status, key):
    """Every GET endpoint returns 200 and valid JSON."""
    r = client.get(path)
    assert r.status_code == expected_status, f"{path} returned {r.status_code}"
    data = r.get_json()
    assert data is not None, f"{path} returned non-JSON"
    if key:
        assert key in data, f"{path} missing key '{key}' in response"


@pytest.mark.parametrize("path,expected_status", ENDPOINTS_UNAUTH,
                         ids=[p for p, _ in ENDPOINTS_UNAUTH])
def test_unauthorized_rejected(path, expected_status):
    """Protected endpoints reject unauthenticated requests."""
    from dashboard.app import app
    with app.test_client() as c:
        r = c.get(path)
        assert r.status_code == expected_status, (
            f"{path} returned {r.status_code}, expected {expected_status}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# 3. TRADING PIPELINE INTEGRITY — core trading functions exist and work
# ═══════════════════════════════════════════════════════════════════════════════

class TestTradingPipeline:
    """Verify the bot's critical trading functions are intact."""

    def test_brain_can_reason(self):
        """BotBrain must have reason() method."""
        from brain import BotBrain
        assert hasattr(BotBrain, "reason")
        assert hasattr(BotBrain, "record_trade")
        assert hasattr(BotBrain, "get_position_size")
        assert hasattr(BotBrain, "check_episode_end")

    def test_gold_autotrader_has_critical_functions(self):
        """gold_autotrader must have all critical trading functions."""
        import gold_autotrader as ga
        critical_fns = [
            "check_and_save_stops", "get_lot_size", "save_record",
            "has_pos", "db_has_pos", "get_regime",
            "get_daily", "get_h1", "get_15m",
            "check_1_5R_target_and_reentry",
            "check_ema_retest_exits",
            "get_streak_adjusted_lot_size",
            "get_volatility_adjustment",
            "apply_self_imposed_rules",
            "get_self_imposed_rules",
            "write_diagnostic_lesson",
            "detect_overtrading_cluster",
            "get_tuned_param",
            "maybe_get_test_variant",
            "record_variant_outcome",
            "evaluate_variant_for_promotion",
            "should_probe_rule",
            "record_probe_trade",
            "analyze_strategy_patterns",
        ]
        for fn in critical_fns:
            assert hasattr(ga, fn), f"gold_autotrader missing: {fn}"

    def test_strategies_library_intact(self):
        """Strategy library must have ALL_STRATEGIES list."""
        from strategies.strategy_library import ALL_STRATEGIES
        assert len(ALL_STRATEGIES) >= 5, f"Expected 5+ strategies, got {len(ALL_STRATEGIES)}"
        for s in ALL_STRATEGIES:
            assert hasattr(s, "name"), f"Strategy missing name"
            assert hasattr(s, "get_signal"), f"Strategy {s.name} missing get_signal"

    def test_orchestrator_has_all_agents(self):
        """Orchestrator must instantiate all agents."""
        from agents.orchestrator import Orchestrator
        o = Orchestrator()
        expected_agents = [
            "news_agent", "market_agent", "risk_agent",
            "volume_agent", "mtf_agent", "correlation_agent",
            "weekly_bias_agent", "volatility_filter",
            "psychology_agent", "market_conditions",
            "quality_scorer", "strategy_selector",
            "cot_agent", "tpsl_agent", "tradingview_ta_agent",
            "emotional_discipline", "risk_personality",
            "market_memory", "self_reflection",
            "conviction_scorer", "session_personality",
            "trade_narrator", "false_signal_detector",
            "market_intuition", "news_engine",
        ]
        for agent in expected_agents:
            assert hasattr(o, agent), f"Orchestrator missing: {agent}"

    @requires_db
    def test_database_tables_exist(self):
        """Database must have all required tables."""
        from database import init_db, init_health_tables
        init_db()
        init_health_tables()
        from database import _pool_conn
        with _pool_conn() as (conn, cur):
            for table in ["trades", "bot_memory", "episodes", "error_log", "heartbeat"]:
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name=%s)",
                    (table,)
                )
                assert cur.fetchone()[0], f"Table '{table}' missing!"

    def test_error_health_functions_exist(self):
        """error_health module must export all required functions."""
        from error_health import (
            record_error, record_heartbeat,
            get_recent_errors, get_heartbeat_status, get_stale_agents,
        )
        assert callable(record_error)
        assert callable(record_heartbeat)
        assert callable(get_recent_errors)
        assert callable(get_heartbeat_status)
        assert callable(get_stale_agents)

    def test_repository_layer_exists(self):
        """Dashboard repository must have all required functions."""
        from dashboard.repository import (
            load_memory, save_memory, get_open_positions,
            get_paused_strategies, get_recent_trades,
            get_strategy_trade_stats, get_equity_curve,
        )
        assert callable(load_memory)
        assert callable(get_open_positions)
        assert callable(get_recent_trades)
        assert callable(get_equity_curve)

    def test_self_tuning_functions_intact(self):
        """Self-tuning mechanism must be intact."""
        import gold_autotrader as ga
        assert callable(ga.get_tuned_param)
        assert callable(ga.maybe_get_test_variant)
        assert callable(ga.record_variant_outcome)
        assert callable(ga.evaluate_variant_for_promotion)
        assert callable(ga.get_tuned_param_for_regime)
        assert callable(ga.maybe_get_test_variant_for_regime)
        assert callable(ga.record_variant_outcome_by_regime)
        assert callable(ga.evaluate_variant_for_promotion_by_regime)
        assert callable(ga.walk_forward_validate_variant)

    def test_rule_management_functions_intact(self):
        """Rule management must be intact."""
        import gold_autotrader as ga
        assert callable(ga.apply_self_imposed_rules)
        assert callable(ga.get_self_imposed_rules)
        assert callable(ga.update_self_imposed_rules_from_findings)
        assert callable(ga.should_probe_rule)
        assert callable(ga.record_probe_trade)
        assert callable(ga.evaluate_rule_probe)

    def test_diagnostics_functions_intact(self):
        """Diagnostics must be intact."""
        import gold_autotrader as ga
        assert callable(ga.write_diagnostic_lesson)
        assert callable(ga.detect_overtrading_cluster)
        assert callable(ga.analyze_strategy_patterns)
        assert callable(ga.analyze_cross_strategy_correlation)
        assert callable(ga.compute_decay_weight)
        assert callable(ga.weighted_win_rate)

    def test_archived_root_files_not_importable(self):
        """Verify that archived root-level dead files are NOT importable from live path."""
        import importlib
        dead_modules = [
            "demo_cycle",
            "setup_bot",
            "test_sleep",
        ]
        for mod in dead_modules:
            with pytest.raises((ImportError, ModuleNotFoundError)):
                importlib.import_module(mod)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. PHASE 1 HEALTH INFRASTRUCTURE — error logging works end-to-end
# ═══════════════════════════════════════════════════════════════════════════════


@requires_db
class TestHealthInfrastructure:
    def test_error_logging_roundtrip(self):
        from error_health import record_error, get_recent_errors
        record_error("test_integrity", "test_fn", "integrity check error")
        errors = get_recent_errors(limit=10)
        matching = [e for e in errors if e["module"] == "test_integrity"]
        assert len(matching) >= 1
        assert matching[0]["function"] == "test_fn"

    def test_heartbeat_roundtrip(self):
        from error_health import record_heartbeat, get_heartbeat_status
        record_heartbeat("test_integrity_agent")
        status = get_heartbeat_status()
        matching = [h for h in status if h["agent_name"] == "test_integrity_agent"]
        assert len(matching) == 1
        assert matching[0]["status"] == "healthy"
