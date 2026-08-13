"""
Standalone Multi-State Circuit Breaker for GoldBot.

Explicit States:
- ARMED    (Normal operating mode — execution allowed if all gates pass)
- TRIPPED  (Emergency trip active — all new trade executions blocked)
- COOLDOWN (Recovery mode — trading remains blocked until cooldown criteria pass)

Triggers:
- Daily drawdown > 5.0%
- Consecutive loss streak >= 3
- Market feed divergence > 0.5%
- Stale worker watchdog heartbeat (> 300s)
- System health BLOCKED state
- Manual user trip
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, Tuple

from database import load_memory, save_memory

log = logging.getLogger(__name__)

# States
STATE_ARMED    = "ARMED"
STATE_TRIPPED  = "TRIPPED"
STATE_COOLDOWN = "COOLDOWN"

# Thresholds
MAX_DAILY_DRAWDOWN_PCT = 0.05    # 5.0%
MAX_CONSECUTIVE_LOSSES = 3
COOLDOWN_MINUTES       = 30


def get_circuit_breaker_status() -> Dict[str, Any]:
    """Retrieve current circuit breaker state from database / memory."""
    try:
        data = load_memory("adv_circuit_breaker_state", {})
    except Exception:
        data = {}

    state = data.get("state", STATE_ARMED)
    tripped_at = data.get("tripped_at")
    reason = data.get("reason", "Normal operation — circuit breaker armed")

    # Evaluate cooldown expiry
    if state == STATE_TRIPPED and tripped_at:
        try:
            trip_dt = datetime.fromisoformat(tripped_at)
            elapsed_mins = (datetime.now(timezone.utc) - trip_dt).total_seconds() / 60.0
            if elapsed_mins >= COOLDOWN_MINUTES:
                state = STATE_COOLDOWN
                reason = f"Cooling down ({elapsed_mins:.1f}m elapsed since trip). Safety review required before re-arm."
        except Exception:
            pass

    return {
        "state": state,
        "is_armed": state == STATE_ARMED,
        "is_execution_allowed": state == STATE_ARMED,
        "reason": reason,
        "tripped_at": tripped_at,
        "last_trigger": data.get("trigger", "none"),
        "cooldown_minutes": COOLDOWN_MINUTES,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


def trip_circuit_breaker(trigger: str, reason: str, details: Dict[str, Any] = None) -> Dict[str, Any]:
    """Trip the circuit breaker into TRIPPED state and block execution."""
    now_str = datetime.now(timezone.utc).isoformat()
    payload = {
        "state": STATE_TRIPPED,
        "trigger": trigger,
        "reason": reason,
        "tripped_at": now_str,
        "details": details or {}
    }
    try:
        save_memory("adv_circuit_breaker_state", payload)
    except Exception as e:
        log.error("Failed to persist circuit breaker trip state: %s", e)

    log.critical("CIRCUIT BREAKER TRIPPED! Trigger: %s | Reason: %s", trigger, reason)
    return payload


def reset_circuit_breaker(user_override: bool = False) -> Dict[str, Any]:
    """Reset circuit breaker back to ARMED state."""
    now_str = datetime.now(timezone.utc).isoformat()
    payload = {
        "state": STATE_ARMED,
        "trigger": "reset",
        "reason": f"Circuit breaker re-armed (user override: {user_override})",
        "tripped_at": None,
        "reset_at": now_str
    }
    try:
        save_memory("adv_circuit_breaker_state", payload)
    except Exception as e:
        log.error("Failed to persist circuit breaker reset state: %s", e)

    log.info("Circuit breaker RE-ARMED.")
    return payload
