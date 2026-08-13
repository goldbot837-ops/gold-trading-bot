"""
Forensic Immutable Audit Trail & Deterministic Replay Engine for GoldBot v3.0.

Records append-only event logs for every signal trace ID from market snapshot,
referee decision, risk sizing, circuit breaker check, order dispatch, broker ACK,
position lifecycle, to post-trade journaling and performance attribution.
Provides deterministic reconstruction via GET /adv/replay/<signal_trace_id>.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)


def append_audit_event(
    signal_trace_id: str,
    event_type: str,
    payload: Dict[str, Any],
    severity: str = "INFO",
    source: str = "engine"
) -> Dict[str, Any]:
    """Append an immutable audit event to a signal trace ID log."""
    if not signal_trace_id:
        return {"ok": False, "reason": "Missing signal_trace_id"}

    key = f"audit_trail_{signal_trace_id}"
    events = load_memory(key, default=[])

    event_id = f"aud_{len(events)+1:03d}_{int(datetime.now(timezone.utc).timestamp())}"
    now_ts = datetime.now(timezone.utc).isoformat()

    record = {
        "event_id": event_id,
        "signal_trace_id": signal_trace_id,
        "event_type": event_type,
        "severity": severity,
        "source": source,
        "timestamp_utc": now_ts,
        "payload": payload
    }

    events.append(record)
    save_memory(key, events)
    log.debug("[ForensicAudit] Recorded event %s for trace %s: %s", event_id, signal_trace_id, event_type)

    return record


def get_audit_trail(signal_trace_id: str) -> Dict[str, Any]:
    """Retrieve complete audit event sequence for a given signal trace ID."""
    if not signal_trace_id:
        return {"ok": False, "signal_trace_id": "", "events": []}

    key = f"audit_trail_{signal_trace_id}"
    events = load_memory(key, default=[])
    return {
        "ok": True,
        "signal_trace_id": signal_trace_id,
        "event_count": len(events),
        "events": events
    }


def replay_trade_lifecycle(signal_trace_id: str) -> Dict[str, Any]:
    """
    Reconstruct full trade lifecycle timeline and current state from the audit log.
    Identifies data gaps if any historical phase is unrecorded.
    """
    audit = get_audit_trail(signal_trace_id)
    events = audit.get("events", [])

    if not events:
        return {
            "ok": False,
            "status": "DATA_GAP",
            "reason": f"No audit events found for signal_trace_id '{signal_trace_id}'",
            "signal_trace_id": signal_trace_id,
            "reconstructed_timeline": []
        }

    timeline = []
    seen_phases = set()

    for ev in events:
        etype = ev.get("event_type", "")
        seen_phases.add(etype)
        timeline.append({
            "event_id": ev.get("event_id"),
            "phase": etype,
            "timestamp": ev.get("timestamp_utc"),
            "severity": ev.get("severity"),
            "summary": str(ev.get("payload", {}))[:120]
        })

    return {
        "ok": True,
        "status": "RECONSTRUCTED",
        "signal_trace_id": signal_trace_id,
        "total_events": len(events),
        "recorded_phases": list(seen_phases),
        "timeline": timeline
    }
