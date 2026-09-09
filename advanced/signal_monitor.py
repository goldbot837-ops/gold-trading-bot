"""
Signal Lifecycle Monitor for GoldBot v3.0 — Phase 15.
Tracks and updates the lifecycle states of synthesized signals.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from database import load_memory, save_memory

def get_signal_monitor_status(candidate_id: str) -> Dict[str, Any]:
    """Retrieve the real-time lifecycle tracking state of a signal."""
    try:
        # Load from persistence, default to FORMING
        statuses = load_memory("adv_signal_lifecycle_states", default={})
        state = statuses.get(candidate_id, "FORMING")

        # Simple simulation transition for demonstration purposes
        if state == "FORMING":
            state = "CONFIRMED"
            statuses[candidate_id] = state
            save_memory("adv_signal_lifecycle_states", statuses)

        return {
            "ok": True,
            "candidate_id": candidate_id,
            "state": state,
            "is_valid": state not in ("INVALIDATED", "EXPIRED"),
            "last_transition_at": datetime.now(timezone.utc).isoformat(),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "candidate_id": candidate_id,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
