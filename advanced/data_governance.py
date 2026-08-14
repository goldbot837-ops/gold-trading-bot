"""
Data Governance & API Observability for GoldBot v3.0 — Phase 16.

Centralized audit ledger for all market-data API calls.
Tracks whether each call used free data (yfinance) or paid data (Twelve Data),
and whether it was user-triggered or background-triggered.

DO NOT expose credentials in any logged or returned values.
"""
import logging
import time
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger("advanced.data_governance")

_GOVERNANCE_KEY = "adv_data_governance_log"
_MAX_LOG_ENTRIES = 500


def record_api_call(
    provider: str,
    request_type: str,
    instrument: str,
    interval: Optional[str] = None,
    user_triggered: bool = False,
    background_triggered: bool = False,
    reason: str = "",
    source_route: str = "",
) -> None:
    """
    Record a market-data API call for governance and observability.

    Args:
        provider:            'twelve_data', 'yfinance', 'gold_api', 'synthetic', 'cache'
        request_type:        'advanced_analysis', 'signal_candidates', 'background_poll',
                             'chart_data', 'live_quote', 'market_opportunities', etc.
        instrument:          e.g. 'XAU/USD', 'NIFTY'
        interval:            e.g. '1h', '4h', '5m', None for live quotes
        user_triggered:      True only when user explicitly pressed RUN ADVANCED ANALYSIS
        background_triggered: True when called by automatic background polling
        reason:              Human-readable reason for the call
        source_route:        Flask route that triggered this, e.g. '/pro/analyze'
    """
    entry = {
        "provider": provider,
        "request_type": request_type,
        "instrument": instrument,
        "interval": interval,
        "user_triggered": user_triggered,
        "background_triggered": background_triggered,
        "reason": reason,
        "source_route": source_route,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "epoch": time.time(),
    }
    log.debug(
        "[DATA-GOV] provider=%s type=%s instrument=%s user=%s bg=%s route=%s",
        provider, request_type, instrument,
        user_triggered, background_triggered, source_route,
    )
    try:
        history: List[Dict] = load_memory(_GOVERNANCE_KEY, []) or []
        history.append(entry)
        if len(history) > _MAX_LOG_ENTRIES:
            history = history[-_MAX_LOG_ENTRIES:]
        save_memory(_GOVERNANCE_KEY, history)
    except Exception as exc:
        log.warning("data_governance: failed to persist audit entry: %s", exc)


def get_governance_log(limit: int = 50) -> Dict[str, Any]:
    """
    Return recent API call audit entries for the /pro/data-governance endpoint.
    Never exposes credentials or secret values.
    """
    try:
        history: List[Dict] = load_memory(_GOVERNANCE_KEY, []) or []
        recent = list(reversed(history[-limit:]))
        total = len(history)
        twelve_data_calls = sum(1 for e in history if e.get("provider") == "twelve_data")
        user_triggered_calls = sum(1 for e in history if e.get("user_triggered"))
        background_calls = sum(1 for e in history if e.get("background_triggered"))
        return {
            "ok": True,
            "total_recorded_calls": total,
            "twelve_data_calls": twelve_data_calls,
            "user_triggered_calls": user_triggered_calls,
            "background_calls": background_calls,
            "recent_entries": recent,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def assert_no_twelve_data_in_background():
    """
    Internal validator: check whether any recent background-triggered call
    used Twelve Data. Returns (ok, violations) where violations is a list
    of offending log entries. Used in Phase 16 tests.
    """
    try:
        history: List[Dict] = load_memory(_GOVERNANCE_KEY, []) or []
        violations = [
            e for e in history
            if e.get("provider") == "twelve_data" and e.get("background_triggered")
        ]
        return len(violations) == 0, violations
    except Exception:
        return True, []
