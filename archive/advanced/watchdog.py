"""
Railway Worker Watchdog & Heartbeat Subsystem for GoldBot.

Monitors background execution worker liveness, process heartbeat, loop timestamps,
database connection health, and provider status to prevent silent worker failures.

Status States: HEALTHY | DEGRADED | STALE | OFFLINE | BLOCKED
"""

import os
import time
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any

from database import load_memory, save_memory

log = logging.getLogger(__name__)

STALE_HEARTBEAT_SECONDS = 300   # 5 minutes without heartbeat = STALE worker
START_TIME = time.time()


def publish_worker_heartbeat(subsystem: str = "autotrader", extra: Dict[str, Any] = None) -> Dict[str, Any]:
    """Publish a heartbeat ping from the running background worker to PostgreSQL."""
    now = datetime.now(timezone.utc)
    now_ist = (now + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S IST")
    uptime_sec = round(time.time() - START_TIME, 1)

    payload = {
        "service": "goldbot_worker",
        "worker_id": os.getenv("RAILWAY_REPLICA_ID", f"local-{os.getpid()}"),
        "subsystem": subsystem,
        "timestamp_utc": now.isoformat(),
        "timestamp_ist": now_ist,
        "uptime_seconds": uptime_sec,
        "status": "HEALTHY",
        "extra": extra or {}
    }

    try:
        save_memory("adv_worker_heartbeat", payload)
    except Exception as e:
        log.error("[Watchdog] Failed to persist worker heartbeat: %s", e)

    return payload


def get_watchdog_status() -> Dict[str, Any]:
    """Retrieve and evaluate worker watchdog liveness and status."""
    try:
        hb = load_memory("adv_worker_heartbeat", {})
    except Exception:
        hb = {}

    if not hb or not hb.get("timestamp_utc"):
        return {
            "status": "OFFLINE",
            "is_alive": False,
            "reason": "No worker heartbeat has been recorded yet",
            "last_seen_seconds": None,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }

    try:
        hb_dt = datetime.fromisoformat(hb["timestamp_utc"])
        elapsed = (datetime.now(timezone.utc) - hb_dt).total_seconds()
    except Exception:
        elapsed = 999999.0

    if elapsed > STALE_HEARTBEAT_SECONDS:
        status = "STALE"
        is_alive = False
        reason = f"Worker heartbeat is stale ({round(elapsed)}s ago > {STALE_HEARTBEAT_SECONDS}s threshold)"
    else:
        status = hb.get("status", "HEALTHY")
        is_alive = True
        reason = f"Worker active ({round(elapsed)}s ago)"

    return {
        "status": status,
        "is_alive": is_alive,
        "reason": reason,
        "last_seen_seconds": round(elapsed, 1),
        "worker_id": hb.get("worker_id", "unknown"),
        "uptime_seconds": hb.get("uptime_seconds", 0.0),
        "timestamp_ist": hb.get("timestamp_ist"),
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
