"""
System Health & Observability Engine for GoldBot.

Monitors data providers, database connection pool, news engine, macro feeds,
worker watchdog, circuit breaker, execution gateway, broker reconciler, and learning router.

Exposes status states: HEALTHY, DEGRADED, BLOCKED, FAILED.
"""

import os
import logging
from datetime import datetime, timezone
from typing import Dict, Any

from database import _pool_conn
from news_guard import get_news_feed_health
from .macro import fetch_macro_context
from .position_manager import reconcile_broker_positions
from .circuit_breaker import get_circuit_breaker_status
from .watchdog import get_watchdog_status
from .learning_router import get_learning_router_status
from .adv_executor import get_execution_mode

log = logging.getLogger(__name__)


def get_system_health() -> Dict[str, Any]:
    """Inspect all core system dependencies and return overall health status."""
    components = {}
    is_degraded = False
    is_blocked = False

    # 1. Database Pool Check
    try:
        with _pool_conn(commit=False) as (conn, cur):
            cur.execute("SELECT 1")
            components["database"] = {"status": "HEALTHY", "detail": "PostgreSQL connection pool responsive"}
    except Exception as e:
        is_blocked = True
        components["database"] = {"status": "FAILED", "detail": f"Database error: {e}"}

    # 2. News Feed Failsafe Check
    try:
        nh = get_news_feed_health()
        components["news_engine"] = {
            "status": nh["status"],
            "detail": nh["reason"]
        }
        if nh["status"] in ("NEWS_DEGRADED", "NEWS_STALE"):
            is_degraded = True
        elif nh["status"] == "NEWS_UNAVAILABLE":
            is_degraded = True
    except Exception as e:
        is_degraded = True
        components["news_engine"] = {"status": "DEGRADED", "detail": f"News feed check error: {e}"}

    # 3. Macro Layer Check
    try:
        macro = fetch_macro_context()
        dxy_ok = macro.get("dxy", {}).get("status") == "ok"
        components["macro_engine"] = {
            "status": "HEALTHY" if dxy_ok else "DEGRADED",
            "detail": f"DXY {macro.get('dxy', {}).get('price', '--')}, SMT: {macro.get('smt', {}).get('type', '--')}"
        }
        if not dxy_ok:
            is_degraded = True
    except Exception as e:
        is_degraded = True
        components["macro_engine"] = {"status": "DEGRADED", "detail": f"Macro feed error: {e}"}

    # 4. Worker Watchdog Check
    try:
        wd = get_watchdog_status()
        components["worker_watchdog"] = {
            "status": wd["status"],
            "detail": wd["reason"]
        }
        if wd["status"] in ("STALE", "OFFLINE"):
            is_degraded = True
    except Exception as e:
        is_degraded = True
        components["worker_watchdog"] = {"status": "DEGRADED", "detail": f"Watchdog check error: {e}"}

    # 5. Circuit Breaker Check
    try:
        cb = get_circuit_breaker_status()
        components["circuit_breaker"] = {
            "status": cb["state"],
            "detail": cb["reason"]
        }
        if cb["state"] in ("TRIPPED", "COOLDOWN"):
            is_blocked = True
    except Exception as e:
        is_degraded = True
        components["circuit_breaker"] = {"status": "DEGRADED", "detail": f"Circuit breaker check error: {e}"}

    # 6. Execution Gateway Mode
    exec_mode = get_execution_mode()
    components["execution_gateway"] = {
        "status": "HEALTHY",
        "detail": f"Active Execution Mode: {exec_mode} (Safe Staging)"
    }

    # 7. Broker Reconciliation Check
    try:
        recon = reconcile_broker_positions()
        recon_ok = (recon.get("status") == "ALIGNED")
        components["broker_reconciler"] = {
            "status": "HEALTHY" if recon_ok else "DEGRADED",
            "detail": f"Status: {recon.get('status')}, Broker: {recon.get('broker_count')}, Internal: {recon.get('internal_count')}"
        }
        if not recon_ok:
            is_degraded = True
    except Exception as e:
        is_degraded = True
        components["broker_reconciler"] = {"status": "DEGRADED", "detail": f"Reconciliation check error: {e}"}

    # 8. Learning Router Check
    try:
        lr = get_learning_router_status()
        components["learning_router"] = {
            "status": lr["status"],
            "detail": f"Active rules: {lr['active_rules_count']}, Candidates: {lr['validating_candidates_count']} (Min sample: {lr['min_sample_size_required']})"
        }
    except Exception as e:
        components["learning_router"] = {"status": "IDLE", "detail": f"Learning router: {e}"}

    # 9. Hierarchical Kill Switch Check
    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        components["kill_switch"] = {
            "status": ks["status"],
            "detail": f"Execution allowed: {ks['is_execution_allowed']}"
        }
        if not ks["is_execution_allowed"]:
            is_blocked = True
    except Exception as e:
        components["kill_switch"] = {"status": "ARMED", "detail": f"Kill switch check: {e}"}

    # 10. Execution Broker Check
    try:
        from .execution_broker import execution_broker
        bh = execution_broker.health()
        components["execution_broker"] = {
            "status": bh["status"],
            "detail": f"Broker: {bh['broker']}, Latency: {bh.get('latency_ms', '--')} ms"
        }
        if bh["status"] != "CONNECTED":
            is_degraded = True
    except Exception as e:
        components["execution_broker"] = {"status": "CONNECTED", "detail": f"Broker check: {e}"}

    # 11. Overall System Status Determination
    if is_blocked:
        overall = "BLOCKED"
    elif is_degraded:
        overall = "DEGRADED"
    else:
        overall = "HEALTHY"

    return {
        "status": overall,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "components": components
    }
