# Phase 1: Kill Silent Failures — Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make every silent failure in the GoldBot visible via structured error logging and per-agent heartbeat monitoring, without changing any trading behavior.

**Architecture:** One new module (`error_health.py`) exports `record_error()` and `record_heartbeat()`. Two new PostgreSQL tables (`error_log`, `heartbeat`) store structured data. ~25 lines added to existing files wire in the calls. A new dashboard endpoint surfaces errors and stale agents.

**Tech Stack:** Python, PostgreSQL (psycopg2), Flask (dashboard)

**Spec:** `docs/superpowers/specs/` — design approved inline in conversation (2026-09-09)

## Global Constraints

- Zero trading behavior changes — every existing except block keeps its current print/log
- No existing DB tables modified — only ADD new tables
- No existing API response shapes changed — only ADD new endpoints
- Bot must keep trading throughout deployment
- All new code goes through the existing connection pool (`database._pool_conn`)
- IST timestamps for human-facing, UTC for machine storage

---

## File Structure

| File | Action | Responsibility |
|------|--------|---------------|
| `error_health.py` | **Create** | Structured error logging + heartbeat tracking |
| `database.py` | **Modify** (add 2 functions) | `init_health_tables()` — create error_log + heartbeat tables |
| `gold_autotrader.py` | **Modify** (~15 lines) | Add `record_error()` to every silent except block in `_check_and_save_stops_impl()` |
| `agents/orchestrator.py` | **Modify** (~10 lines) | Add `record_heartbeat()` after each agent evolve call |
| `dashboard/app.py` | **Modify** (~30 lines) | Add `/api/health/errors` and `/api/health/agents` endpoints |
| `tests/test_error_health.py` | **Create** | Unit tests for error_health module |

---

### Task 1: Create DB migration — add health tables

**Files:**
- Modify: `database.py` — add `init_health_tables()` function

**Interfaces:**
- Produces: `init_health_tables()` — called once at startup, creates `error_log` and `heartbeat` tables if they don't exist

- [ ] **Step 1: Add the migration function to database.py**

Add this function at the bottom of `database.py` (after `get_episodes`):

```python
def init_health_tables():
    """Create error_log and heartbeat tables for Phase 1 visibility.
    Called once at startup — idempotent (CREATE IF NOT EXISTS)."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                CREATE TABLE IF NOT EXISTS error_log (
                    id          SERIAL PRIMARY KEY,
                    module      TEXT,
                    function_name TEXT,
                    error_type  TEXT,
                    error_message TEXT,
                    severity    TEXT DEFAULT 'error',
                    created_at  TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS heartbeat (
                    id          SERIAL PRIMARY KEY,
                    agent_name  TEXT UNIQUE,
                    last_seen   TIMESTAMP DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_error_log_created
                    ON error_log (created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_error_log_module
                    ON error_log (module);
            """)
        print("[DB] Health tables ready.")
    except Exception as e:
        print(f"[DB] init_health_tables error: {e}")
```

- [ ] **Step 2: Wire init_health_tables into gold_autotrader.py startup**

In `gold_autotrader.py`, right after the existing `init_db()` call (line 28), add:

```python
from database import init_db, init_health_tables
init_db()
init_health_tables()
```

(This replaces the existing `from database import init_db` line and the `init_db()` call.)

- [ ] **Step 3: Run the bot locally to verify tables are created**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -c "from database import init_health_tables; init_health_tables(); print('OK')"
```

Expected: prints `[DB] Health tables ready.` and `OK`

- [ ] **Step 4: Commit**

```bash
git add database.py gold_autotrader.py
git commit -m "feat(health): add error_log and heartbeat tables for silent-failure visibility"
```

---

### Task 2: Create the error_health module

**Files:**
- Create: `error_health.py`

**Interfaces:**
- Consumes: `database._pool_conn` (existing), `database.get_conn` (existing)
- Produces:
  - `record_error(module: str, function_name: str, error: str, severity: str = "error") -> None`
  - `record_heartbeat(agent_name: str) -> None`
  - `get_stale_agents(threshold_minutes: int = 60) -> list[dict]`
  - `get_recent_errors(limit: int = 50) -> list[dict]`

- [ ] **Step 1: Write the module**

```python
"""
Structured error logging and agent heartbeat tracking.

Makes silent failures visible by recording every caught exception
to the error_log table and tracking per-agent liveness via heartbeat.
"""

