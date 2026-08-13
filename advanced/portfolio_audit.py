"""
Immutable Portfolio Audit Trail for GoldBot v3.0 — Phase 13.

Every portfolio-level decision (gate verdict, allocation change, protection
level change, governance action) is recorded as an immutable event in the
`adv_portfolio_events` list via `save_memory`.

Event schema:
  portfolio_event_id — unique event identifier
  signal_trace_id    — propagated signal trace
  strategy_id        — strategy that triggered the event (if applicable)
  event_type         — event classification
  decision           — gate/governance decision
  risk_state         — portfolio risk level at time of event
  protection_level   — portfolio protection level at time of event
  allocation         — strategy allocation at time of event
  exposure_r         — gross exposure at time of event
  reason             — deterministic explanation
  previous_state     — what changed from
  new_state          — what changed to
  parameter_version  — active parameter set version
  timestamp_utc      — event timestamp

The audit trail supports:
  - Complete Signal → Strategy → Gate → Position → Attribution replay
  - Governance accountability
  - Forensic investigation

Records are never deleted or modified.  Appends only.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)

_MEM_KEY = "adv_portfolio_events"


def _load_events() -> List[Dict[str, Any]]:
    return load_memory(_MEM_KEY, [])


def emit_portfolio_event(
    event_type: str,
    decision: str = "",
    signal_trace_id: str = "",
    strategy_id: str = "",
    reason: str = "",
    previous_state: str = "",
    new_state: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append an immutable event to the portfolio audit trail."""
    try:
        events = _load_events()
        event_id = f"pev_{len(events)+1:06d}_{int(datetime.now(timezone.utc).timestamp())}"
        now_ts = datetime.now(timezone.utc).isoformat()

        # Snapshot current portfolio state
        risk_state = "NORMAL"
        protection_level = "LEVEL_0_NORMAL"
        gross_r = 0.0
        param_version = "PARAMETER_SET_v001"

        try:
            from .portfolio_risk import get_portfolio_risk
            pr = get_portfolio_risk()
            risk_state = pr.get("risk_level", "NORMAL")
            gross_r = pr.get("total_open_risk_r", 0.0)
        except Exception:
            pass

        try:
            from .portfolio_protection import get_portfolio_protection
            pp = get_portfolio_protection()
            protection_level = pp.get("protection_level", "LEVEL_0_NORMAL")
        except Exception:
            pass

        try:
            from .parameter_manager import get_active_parameter_set
            ap = get_active_parameter_set()
            param_version = ap.get("active_version", "PARAMETER_SET_v001")
        except Exception:
            pass

        # Get current allocation for strategy
        allocation = None
        if strategy_id:
            try:
                from .strategy_registry import get_strategy
                sr = get_strategy(strategy_id)
                if sr.get("ok"):
                    allocation = sr.get("strategy", {}).get("current_allocation_pct")
            except Exception:
                pass

        record = {
            "portfolio_event_id": event_id,
            "signal_trace_id": signal_trace_id or "",
            "strategy_id": strategy_id or "",
            "event_type": event_type,
            "decision": decision or "",
            "risk_state": risk_state,
            "protection_level": protection_level,
            "allocation_pct": allocation,
            "gross_exposure_r": gross_r,
            "reason": reason or "",
            "previous_state": previous_state or "",
            "new_state": new_state or "",
            "parameter_version": param_version,
            "timestamp_utc": now_ts,
            **(extra or {}),
        }

        events.append(record)
        save_memory(_MEM_KEY, events)
        log.info("[PortfolioAudit] Event %s emitted: %s", event_id, event_type)
        return record
    except Exception as e:
        log.warning("[PortfolioAudit] emit_portfolio_event error: %s", e)
        return {}


def get_portfolio_audit(limit: int = 50) -> Dict[str, Any]:
    """Retrieve recent portfolio audit events."""
    try:
        events = _load_events()
        recent = events[-limit:] if len(events) > limit else events
        return {
            "ok": True,
            "total_events": len(events),
            "returned_events": len(recent),
            "events": list(reversed(recent)),  # newest first
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioAudit] get_portfolio_audit error: %s", e)
        return {
            "ok": True,
            "total_events": 0,
            "returned_events": 0,
            "events": [],
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def get_portfolio_audit_by_trace(signal_trace_id: str) -> Dict[str, Any]:
    """Retrieve all audit events for a specific signal trace ID."""
    if not signal_trace_id:
        return {"ok": False, "reason": "Missing signal_trace_id"}

    try:
        events = _load_events()
        matched = [e for e in events if e.get("signal_trace_id") == signal_trace_id]
        return {
            "ok": True,
            "signal_trace_id": signal_trace_id,
            "event_count": len(matched),
            "events": matched,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioAudit] get_portfolio_audit_by_trace error: %s", e)
        return {"ok": False, "reason": str(e), "signal_trace_id": signal_trace_id}


def get_portfolio_replay(signal_trace_id: str) -> Dict[str, Any]:
    """
    Reconstruct the full decision sequence for a signal trace ID.

    Combines portfolio events, portfolio gate decision, and system state
    into a complete forensic replay chain.
    """
    if not signal_trace_id:
        return {"ok": False, "reason": "Missing signal_trace_id"}

    try:
        # Audit events for this trace
        audit = get_portfolio_audit_by_trace(signal_trace_id)
        events = audit.get("events", [])

        # Gate decision for this trace (if stored)
        gate_decision = None
        try:
            from .portfolio_gate import get_portfolio_decision
            gate_decision = get_portfolio_decision(signal_trace_id)
        except Exception:
            pass

        return {
            "ok": True,
            "signal_trace_id": signal_trace_id,
            "replay_chain": {
                "audit_events": events,
                "gate_decision": gate_decision,
                "event_count": len(events),
            },
            "reconstruction_note": (
                "Replay includes all portfolio-level decisions for this trace. "
                "For broker-level execution details see the execution journal."
            ),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioAudit] get_portfolio_replay error: %s", e)
        return {"ok": False, "reason": str(e), "signal_trace_id": signal_trace_id}
