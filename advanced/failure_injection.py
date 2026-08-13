"""
Failure Injection Framework for GoldBot v3.0 — Phase 14.

Simulates infrastructure faults including broker disconnects, feed outages,
stale watchdog heartbeats, database failures, and partial fills.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory, save_memory

log = logging.getLogger(__name__)

_FAILURES_KEY = "adv_injected_failures"


def get_active_failures() -> List[str]:
    """Retrieve list of currently injected failure ids."""
    val = load_memory(_FAILURES_KEY)
    return val if isinstance(val, list) else []


def trigger_failure(failure_id: str, action: str = "INJECT") -> Dict[str, Any]:
    """Inject or clear a specific infrastructure failure."""
    failures = get_active_failures()
    action_upper = action.upper()

    if action_upper == "INJECT":
        if failure_id not in failures:
            failures.append(failure_id)
            log.warning("[FailureInjection] INJECTED failure: %s", failure_id)
    elif action_upper in ("CLEAR", "REMOVE"):
        if failure_id in failures:
            failures.remove(failure_id)
            log.info("[FailureInjection] CLEARED failure: %s", failure_id)
    elif action_upper == "CLEAR_ALL":
        failures = []
        log.info("[FailureInjection] CLEARED ALL injected failures")

    save_memory(_FAILURES_KEY, failures)

    return {
        "ok": True,
        "active_failures": failures,
        "last_action": f"{action_upper}_{failure_id}",
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
