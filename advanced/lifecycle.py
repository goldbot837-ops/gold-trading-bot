"""
Signal lifecycle: ACTIVE / EXPIRED / BLOCKED.

Advanced Analyzing signals are intraday decisions, not timeless reports. This
module enriches the final signal + board with a validity window so the UI can
answer the user directly: "is this signal still actionable RIGHT NOW?"

Signals are always directional (TRADE verdict). When gates block execution
(market closed, news blackout), status becomes BLOCKED but the signal still
carries its directional content.

No schema migration is required: lifecycle fields live inside the existing
``payload`` JSONB stored by journal.record_signal/database.save_adv_signal.
"""
from datetime import datetime, timezone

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
    elif board.get("blocked"):
        # A blocked board is a degraded/unavailable state, NOT a WAIT verdict.
        # The signal stays directional; the code communicates the block reason.
        codes.append(WAIT_CODE_DATA_UNAVAILABLE)
        if not board.get("direction"):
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

    verdict = (signal.get("verdict") or (board or {}).get("verdict") or "TRADE")
    # Verdict is always TRADE and the signal always carries a direction. A gate
    # block (market closed / news blackout) sets status=BLOCKED but never
    # changes the verdict or discards the directional signal — the user still
    # sees the best-available LONG/SHORT analysis, flagged BLOCKED + degraded.
    if (isinstance(board, dict) and board.get("blocked")) or signal.get("geometry_validated") is False or (signal.get("rr_value") is not None and float(signal.get("rr_value")) < 1.0) or signal.get("rr_ok") is False:
        status = "BLOCKED"
        codes = _wait_codes(board, gates, confluence)
    else:
        status = "ACTIVE"
        codes = []

    lifecycle = {
        "status": status,
        "created_ist": _iso(now),
        "expires_ist": _iso(expires),
        "hold_horizon_hours": hold_hours,
        "chart_timeframe": chart_tf or "1h",
        "wait_codes": codes,
    }

    signal["status"] = status
    signal["validation_state"] = status
    signal["created_ist"] = lifecycle["created_ist"]
    signal["expires_ist"] = lifecycle["expires_ist"]
    signal["hold_horizon_hours"] = hold_hours
    signal["wait_codes"] = codes
    signal["lifecycle"] = lifecycle
    if isinstance(fundamental, dict):
        signal["fundamental_context"] = fundamental
        real_reasons = []
        if fundamental.get("blackout_reason"):
            real_reasons.append(fundamental["blackout_reason"])
        for ev in (fundamental.get("upcoming_events") or [])[:3]:
            real_reasons.append(f"Upcoming USD high-impact event: {ev.get('title')} at {ev.get('time')}")
        signal["fundamental_reasons"] = real_reasons

    if board is not None:
        board["status"] = status
        board["validation_state"] = status
        board["created_ist"] = lifecycle["created_ist"]
        board["expires_ist"] = lifecycle["expires_ist"]
        board["hold_horizon_hours"] = hold_hours
        board["wait_codes"] = codes
        board["lifecycle"] = lifecycle
        if isinstance(fundamental, dict):
            board["fundamental_context"] = fundamental
    return signal


def status_for(signal, now_ist=None):
    """Current status for a saved signal payload: ACTIVE / EXPIRED / BLOCKED."""
    if not isinstance(signal, dict):
        return "ACTIVE"
    status = signal.get("status") or (signal.get("lifecycle") or {}).get("status")
    if status != "ACTIVE":
        return status or "ACTIVE"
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


# ── Phase 9 Execution Lifecycle State Machine ──────────────────────────────────
STATE_SIGNAL_CREATED = "SIGNAL_CREATED"
STATE_VALIDATED = "VALIDATED"
STATE_REJECTED = "REJECTED"
STATE_APPROVED = "APPROVED"
STATE_DISPATCHED = "DISPATCHED"
STATE_BROKER_ACK = "BROKER_ACK"
STATE_OPEN = "OPEN"
STATE_PARTIAL = "PARTIAL"
STATE_TP1 = "TP1"
STATE_TP2 = "TP2"
STATE_TP3 = "TP3"
STATE_BREAKEVEN = "BREAKEVEN"
STATE_TRAILING = "TRAILING"
STATE_SL = "SL"
STATE_CLOSED = "CLOSED"
STATE_RECONCILED = "RECONCILED"
STATE_JOURNALED = "JOURNALED"
STATE_FAILED = "FAILED"