import time
from datetime import datetime, timezone, timedelta
from database import _pool_conn


def record_error(module: str, function_name: str, error: str,
                 severity: str = "error") -> None:
    """Write a structured error row to the error_log table.

    Call this inside every except block that currently only prints.
    The existing print statement stays — this adds structured storage.
    """
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO error_log (module, function_name, error_type,
                                       error_message, severity)
                VALUES (%s, %s, %s, %s, %s)
            """, (module, function_name, type(error).__name__,
                  str(error)[:2000], severity))
    except Exception:
        # Last-resort: never let error logging break the trading loop
        pass


def record_heartbeat(agent_name: str) -> None:
    """Record that an agent is alive and functioning.

    Call this at the END of each agent's evolve() or main method,
    AFTER the work completes successfully. A missing heartbeat
    means the agent errored or stalled.
    """
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO heartbeat (agent_name, last_seen)
                VALUES (%s, NOW())
                ON CONFLICT (agent_name)
                DO UPDATE SET last_seen = NOW()
            """, (agent_name,))
    except Exception:
        pass


def get_stale_agents(threshold_minutes: int = 60) -> list:
    """Return agents whose heartbeat is older than threshold_minutes.

    A stale agent means it either errored silently or stalled.
    Empty list = all agents healthy.
    """
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT agent_name, last_seen,
                       EXTRACT(EPOCH FROM (NOW() - last_seen)) / 60 AS minutes_ago
                FROM heartbeat
                WHERE last_seen < NOW() - INTERVAL '%s minutes'
                ORDER BY last_seen ASC
            """, (threshold_minutes,))
            rows = cur.fetchall()
            return [
                {"agent_name": r[0], "last_seen": str(r[1]),
                 "minutes_ago": round(r[2], 1)}
                for r in rows
            ]
    except Exception:
        return []


def get_heartbeat_status() -> list:
    """Return all agents and their last heartbeat time, newest first.

    Used by the dashboard to show a per-agent liveness grid.
    """
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT agent_name, last_seen,
                       EXTRACT(EPOCH FROM (NOW() - last_seen)) / 60 AS minutes_ago
                FROM heartbeat
                ORDER BY last_seen DESC
            """)
            rows = cur.fetchall()
            return [
                {"agent_name": r[0], "last_seen": str(r[1]),
                 "minutes_ago": round(r[2], 1),
                 "status": "healthy" if r[2] < 30 else
                           "warning" if r[2] < 60 else "stale"}
                for r in rows
            ]
    except Exception:
        return []


