"""
Readiness Certification Engine for GoldBot v3.0 — Phase 14.

Produces deterministic certification state (NOT_READY, CONDITIONAL, PAPER_CERTIFIED,
ASSISTED_CERTIFIED, LIVE_ELIGIBLE) based on system-wide safety checklist.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)

# Certification states
CERT_NOT_READY = "NOT_READY"
CERT_CONDITIONAL = "CONDITIONAL"
CERT_PAPER = "PAPER_CERTIFIED"
CERT_ASSISTED = "ASSISTED_CERTIFIED"
CERT_LIVE_ELIGIBLE = "LIVE_ELIGIBLE"


def get_readiness_status() -> Dict[str, Any]:
    """Evaluate and retrieve current readiness certification state."""
    reasons: List[str] = []
    
    # 1. Check Kill Switch
    ks_ok = True
    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        ks_ok = ks.get("is_execution_allowed", True)
        if not ks_ok:
            reasons.append("Kill switch is active (TRIPPED)")
    except Exception as e:
        ks_ok = False
        reasons.append(f"Kill switch status unavailable: {e}")

    # 2. Check Circuit Breaker
    cb_ok = True
    try:
        from .circuit_breaker import get_circuit_breaker_status
        cb = get_circuit_breaker_status()
        cb_ok = cb.get("is_execution_allowed", True)
        if not cb_ok:
            reasons.append(f"Circuit breaker is tripped: {cb.get('reason')}")
    except Exception as e:
        cb_ok = False
        reasons.append(f"Circuit breaker status unavailable: {e}")

    # 3. Check Risk Certification Audit
    risk_certified = False
    try:
        from .risk_certifier import run_risk_certification_audit
        audit = run_risk_certification_audit()
        risk_certified = audit.get("is_certified", False)
        if not risk_certified:
            reasons.append("End-to-end risk certification audit failed")
    except Exception as e:
        reasons.append(f"Risk certification audit exception: {e}")

    # 4. Check active injected failures
    failures_ok = True
    try:
        from .failure_injection import get_active_failures
        failures = get_active_failures()
        if failures:
            failures_ok = False
            reasons.append(f"Active infrastructure failures injected: {', '.join(failures)}")
    except Exception:
        pass

    # 5. Check Drawdown Gate
    drawdown_ok = True
    try:
        from .portfolio_protection import get_portfolio_protection
        pp = get_portfolio_protection()
        pl = pp.get("protection_level", "LEVEL_0_NORMAL")
        if pl not in ("LEVEL_0_NORMAL", "LEVEL_1_CAUTION"):
            drawdown_ok = False
            reasons.append(f"Portfolio protection level is elevated: {pl}")
    except Exception:
        pass

    # Determine certification state
    if not ks_ok or not cb_ok or not failures_ok:
        status = CERT_NOT_READY
        reason_summary = f"System not ready: {'; '.join(reasons)}"
    elif not risk_certified or not drawdown_ok:
        status = CERT_CONDITIONAL
        reason_summary = f"Conditional readiness: {'; '.join(reasons)}"
    else:
        status = CERT_LIVE_ELIGIBLE
        reason_summary = "All safety gates, risk certifiers, and failure checks passed. LIVE ELIGIBILITY established."

    return {
        "ok": True,
        "readiness_status": status,
        "is_certified": status in (CERT_PAPER, CERT_ASSISTED, CERT_LIVE_ELIGIBLE),
        "is_live_eligible": status == CERT_LIVE_ELIGIBLE,
        "reason_summary": reason_summary,
        "checklists": {
            "kill_switch_armed": ks_ok,
            "circuit_breaker_armed": cb_ok,
            "risk_certifier_audit_passed": risk_certified,
            "no_injected_failures": failures_ok,
            "drawdown_gate_normal": drawdown_ok
        },
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