ALLOWED_TRANSITIONS = {
    STATE_SIGNAL_CREATED: [STATE_VALIDATED, STATE_REJECTED, STATE_FAILED],
    STATE_VALIDATED: [STATE_APPROVED, STATE_REJECTED, STATE_FAILED],
    STATE_APPROVED: [STATE_DISPATCHED, STATE_REJECTED, STATE_FAILED],
    STATE_DISPATCHED: [STATE_BROKER_ACK, STATE_FAILED, STATE_REJECTED],
    STATE_BROKER_ACK: [STATE_OPEN, STATE_FAILED, STATE_REJECTED],
    STATE_OPEN: [STATE_PARTIAL, STATE_TP1, STATE_TP2, STATE_TP3, STATE_BREAKEVEN, STATE_TRAILING, STATE_SL, STATE_CLOSED, STATE_FAILED],
    STATE_PARTIAL: [STATE_TP2, STATE_TP3, STATE_BREAKEVEN, STATE_TRAILING, STATE_SL, STATE_CLOSED, STATE_FAILED],
    STATE_TP1: [STATE_TP2, STATE_TP3, STATE_BREAKEVEN, STATE_TRAILING, STATE_SL, STATE_CLOSED, STATE_FAILED],
    STATE_TP2: [STATE_TP3, STATE_BREAKEVEN, STATE_TRAILING, STATE_SL, STATE_CLOSED, STATE_FAILED],
    STATE_TP3: [STATE_CLOSED, STATE_FAILED],
    STATE_BREAKEVEN: [STATE_CLOSED, STATE_SL, STATE_FAILED],
    STATE_TRAILING: [STATE_CLOSED, STATE_SL, STATE_FAILED],
    STATE_SL: [STATE_CLOSED, STATE_FAILED],
    STATE_CLOSED: [STATE_RECONCILED, STATE_JOURNALED, STATE_FAILED],
    STATE_RECONCILED: [STATE_JOURNALED, STATE_FAILED],
    STATE_JOURNALED: [],
    STATE_REJECTED: [],
    STATE_FAILED: []
}


def transition_lifecycle_state(
    signal_trace_id: str,
    new_state: str,
    reason: str = None,
    extra_details: dict = None
) -> dict:
    """Transition a signal trace ID to a new lifecycle state."""
    if not signal_trace_id:
        return {"ok": False, "reason": "Missing signal_trace_id"}

    from database import load_memory, save_memory
    key = f"trc_state_{signal_trace_id}"
    record = load_memory(key, default=None)

    current_state = record.get("state", STATE_SIGNAL_CREATED) if record else STATE_SIGNAL_CREATED

    if current_state != new_state:
        allowed = ALLOWED_TRANSITIONS.get(current_state, [])
        if new_state not in allowed and new_state != STATE_FAILED and current_state != new_state:
            err = f"Illegal transition from {current_state} to {new_state}"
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

    return {
        "ok": True,
        "signal_trace_id": signal_trace_id,
        "previous_state": current_state,
        "current_state": new_state,
        "timestamp": ts_now
    }


def get_lifecycle_state(signal_trace_id: str) -> dict:
    """Retrieve current lifecycle state for a given signal_trace_id."""
    if not signal_trace_id:
        return {"state": STATE_SIGNAL_CREATED, "signal_trace_id": "", "history": []}

    from database import load_memory
    key = f"trc_state_{signal_trace_id}"
    rec = load_memory(key, default=None)
    if not rec:
        return {"state": STATE_SIGNAL_CREATED, "signal_trace_id": signal_trace_id, "history": []}
    return rec


