"""Tests for error_health module — structured logging and heartbeat tracking."""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from database import init_health_tables, _pool_conn
from error_health import (
    record_error, record_heartbeat,
    get_stale_agents, get_heartbeat_status, get_recent_errors,
)

_HAS_DB = bool(os.environ.get("DATABASE_URL") or os.environ.get("RAILWAY_DATABASE_URL"))
requires_db = pytest.mark.skipif(not _HAS_DB, reason="No DATABASE_URL set — DB tests run on Railway only")


@pytest.fixture(autouse=True)
def setup_db():
    if _HAS_DB:
        init_health_tables()


@pytest.fixture(autouse=True)
def cleanup():
    yield
    if not _HAS_DB:
        return
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("DELETE FROM error_log WHERE module = 'test_module'")
            cur.execute("DELETE FROM heartbeat WHERE agent_name LIKE 'test_%'")
    except Exception:
        pass


# ── Resilience tests — no DB required ────────────────────────────────────────
class TestResilience:
    """These pass locally and on Railway — they verify graceful degradation."""

    def test_record_error_does_not_raise(self):
        record_error("", "", "", "")

    def test_record_heartbeat_does_not_raise(self):
        record_heartbeat("")

    def test_get_recent_errors_returns_list(self):
        result = get_recent_errors(limit=5)
        assert isinstance(result, list)

    def test_get_heartbeat_status_returns_list(self):
        result = get_heartbeat_status()
        assert isinstance(result, list)

    def test_get_stale_agents_returns_list(self):
        result = get_stale_agents(threshold_minutes=60)
        assert isinstance(result, list)


# ── Integration tests — require PostgreSQL ───────────────────────────────────
@requires_db
class TestRecordErrorDB:
    def test_writes_error_to_db(self):
        record_error("test_module", "test_fn", "something broke", "error")
        errors = get_recent_errors(limit=10)
        matching = [e for e in errors if e["module"] == "test_module"]
        assert len(matching) >= 1
        assert matching[0]["function"] == "test_fn"
        assert matching[0]["message"] == "something broke"
        assert matching[0]["severity"] == "error"

    def test_truncates_long_messages(self):
        long_msg = "x" * 5000
        record_error("test_module", "test_fn", long_msg, "warning")
        errors = get_recent_errors(limit=10)
        matching = [e for e in errors if e["module"] == "test_module"]
        assert len(matching) >= 1
        assert len(matching[0]["message"]) <= 2000


@requires_db
class TestRecordHeartbeatDB:
    def test_writes_heartbeat(self):
        record_heartbeat("test_orchestrator")
        status = get_heartbeat_status()
        matching = [h for h in status if h["agent_name"] == "test_orchestrator"]
        assert len(matching) == 1
        assert matching[0]["status"] == "healthy"

    def test_updates_existing_heartbeat(self):
        record_heartbeat("test_updater")
        record_heartbeat("test_updater")
        status = get_heartbeat_status()
        matching = [h for h in status if h["agent_name"] == "test_updater"]
        assert len(matching) == 1
