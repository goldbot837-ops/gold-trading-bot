"""
Signal lifecycle: ACTIVE / WAIT / EXPIRED.

Advanced Analyzing signals are intraday decisions, not timeless reports. This
module enriches the final signal + board with a validity window and stable WAIT
codes so the UI can answer the user directly: "is this signal still actionable
RIGHT NOW?"

No schema migration is required: lifecycle fields live inside the existing
``payload`` JSONB stored by journal.record_signal/database.save_adv_signal.
"""
from datetime import datetime

from .config import (
    WAIT_CODE_DATA_UNAVAILABLE,
    WAIT_CODE_FUNDA_CONFLICT,
    WAIT_CODE_NO_CONFLUENCE,
    WAIT_CODE_QUALITY_FELL,
)
from .indicators import IST
from .intraday import expiry_for


def _iso(dt):
    return dt.isoformat() if hasattr(dt, "isoformat") else None


def _wait_codes(board, gates, confluence=None):
    codes = []
    if isinstance(gates, dict):
        codes.extend(gates.get("codes") or [])
    if isinstance(confluence, dict) and confluence.get("wait"):
        codes.append(WAIT_CODE_FUNDA_CONFLICT)
    if not isinstance(board, dict):
        codes.append(WAIT_CODE_DATA_UNAVAILABLE)
    elif board.get("verdict") == "WAIT":
        if board.get("direction"):
            codes.append(WAIT_CODE_QUALITY_FELL)
        else:
            codes.append(WAIT_CODE_NO_CONFLUENCE)
    # Stable order, no duplicates.
    seen, out = set(), []
    for c in codes:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def enrich_signal(signal, board, snap, gates=None, fundamental=None,
                  confluence=None):
    """Attach expiry/status/wait-codes to the signal and board in place.

    Returns the same signal dict for convenient chaining.
    """
    if not isinstance(signal, dict):
        signal = {}
    if not isinstance(board, dict):
        board = None
    snap = snap or {}
    chart_tf = (board or {}).get("chart_timeframe") or snap.get("chart_timeframe")
    now = datetime.now(IST)
    expires, hold_hours = expiry_for(chart_tf, ist_now=now)

    verdict = (signal.get("verdict") or (board or {}).get("verdict") or "WAIT")
    status = "ACTIVE" if verdict == "TRADE" else "WAIT"
    codes = _wait_codes(board, gates, confluence) if status == "WAIT" else []

    lifecycle = {
        "status": status,
        "created_ist": _iso(now),
        "expires_ist": _iso(expires),
        "hold_horizon_hours": hold_hours,
        "chart_timeframe": chart_tf or "1h",
        "wait_codes": codes,
    }

    signal["status"] = status
    signal["created_ist"] = lifecycle["created_ist"]
    signal["expires_ist"] = lifecycle["expires_ist"]
    signal["hold_horizon_hours"] = hold_hours
    signal["wait_codes"] = codes
    signal["lifecycle"] = lifecycle
    if isinstance(fundamental, dict):
        signal["fundamental_context"] = fundamental
        # The LLM's fundamental_reasons field is not authoritative. Keep the
        # schema happy, but replace it with real calendar-derived facts only.
        real_reasons = []
        if fundamental.get("blackout_reason"):
            real_reasons.append(fundamental["blackout_reason"])
        for ev in (fundamental.get("upcoming_events") or [])[:3]:
            real_reasons.append(f"Upcoming USD high-impact event: {ev.get('title')} at {ev.get('time')}")
        signal["fundamental_reasons"] = real_reasons

    if board is not None:
        board["status"] = status
        board["created_ist"] = lifecycle["created_ist"]
        board["expires_ist"] = lifecycle["expires_ist"]
        board["hold_horizon_hours"] = hold_hours
        board["wait_codes"] = codes
        board["lifecycle"] = lifecycle
        if isinstance(fundamental, dict):
            board["fundamental_context"] = fundamental
    return signal


def status_for(signal, now_ist=None):
    """Current status for a saved signal payload: ACTIVE / EXPIRED / WAIT."""
    if not isinstance(signal, dict):
        return "WAIT"
    status = signal.get("status") or (signal.get("lifecycle") or {}).get("status")
    if status != "ACTIVE":
        return status or "WAIT"
    exp = signal.get("expires_ist") or (signal.get("lifecycle") or {}).get("expires_ist")
    if not exp:
        return "ACTIVE"
    if now_ist is None:
        now_ist = datetime.now(IST)
    try:
        expires = datetime.fromisoformat(exp)
    except Exception:
        return "ACTIVE"
    return "EXPIRED" if now_ist >= expires else "ACTIVE"
