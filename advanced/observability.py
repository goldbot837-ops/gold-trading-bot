"""
Observability, Event Logging & Alerting Layer for GoldBot.

Provides structured system event logging, correlation tracking, deduplicated
alerting, and notification dispatch across trading execution, circuit-breaker trips,
and provider fault events.
"""

import os
import time
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)

# Cooldown to prevent alert storms (seconds)
ALERT_COOLDOWN_SECONDS = 300


def log_event(event_type: str, severity: str, message: str, subsystem: str = "core", metadata: Dict[str, Any] = None) -> Dict[str, Any]:
    """Record a structured observability event with correlation tracking."""
    now = datetime.now(timezone.utc)
    now_ist = (now + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S IST")
    correlation_id = f"evt_{uuid.uuid4().hex[:8]}"

    event = {
        "event_id": correlation_id,
        "event_type": event_type,
        "severity": severity.upper(),
        "subsystem": subsystem,
        "message": message,
        "metadata": metadata or {},
        "timestamp_utc": now.isoformat(),
        "timestamp_ist": now_ist
    }

    # Format log output
    log_msg = f"[{severity.upper()}] [{subsystem}] {message} (id: {correlation_id})"
    if severity.upper() == "CRITICAL":
        log.critical(log_msg)
    elif severity.upper() == "ERROR":
        log.error(log_msg)
    elif severity.upper() == "WARNING":
        log.warning(log_msg)
    else:
        log.info(log_msg)

    # Persist event in rolling history
    try:
        history = load_memory("adv_observability_events", [])
        history.append(event)
        if len(history) > 200:
            history = history[-200:]
        save_memory("adv_observability_events", history)
    except Exception as e:
        log.error("Failed to persist observability event: %s", e)

    # Dispatch alert if severe
    if severity.upper() in ("WARNING", "ERROR", "CRITICAL"):
        dispatch_alert(event_type, message, severity.upper())

    return event


def dispatch_alert(event_type: str, message: str, severity: str) -> bool:
    """Dispatch alert with deduplication cooldown to prevent alert storms."""
    now_ts = time.time()
    try:
        cooldowns = load_memory("adv_alert_cooldowns", {})
    except Exception:
        cooldowns = {}

    last_sent = cooldowns.get(event_type, 0)
    if now_ts - last_sent < ALERT_COOLDOWN_SECONDS:
        log.debug("[Observability] Suppressed duplicate alert for %s (cooldown active)", event_type)
        return False

    cooldowns[event_type] = now_ts
    try:
        save_memory("adv_alert_cooldowns", cooldowns)
    except Exception:
        pass

    # Optional integration with notifier.py / Telegram
    try:
        from notifier import send_telegram_message
        send_telegram_message(f"[{severity}] GoldBot Alert: {event_type}\n{message}")
    except Exception:
        pass

    log.info("[Observability] Dispatched alert: %s", event_type)
    return True


def get_recent_events(limit: int = 50) -> Dict[str, Any]:
    """Retrieve recent observability events."""
    try:
        events = load_memory("adv_observability_events", [])
    except Exception:
        events = []

    return {
        "count": len(events),
        "events": events[-limit:],
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