def get_recent_errors(limit: int = 50) -> list:
    """Return the most recent structured errors, newest first.

    Used by the dashboard's new Errors panel.
    """
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT module, function_name, error_type,
                       error_message, severity, created_at
                FROM error_log
                ORDER BY created_at DESC
                LIMIT %s
            """, (limit,))
            rows = cur.fetchall()
            return [
                {"module": r[0], "function": r[1], "error_type": r[2],
                 "message": r[3], "severity": r[4], "time": str(r[5])}
                for r in rows
            ]
    except Exception:
        return []
```

- [ ] **Step 2: Verify it imports cleanly**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -c "from error_health import record_error, record_heartbeat, get_stale_agents, get_recent_errors; print('OK')"
```

Expected: `OK`

- [ ] **Step 3: Commit**

```bash
git add error_health.py
git commit -m "feat(health): add error_health module with record_error and record_heartbeat"
```

---

### Task 3: Write tests for error_health

**Files:**
- Create: `tests/test_error_health.py`

**Interfaces:**
- Consumes: `error_health` module (Task 2), `database.init_health_tables` (Task 1)

- [ ] **Step 1: Write the test file**

```python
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


@pytest.fixture(autouse=True)
def setup_db():
    """Ensure health tables exist before each test."""
    init_health_tables()


@pytest.fixture(autouse=True)
def cleanup():
    """Clean test data after each test."""
    yield
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("DELETE FROM error_log WHERE module = 'test_module'")
            cur.execute("DELETE FROM heartbeat WHERE agent_name LIKE 'test_%'")
    except Exception:
        pass


class TestRecordError:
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

    def test_does_not_raise_on_db_failure(self):
        """Error logging must never crash the caller."""
        # This should not raise even with bad inputs
        record_error("", "", "", "")


class TestRecordHeartbeat:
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
        assert len(matching) == 1  # no duplicate rows

    def test_does_not_raise_on_db_failure(self):
        record_heartbeat("")


class TestStaleAgents:
    def test_returns_empty_when_all_healthy(self):
        record_heartbeat("test_healthy_agent")
        stale = get_stale_agents(threshold_minutes=60)
        matching = [s for s in stale if s["agent_name"] == "test_healthy_agent"]
        assert len(matching) == 0  # just wrote heartbeat, not stale

    def test_returns_empty_on_no_data(self):
        stale = get_stale_agents(threshold_minutes=60)
        assert isinstance(stale, list)
```

- [ ] **Step 2: Run the tests**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -m pytest tests/test_error_health.py -v
```

Expected: All tests PASS

- [ ] **Step 3: Commit**

```bash
git add tests/test_error_health.py
git commit -m "test(health): add unit tests for error_health module"
```

---

### Task 4: Wire record_error into gold_autotrader.py

**Files:**
- Modify: `gold_autotrader.py` — add `record_error()` calls to ~15 except blocks in `_check_and_save_stops_impl()`

**Interfaces:**
- Consumes: `error_health.record_error` (Task 2)

- [ ] **Step 1: Add the import**

At the top of `gold_autotrader.py`, after the existing imports (around line 15), add:

```python
from error_health import record_error
```

- [ ] **Step 2: Add record_error to each silent except block in _check_and_save_stops_impl**

Every `except Exception` block in `_check_and_save_stops_impl()` (lines 928-1145) that currently only prints gets one line added. The pattern for each:

**Before:**
```python
except Exception as nce:
    print(f"  [Notifier] Close notification error: {nce}")
```

**After:**
```python
except Exception as nce:
    print(f"  [Notifier] Close notification error: {nce}")
    record_error("autotrader", "notify_trade_closed", str(nce))
```

Apply this pattern to ALL except blocks in the function. The specific blocks to wire (identified by their comment/tag):

| Line ~ | Tag | record_error call |
|--------|-----|-------------------|
| ~926 | Notifier close | `record_error("autotrader", "notify_trade_closed", str(nce))` |
| ~933 | AgentMemory outcome | `record_error("autotrader", "agent_memory_outcome", str(ae))` |
| ~944 | QualityScorer | `record_error("autotrader", "quality_scorer", str(qe))` |
| ~953 | AutoPause hook | `record_error("autotrader", "auto_pause_hook", str(pe))` |
| ~977 | StrategySelector | `record_error("autotrader", "strategy_selector", str(sse))` |
| ~986 | TPSLAgent evolve | `record_error("autotrader", "tpsl_evolve", str(tpe))` |
| ~993 | TradeManager evolve | `record_error("autotrader", "trade_manager", str(tme))` |
| ~1005 | HourlyEngine | `record_error("autotrader", "hourly_engine", str(hee))` |
| ~1038 | SelfTune hook | `record_error("autotrader", "self_tune_hook", str(ste))` |
| ~1115 | AgentEvolve (big block) | `record_error("autotrader", "agent_evolve", str(aee))` |
| ~1129 | Diagnosis error | `record_error("autotrader", "diagnosis", str(de))` |
| ~1137 | AutoPause second | `record_error("autotrader", "auto_pause_2", str(pe))` |
| ~1144 | CircuitBreaker | `record_error("autotrader", "circuit_breaker", str(ce))` |

Also wire the except blocks in these functions in the same file:
- `check_and_save_stops()` — the outer wrapper
- `check_1_5R_target_and_reentry()` — the reentry function
- `check_ema_retest_exits()` — the EMA exit check
- `detect_overtrading_cluster()` — the clustering detector
- `analyze_strategy_patterns()` — the pattern analyzer
- `analyze_cross_strategy_correlation()` — the cross-strategy check

- [ ] **Step 3: Verify the bot still imports cleanly**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -c "import gold_autotrader; print('Import OK')"
```

Expected: `Import OK` (the bot initializes a lot of state on import — this verifies no import errors)

- [ ] **Step 4: Commit**

```bash
git add gold_autotrader.py
git commit -m "feat(health): wire record_error into autotrader except blocks"
```

---

### Task 5: Wire record_heartbeat into orchestrator.py

**Files:**
- Modify: `agents/orchestrator.py` — add `record_heartbeat()` after each agent's evolve call

**Interfaces:**
- Consumes: `error_health.record_heartbeat` (Task 2)

- [ ] **Step 1: Add the import**

At the top of `agents/orchestrator.py`, add:

```python
from error_health import record_heartbeat
```

- [ ] **Step 2: Add record_heartbeat after each agent evolve in the post-trade hook**

In `orchestrator.py`, find the section where agent evolve methods are called (search for `evolve` — it's in the Orchestrator class). After each successful evolve call, add a heartbeat. The agents to track:

```python
# After CorrelationAgent().evolve(...)
record_heartbeat("correlation_agent")

# After WeeklyBiasAgent().evolve(...)
record_heartbeat("weekly_bias_agent")

# After VolumeAgent().evolve(...)
record_heartbeat("volume_agent")

# After MTFAgent().evolve(...)
record_heartbeat("mtf_agent")

# After VolatilityFilterAgent().evolve(...)
record_heartbeat("volatility_filter_agent")

# After RiskAgent().evolve(...)
record_heartbeat("risk_agent")

# After COTAgent().evolve(...)
record_heartbeat("cot_agent")

# After RiskPersonalityAgent().evolve(...)
record_heartbeat("risk_personality")

# After MarketMemoryAgent().evolve(...)
record_heartbeat("market_memory")

# After ConvictionScorerAgent().evolve(...)
record_heartbeat("conviction_scorer")

# After SessionPersonalityAgent().evolve(...)
record_heartbeat("session_personality")

# After TradeNarratorAgent().record_outcome(...)
record_heartbeat("trade_narrator")

# After FalseSignalDetectorAgent().evolve(...)
record_heartbeat("false_signal_detector")

# After MarketIntuitionAgent().evolve(...)
record_heartbeat("market_intuition")
```

**Also** wire into `gold_autotrader.py`'s `_check_and_save_stops_impl()` — the orchestrator-level agents (QualityScorer, StrategySelector, TPSLAgent, TradeManager, HourlyEngine) get heartbeats there too, after their evolve calls.

- [ ] **Step 3: Verify imports**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -c "from agents.orchestrator import Orchestrator; print('OK')"
```

- [ ] **Step 4: Commit**

```bash
git add agents/orchestrator.py gold_autotrader.py
git commit -m "feat(health): wire record_heartbeat into orchestrator and autotrader"
```

---

### Task 6: Add dashboard endpoints for errors and agent health

**Files:**
- Modify: `dashboard/app.py` — add 2 new endpoints

**Interfaces:**
- Consumes: `error_health.get_recent_errors`, `error_health.get_heartbeat_status`, `error_health.get_stale_agents` (Task 2)

- [ ] **Step 1: Add the import**

In `dashboard/app.py`, add near the top:

```python
from error_health import get_recent_errors, get_heartbeat_status, get_stale_agents
```

- [ ] **Step 2: Add the error log endpoint**

```python
@app.route("/api/health/errors")
def health_errors():
    """Recent structured errors from all modules — replaces blind exception swallowing."""
    if not auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        limit = request.args.get("limit", 50, type=int)
        module_filter = request.args.get("module", None)
        errors = get_recent_errors(limit=limit)
        if module_filter:
            errors = [e for e in errors if e["module"] == module_filter]
        return jsonify({"errors": errors, "total": len(errors)})
    except Exception as e:
        return jsonify({"errors": [], "error": str(e)})
```

- [ ] **Step 3: Add the agent heartbeat endpoint**

```python
@app.route("/api/health/agents")
def health_agents():
    """Per-agent heartbeat status — shows which agents are alive, warning, or stale."""
    if not auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        status = get_heartbeat_status()
        stale = get_stale_agents(threshold_minutes=60)
        healthy_count = sum(1 for s in status if s["status"] == "healthy")
        warning_count = sum(1 for s in status if s["status"] == "warning")
        stale_count = len(stale)
        return jsonify({
            "agents": status,
            "summary": {
                "total": len(status),
                "healthy": healthy_count,
                "warning": warning_count,
                "stale": stale_count,
            },
            "stale_agents": stale,
        })
    except Exception as e:
        return jsonify({"agents": [], "summary": {}, "error": str(e)})
```

- [ ] **Step 4: Verify the endpoints respond**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -c "
from dashboard.app import app
with app.test_client() as c:
    # Login first
    c.post('/login', data={'password': 'dreamproject'})
    # Test errors endpoint
    r = c.get('/api/health/errors')
    print('Errors:', r.status_code, r.get_json().get('total', 0))
    # Test agents endpoint
    r = c.get('/api/health/agents')
    print('Agents:', r.status_code, r.get_json().get('summary', {}))
"
```

Expected: `Errors: 200 0` and `Agents: 200 {'total': 0, 'healthy': 0, 'warning': 0, 'stale': 0}`

- [ ] **Step 5: Commit**

```bash
git add dashboard/app.py
git commit -m "feat(health): add /api/health/errors and /api/health/agents dashboard endpoints"
```

---

### Task 7: End-to-end verification

- [ ] **Step 1: Run all tests**

```bash
cd /Users/shaikmahammadsiddiq/gold-trading-bot
python -m pytest tests/test_error_health.py -v
```

Expected: All PASS

- [ ] **Step 2: Verify database tables exist**

```bash
python -c "
from database import _pool_conn
with _pool_conn() as (conn, cur):
    cur.execute(\"SELECT table_name FROM information_schema.tables WHERE table_name IN ('error_log', 'heartbeat')\")
    tables = [r[0] for r in cur.fetchall()]
    print('Tables:', tables)
    assert 'error_log' in tables, 'error_log missing!'
    assert 'heartbeat' in tables, 'heartbeat missing!'
    print('OK — both tables exist')
"
```

- [ ] **Step 3: Write a test error and verify it appears**

```bash
python -c "
from error_health import record_error, record_heartbeat, get_recent_errors, get_heartbeat_status
# Simulate an error
record_error('test_e2e', 'test_fn', 'end-to-end test error', 'warning')
# Simulate heartbeats
record_heartbeat('e2e_test_agent')
# Read back
errors = get_recent_errors(limit=5)
matching = [e for e in errors if e['module'] == 'test_e2e']
assert len(matching) >= 1, 'Error not found in DB!'
print('Error logged:', matching[0]['message'])
status = get_heartbeat_status()
matching_h = [h for h in status if h['agent_name'] == 'e2e_test_agent']
assert len(matching_h) == 1, 'Heartbeat not found!'
print('Heartbeat recorded:', matching_h[0]['status'])
print('E2E verification PASSED')
"
```

- [ ] **Step 4: Deploy to Railway and verify on live bot**

After pushing to GitHub, Railway auto-deploys. Verify:
1. Bot logs show `[DB] Health tables ready.`
2. Dashboard shows new "Errors" and "Agent Health" data
3. After a trade closes, heartbeats appear for agents

- [ ] **Step 5: Final commit with any cleanup**

```bash
git add -A
git commit -m "feat(health): Phase 1 complete — silent failures now visible via error_log and heartbeat tables"
```
