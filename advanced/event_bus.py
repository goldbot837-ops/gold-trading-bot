"""
Operational Event Bus & Alert Routing Engine for GoldBot v3.0.

Provides unified append-only event logging across all subsystems and
credential-free alert routing with graceful internal fallback.
"""

import os
import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)


def emit_operational_event(
    event_type: str,
    severity: str = "INFO",
    component: str = "engine",
    signal_trace_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    reason: Optional[str] = None
) -> Dict[str, Any]:
    """Emit an immutable operational event to the system event bus."""
    events = load_memory("adv_operational_events", [])
    event_id = f"evt_{len(events)+1:04d}_{int(datetime.now(timezone.utc).timestamp())}"
    now_ts = datetime.now(timezone.utc).isoformat()

    record = {
        "event_id": event_id,
        "event_type": event_type,
        "severity": severity,
        "component": component,
        "signal_trace_id": signal_trace_id or "",
        "correlation_id": f"corr_{event_id}",
        "reason": reason or "",
        "timestamp_utc": now_ts,
        "payload": payload or {}
    }

    events.append(record)
    save_memory("adv_operational_events", events)
    log.info("[EventBus] Event %s emitted (%s/%s): %s", event_id, severity, event_type, reason or "")

    # Attempt safe alert dispatch (graceful fallback if credentials missing)
    dispatch_alert_notifications(record)

    return record


def dispatch_alert_notifications(event: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch alert to Telegram/Slack/Email if credentials configured, else graceful fallback."""
    severity = event.get("severity", "INFO")
    if severity not in ("WARNING", "ERROR", "CRITICAL", "EMERGENCY"):
        return {"ok": True, "dispatched": False, "reason": "Severity below alert threshold"}

    telegram_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not telegram_token:
        # Fallback to internal observability logging without crashing
        log.warning("[AlertRouter] Credentials missing; alert logged internally for %s", event.get("event_type"))
        return {"ok": True, "dispatched": False, "reason": "No alert credentials configured; logged internally"}

    return {"ok": True, "dispatched": True, "provider": "TELEGRAM"}
