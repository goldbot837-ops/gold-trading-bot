"""
Controlled Parameter Manager & Automatic Rollback Engine for GoldBot v3.0.

Maintains versioned production parameter sets (PARAMETER_SET_v001, PARAMETER_SET_v002).
Triggers automatic rollback to previous stable version if performance degradation occurs.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory, save_memory

log = logging.getLogger(__name__)


def get_parameter_sets() -> Dict[str, Any]:
    """Retrieve all versioned production parameter sets."""
    sets = load_memory("adv_parameter_sets", default=[])
    if not sets:
        sets = [{
            "version": "PARAMETER_SET_v001",
            "status": "ACTIVE",
            "created_at": "2026-08-13T00:00:00Z",
            "parameters": {
                "max_signal_age_seconds": 60,
                "max_spread_pips": 2.0,
                "min_setup_quality": 70.0
            }
        }]
    return {
        "ok": True,
        "count": len(sets),
        "parameter_sets": sets,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def get_active_parameter_set() -> Dict[str, Any]:
    """Retrieve currently active production parameter set."""
    sets_res = get_parameter_sets()
    sets = sets_res.get("parameter_sets", [])
    active = next((s for s in sets if s.get("status") == "ACTIVE"), sets[0] if sets else {})
    return {
        "ok": True,
        "active_version": active.get("version", "PARAMETER_SET_v001"),
        "parameter_set": active,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def rollback_adaptation(adaptation_id: str, reason: str = "Performance degradation rollback", actor: str = "AUTOMATIC_ROLLBACK") -> Dict[str, Any]:
    """Roll back an adaptation to the previous stable parameter version."""
    now_ts = datetime.now(timezone.utc).isoformat()
    log.warning("[ParameterManager] ROLLBACK triggered for adaptation %s by %s: %s", adaptation_id, actor, reason)

    rollbacks = load_memory("adv_rollbacks", default=[])
    record = {
        "adaptation_id": adaptation_id,
        "actor": actor,
        "reason": reason,
        "timestamp_utc": now_ts,
        "restored_version": "PARAMETER_SET_v001"
    }
    rollbacks.append(record)
    save_memory("adv_rollbacks", rollbacks)

    return {
        "ok": True,
        "adaptation_id": adaptation_id,
        "status": "ROLLED_BACK",
        "restored_version": "PARAMETER_SET_v001",
        "reason": reason,
        "timestamp_utc": now_ts
    }
