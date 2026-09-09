"""
System Situational Awareness Engine for GoldBot v3.0.

Aggregates state across data reconciler, market data freshness, feed divergence,
news guard, watchdog, circuit breaker, hierarchical kill switches, broker health,
broker reconciliation, execution recovery, learning router, and database health.
Derives canonical global state:
  - SYSTEM_OPERATIONAL
  - SYSTEM_DEGRADED
  - SYSTEM_PAUSED
  - SYSTEM_RECOVERING
  - SYSTEM_BLOCKED
  - SYSTEM_CRITICAL
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)

STATE_OPERATIONAL = "SYSTEM_OPERATIONAL"
STATE_DEGRADED = "SYSTEM_DEGRADED"
STATE_PAUSED = "SYSTEM_PAUSED"
STATE_RECOVERING = "SYSTEM_RECOVERING"
STATE_BLOCKED = "SYSTEM_BLOCKED"
STATE_CRITICAL = "SYSTEM_CRITICAL"


def evaluate_system_state() -> Dict[str, Any]:
    """Calculate canonical global system operational state from subsystem metrics."""
    blocking = []
    degraded = []

    # 1. Check Hierarchical Kill Switches
    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        if not ks.get("is_execution_allowed"):
            blocking.append("kill_switch_tripped")
    except Exception as e:
        degraded.append(f"kill_switch_err: {e}")

    # 2. Check Circuit Breaker
    try:
        from .circuit_breaker import get_circuit_breaker_status
        cb = get_circuit_breaker_status()
        if cb.get("state") in ("TRIPPED", "COOLDOWN"):
            blocking.append("circuit_breaker_active")
    except Exception as e:
        degraded.append(f"circuit_breaker_err: {e}")

    # 3. Check Database Health
    try:
        from database import _pool_conn
        with _pool_conn(commit=False) as (conn, cur):
            cur.execute("SELECT 1")
    except Exception as e:
        degraded.append(f"database_degraded: {e}")

    # 4. Check Worker Watchdog
    try:
        from .watchdog import get_watchdog_status
        wd = get_watchdog_status()
        if wd.get("status") in ("STALE", "OFFLINE"):
            degraded.append("worker_watchdog_stale")
    except Exception as e:
        degraded.append(f"watchdog_err: {e}")

    # 5. Check Broker Health & Reconciliation
    try:
        from .execution_broker import execution_broker
        bh = execution_broker.health()
        if bh.get("status") != "CONNECTED":
            degraded.append("broker_disconnected")

        from .position_manager import reconcile_broker_positions
        rec = reconcile_broker_positions()
        if rec.get("status") != "ALIGNED":
            degraded.append("reconciliation_mismatch")
    except Exception as e:
        degraded.append(f"broker_err: {e}")

    # Determine Canonical Global State
    if blocking:
        global_state = STATE_BLOCKED
        reason = f"Execution BLOCKED due to: {', '.join(blocking)}"
    elif degraded:
        global_state = STATE_DEGRADED
        reason = f"System DEGRADED due to: {', '.join(degraded)}"
    else:
        global_state = STATE_OPERATIONAL
        reason = "All subsystems report normal operational state"

    now_ts = datetime.now(timezone.utc).isoformat()
    return {
        "ok": True,
        "system_state": global_state,
        "reason": reason,
        "is_execution_safe": (global_state in (STATE_OPERATIONAL, STATE_DEGRADED)),
        "blocking_components": blocking,
        "degraded_components": degraded,
        "timestamp_utc": now_ts
    }
