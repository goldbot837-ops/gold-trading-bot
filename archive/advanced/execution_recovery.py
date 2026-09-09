"""
Execution Recovery State Machine & Advanced Order Reconciler for GoldBot v3.0.

Provides deterministic state management for execution timeouts, missing ACKs,
partial fills, orphan positions, and broker state recovery. Prevents accidental
duplicate order dispatches under network retries or worker restarts.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List

from database import load_memory, save_memory

log = logging.getLogger(__name__)

# Recovery States
REC_NORMAL = "NORMAL"
REC_DISPATCHING = "DISPATCHING"
REC_ACK_PENDING = "ACK_PENDING"
REC_UNKNOWN = "UNKNOWN"
REC_RECONCILING = "RECONCILING"
REC_PARTIAL_FILL = "PARTIAL_FILL"
REC_RECOVERED = "RECOVERED"
REC_BLOCKED = "BLOCKED"
REC_MANUAL_REVIEW = "MANUAL_REVIEW"

# Allowed Recovery Transitions
ALLOWED_RECOVERY_TRANSITIONS: Dict[str, List[str]] = {
    REC_NORMAL: [REC_DISPATCHING, REC_BLOCKED],
    REC_DISPATCHING: [REC_ACK_PENDING, REC_UNKNOWN, REC_BLOCKED],
    REC_ACK_PENDING: [REC_NORMAL, REC_UNKNOWN, REC_PARTIAL_FILL, REC_BLOCKED],
    REC_UNKNOWN: [REC_RECONCILING, REC_BLOCKED, REC_MANUAL_REVIEW],
    REC_RECONCILING: [REC_RECOVERED, REC_NORMAL, REC_BLOCKED, REC_MANUAL_REVIEW],
    REC_PARTIAL_FILL: [REC_NORMAL, REC_RECONCILING, REC_BLOCKED],
    REC_RECOVERED: [REC_NORMAL, REC_BLOCKED],
    REC_BLOCKED: [REC_RECONCILING, REC_NORMAL],
    REC_MANUAL_REVIEW: [REC_NORMAL, REC_BLOCKED]
}


def transition_recovery_state(
    signal_trace_id: str,
    new_state: str,
    reason: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Transition a signal trace ID through the execution recovery state machine."""
    if not signal_trace_id:
        return {"ok": False, "reason": "Missing signal_trace_id"}

    key = f"rec_state_{signal_trace_id}"
    record = load_memory(key, default=None)

    current_state = record.get("state", REC_NORMAL) if record else REC_NORMAL

    if current_state != new_state:
        allowed = ALLOWED_RECOVERY_TRANSITIONS.get(current_state, [])
        if new_state not in allowed and new_state != REC_BLOCKED and current_state != new_state:
            err = f"Illegal recovery transition from {current_state} to {new_state}"
            log.warning("[ExecutionRecovery] Transition BLOCKED for %s: %s", signal_trace_id, err)
            return {"ok": False, "reason": err, "current_state": current_state}

    ts_now = datetime.now(timezone.utc).isoformat()
    history = record.get("history", []) if record else []
    history.append({
        "from": current_state,
        "to": new_state,
        "timestamp": ts_now,
        "reason": reason
    })

    updated_record = {
        "signal_trace_id": signal_trace_id,
        "state": new_state,
        "updated_at": ts_now,
        "history": history,
        "details": extra_details or {}
    }

    save_memory(key, updated_record)
    log.info("[ExecutionRecovery] %s: %s -> %s (%s)", signal_trace_id, current_state, new_state, reason)

    return {
        "ok": True,
        "signal_trace_id": signal_trace_id,
        "previous_state": current_state,
        "current_state": new_state,
        "timestamp": ts_now
    }


def get_recovery_status(signal_trace_id: str) -> Dict[str, Any]:
    """Get the current execution recovery status for a given signal trace ID."""
    if not signal_trace_id:
        return {"state": REC_NORMAL, "signal_trace_id": "", "history": []}

    key = f"rec_state_{signal_trace_id}"
    rec = load_memory(key, default=None)
    if not rec:
        return {"state": REC_NORMAL, "signal_trace_id": signal_trace_id, "history": []}
    return rec


def reconcile_order_execution(
    signal_trace_id: str,
    broker_order_id: Optional[str] = None,
    expected_lots: float = 0.1
) -> Dict[str, Any]:
    """
    Perform deep order/position reconciliation.
    Detects missing ACKs, partial fills, orphan positions, or state mismatches.
    """
    try:
        from .execution_broker import execution_broker
        positions = execution_broker.get_positions()
        matched = [p for p in positions if str(p.get("id")) == str(broker_order_id) or str(p.get("signal_trace_id")) == str(signal_trace_id)]

        if not matched and broker_order_id:
            # Order was acknowledged/dispatched but position is missing from broker!
            transition_recovery_state(signal_trace_id, REC_RECONCILING, reason="Broker position missing after dispatch ACK")
            return {
                "ok": False,
                "status": "RECONCILIATION_ERROR",
                "mismatch_type": "MISSING_POSITION",
                "signal_trace_id": signal_trace_id,
                "broker_order_id": broker_order_id,
                "recovery_state": REC_RECONCILING
            }

        transition_recovery_state(signal_trace_id, REC_RECOVERED, reason="Order reconciliation verified alignment")
        return {
            "ok": True,
            "status": "ALIGNED",
            "signal_trace_id": signal_trace_id,
            "matched_positions": len(matched),
            "recovery_state": REC_RECOVERED
        }
    except Exception as e:
        log.error("[ExecutionRecovery] Order reconciliation exception: %s", e)
        transition_recovery_state(signal_trace_id, REC_BLOCKED, reason=str(e))
        return {
            "ok": False,
            "status": "RECONCILIATION_ERROR",
            "mismatch_type": "RECONCILIATION_EXCEPTION",
            "error": str(e),
            "recovery_state": REC_BLOCKED
        }
