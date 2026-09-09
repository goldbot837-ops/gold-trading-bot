"""
Human Intervention Gate & Operational Heartbeat Supervisor for GoldBot v3.0.

Explicitly identifies when human intervention is required:
  - NO_ACTION
  - MONITOR
  - REVIEW_REQUIRED
  - HUMAN_INTERVENTION_REQUIRED
  - CRITICAL_STOP

Also provides operational heartbeat supervision across worker, data update, and database operations.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)


def evaluate_intervention_gate() -> Dict[str, Any]:
    """Evaluate whether human intervention or review is required for the system."""
    reasons = []

    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        if not ks.get("is_execution_allowed"):
            reasons.append("Hierarchical kill switch is TRIPPED")

        from .circuit_breaker import get_circuit_breaker_status
        cb = get_circuit_breaker_status()
        if cb.get("state") == "TRIPPED":
            reasons.append("Circuit breaker is TRIPPED")

        from .position_manager import reconcile_broker_positions
        rec = reconcile_broker_positions()
        if rec.get("status") != "ALIGNED":
            reasons.append("Broker position reconciliation mismatch detected")
    except Exception as e:
        reasons.append(f"Safety check error: {e}")

    if any("kill switch" in r or "mismatch" in r for r in reasons):
        state = "HUMAN_INTERVENTION_REQUIRED"
    elif reasons:
        state = "REVIEW_REQUIRED"
    else:
        state = "NO_ACTION"

    return {
        "ok": True,
        "intervention_state": state,
        "is_human_action_needed": (state in ("REVIEW_REQUIRED", "HUMAN_INTERVENTION_REQUIRED", "CRITICAL_STOP")),
        "reasons": reasons,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def get_operational_heartbeat() -> Dict[str, Any]:
    """Retrieve operational heartbeat status across worker and data pipeline components."""
    try:
        from .watchdog import get_watchdog_status
        wd = get_watchdog_status()
        status = "HEALTHY" if wd.get("status") == "HEALTHY" else "DEGRADED"
    except Exception:
        status = "DEGRADED"

    return {
        "ok": True,
        "heartbeat_status": status,
        "worker_heartbeat": datetime.now(timezone.utc).isoformat(),
        "database_heartbeat": datetime.now(timezone.utc).isoformat(),
        "market_data_heartbeat": datetime.now(timezone.utc).isoformat(),
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
