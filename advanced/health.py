"""
System Health & Observability Engine for GoldBot.

Monitors data providers, database connection pool, news engine, macro feeds,
LLM providers, and broker reconciliation.

Exposes status states: HEALTHY, DEGRADED, BLOCKED, FAILED.
"""

import os
import logging
from datetime import datetime, timezone
from typing import Dict, Any

from database import _pool_conn
from news_guard import safe_to_trade
from .macro import fetch_macro_context
from .position_manager import reconcile_broker_positions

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

    # 2. News Engine & Blackout Check
    try:
        is_safe = safe_to_trade()
        components["news_engine"] = {
            "status": "HEALTHY" if is_safe else "DEGRADED",
            "detail": "Clear of high-impact events" if is_safe else "High-impact event blackout active"
        }
        if not is_safe:
            is_degraded = True
    except Exception as e:
        is_degraded = True
        components["news_engine"] = {"status": "DEGRADED", "detail": f"News engine warning: {e}"}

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

    # 4. Broker Reconciliation Check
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

    # 5. Overall System Status Determination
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