def validate_and_route_wait(signal, board, snap, gates=None):
    """Enforce quality/safety contract before final signal emission.

    PERMANENT DIRECTIVE: G-BRAIN never emits a WAIT / NO_TRADE verdict. This
    function sets validation_state to VALID or BLOCKED only. Low-quality or
    time-frame-conflicting setups degrade to a BLOCKED (degraded) state so the
    directional signal and its safety gates stay intact — never a wait.
    The signal and board verdict remain TRADE and status ACTIVE.
    """
    from .config import QUALITY_WEAK_FLOOR, EXEC_MIN_RR, WAIT_CODE_QUALITY_FELL, WAIT_CODE_GEOMETRY_FAILED

    # 1. Directional conflict / Quality floor gating
    r4 = ((snap or {}).get("structure") or {}).get("4h", {}).get("regime")
    r1 = ((snap or {}).get("structure") or {}).get("1h", {}).get("regime")
    has_conflict = False
    if r4 in ("bullish", "bearish") and r1 in ("bullish", "bearish") and r4 != r1:
        has_conflict = True

    sc = signal.get("setup_confidence") or {}
    quality_score = sc.get("score", 50)

    is_low_quality = (quality_score < QUALITY_WEAK_FLOOR) or (has_conflict and quality_score < 50)

    # 2. R:R check
    rr_val = signal.get("rr_value")
    rr_too_low = False
    if rr_val is not None:
        try:
            if float(rr_val) < EXEC_MIN_RR:
                rr_too_low = True
        except (TypeError, ValueError):
            rr_too_low = True
    else:
        # If verdict is TRADE, it must have a valid R:R
        if signal.get("verdict") == "TRADE":
            rr_too_low = True

    # 3. Duplicate targets check
    t1 = signal.get("target_1")
    t2 = signal.get("target_2")
    t3 = signal.get("target_3")
    has_duplicate_targets = False
    if t1 is not None and t2 is not None and t3 is not None:
        if t1 == t2 or t2 == t3 or t1 == t3:
            has_duplicate_targets = True

    # 4. Safety Gates allowed check
    gates_blocked = False
    if gates and not gates.get("allowed", True):
        gates_blocked = True

    # 5. Geometry validation check — fail-closed on Geometry Engine failure
    geometry_failed = signal.get("geometry_validated") is False

    # Determine validation state. Per the permanent directive there is no WAIT
    # state: low-quality / time-frame-conflicting setups degrade to BLOCKED so
    # the directional signal and its safety gates stay intact.
    val_state = "VALID"
    reasons = []
    if gates_blocked or rr_too_low or has_duplicate_targets or is_low_quality or geometry_failed:
        val_state = "BLOCKED"
        if geometry_failed:
            reasons.append("Geometry Engine V2 validation failed — raw Brain geometry is UNVALIDATED")
        if gates_blocked:
            if isinstance(gates, dict) and gates.get("reasons"):
                reasons.extend(gates["reasons"])
            else:
                reasons.append("failed execution safety gates")
        if rr_too_low:
            reasons.append("R:R below execution floor")
        if has_duplicate_targets:
            reasons.append("duplicate targets")
        if is_low_quality:
            reasons.append("low quality score" if quality_score < QUALITY_WEAK_FLOOR
                           else "timeframe directional conflict — setup kept directional but degraded")

    # Append geometry-specific wait code when geometry validation failed
    if geometry_failed and WAIT_CODE_GEOMETRY_FAILED not in (signal.get("wait_codes") or []):
        _wc = signal.setdefault("wait_codes", [])
        if WAIT_CODE_GEOMETRY_FAILED not in _wc:
            _wc.append(WAIT_CODE_GEOMETRY_FAILED)

    # Set metadata
    signal["validation_state"] = val_state
    if board:
        board["validation_state"] = val_state

    # Always ensure verdict is TRADE, but set status to BLOCKED when validation fails
    signal["verdict"] = "TRADE"
    if val_state == "BLOCKED":
        signal["status"] = "BLOCKED"
        if board:
            board["verdict"] = "TRADE"
            board["status"] = "BLOCKED"
    else:
        signal["status"] = "ACTIVE"
        if board:
            board["verdict"] = "TRADE"
            board["status"] = "ACTIVE"

    if val_state != "VALID":
        reason_str = ", ".join(reasons)
        signal["blocked_reason"] = reason_str
        signal["wait_reason"] = reason_str
        
        wait_codes = signal.setdefault("wait_codes", [])
        if WAIT_CODE_QUALITY_FELL not in wait_codes:
            wait_codes.append(WAIT_CODE_QUALITY_FELL)
        signal["wait_codes"] = wait_codes

        if board:
            board["blocked"] = True
            board["blocked_reason"] = reason_str
            board["wait_reason"] = reason_str
            board["wait_codes"] = wait_codes

        if "lifecycle" in signal:
            signal["lifecycle"]["status"] = "ACTIVE"
            signal["lifecycle"]["validation_state"] = val_state
            signal["lifecycle"]["wait_codes"] = wait_codes
        if board and "lifecycle" in board:
            board["lifecycle"]["status"] = "ACTIVE"
            board["lifecycle"]["validation_state"] = val_state
            board["lifecycle"]["wait_codes"] = wait_codes
    else:
        signal["blocked_reason"] = ""
        signal["wait_reason"] = ""
        if board:
            board["blocked"] = False
            board["blocked_reason"] = ""
            board["wait_reason"] = ""
        if "lifecycle" in signal:
            signal["lifecycle"]["status"] = "ACTIVE"
            signal["lifecycle"]["validation_state"] = "VALID"
        if board and "lifecycle" in board:
            board["lifecycle"]["status"] = "ACTIVE"
            board["lifecycle"]["validation_state"] = "VALID"


