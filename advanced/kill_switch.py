"""
Hierarchical Kill Switch System for GoldBot v3.0.

Provides multi-level fail-safe protection across 5 hierarchy levels:
  1. SYSTEM (Global emergency stop)
  2. STRATEGY (Specific strategy module stop)
  3. INSTRUMENT (Per-symbol stop, e.g. XAU/USD)
  4. BROKER (Per-broker connectivity/execution stop)
  5. USER_EMERGENCY (Manual user kill switch override)

Execution is allowed ONLY if ALL applicable kill switches are in ARMED state.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Tuple

from database import load_memory, save_memory

log = logging.getLogger(__name__)

LEVEL_SYSTEM = "SYSTEM"
LEVEL_STRATEGY = "STRATEGY"
LEVEL_INSTRUMENT = "INSTRUMENT"
LEVEL_BROKER = "BROKER"
LEVEL_USER = "USER_EMERGENCY"

STATE_ARMED = "ARMED"
STATE_TRIPPED = "TRIPPED"


def get_kill_switch_status() -> Dict[str, Any]:
    """Retrieve full hierarchical kill switch status."""
    try:
        switches = load_memory("adv_kill_switches", {})
    except Exception:
        switches = {}

    default_structure = {
        LEVEL_SYSTEM: {"state": STATE_ARMED, "reason": None, "tripped_at": None},
        LEVEL_STRATEGY: {"state": STATE_ARMED, "reason": None, "tripped_at": None},
        LEVEL_INSTRUMENT: {"state": STATE_ARMED, "reason": None, "tripped_at": None},
        LEVEL_BROKER: {"state": STATE_ARMED, "reason": None, "tripped_at": None},
        LEVEL_USER: {"state": STATE_ARMED, "reason": None, "tripped_at": None}
    }

    merged = {**default_structure, **switches}
    any_tripped = any(v.get("state") == STATE_TRIPPED for v in merged.values())

    return {
        "ok": True,
        "is_execution_allowed": not any_tripped,
        "status": "TRIPPED" if any_tripped else "ARMED",
        "switches": merged,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


def trip_kill_switch(level: str, reason: str, actor: str = "SYSTEM") -> Dict[str, Any]:
    """Trip a specific kill switch level."""
    status = get_kill_switch_status()
    switches = status["switches"]

    if level not in switches:
        level = LEVEL_SYSTEM

    now_ts = datetime.now(timezone.utc).isoformat()
    switches[level] = {
        "state": STATE_TRIPPED,
        "reason": reason,
        "tripped_at": now_ts,
        "actor": actor
    }

    save_memory("adv_kill_switches", switches)
    save_memory("kill_switch_active", True)
    log.error("[KillSwitch] TRIPPED level %s by %s: %s", level, actor, reason)

    return {
        "ok": True,
        "level": level,
        "state": STATE_TRIPPED,
        "reason": reason,
        "timestamp": now_ts
    }


def reset_kill_switch(level: str = "ALL", user_override: bool = True) -> Dict[str, Any]:
    """Re-arm a specific kill switch level or all switches."""
    status = get_kill_switch_status()
    switches = status["switches"]

    now_ts = datetime.now(timezone.utc).isoformat()

    if level == "ALL":
        for k in switches:
            switches[k] = {"state": STATE_ARMED, "reason": None, "tripped_at": None}
        save_memory("kill_switch_active", False)
    elif level in switches:
        switches[level] = {"state": STATE_ARMED, "reason": None, "tripped_at": None}

    save_memory("adv_kill_switches", switches)
    log.info("[KillSwitch] RESET/RE-ARMED level %s by user override", level)

    return {
        "ok": True,
        "level": level,
        "state": STATE_ARMED,
        "timestamp": now_ts
    }
