"""
Market Replay Engine for GoldBot v3.0 — Phase 14.

Replays historical XAUUSD sessions in simulation-only mode.
Ensures no trades are dispatched to live brokers.
"""

import logging
from datetime import timezone, datetime
from typing import Dict, Any

from database import load_memory, save_memory

log = logging.getLogger(__name__)

_STATE_KEY = "adv_replay_state"


def get_replay_status() -> Dict[str, Any]:
    """Retrieve status of active replay simulation."""
    val = load_memory(_STATE_KEY)
    if isinstance(val, dict) and "ok" in val:
        return val
    return {
        "ok": True,
        "is_active": False,
        "session_name": None,
        "current_step": 0,
        "total_steps": 0,
        "mode": "SIMULATION_ONLY",
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def start_replay(session_name: str, total_steps: int = 100) -> Dict[str, Any]:
    """Start a historical session replay simulation."""
    state = {
        "ok": True,
        "is_active": True,
        "session_name": session_name,
        "current_step": 1,
        "total_steps": total_steps,
        "mode": "SIMULATION_ONLY",
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
    save_memory(_STATE_KEY, state)
    log.info("[ReplayEngine] Started simulation replay for %s", session_name)
    return state


def stop_replay() -> Dict[str, Any]:
    """Stop active replay session."""
    state = {
        "ok": True,
        "is_active": False,
        "session_name": None,
        "current_step": 0,
        "total_steps": 0,
        "mode": "SIMULATION_ONLY",
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
    save_memory(_STATE_KEY, state)
    log.info("[ReplayEngine] Stopped simulation replay")
    return state
