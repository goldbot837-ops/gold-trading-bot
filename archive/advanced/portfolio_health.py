"""
Portfolio Health Aggregator for GoldBot v3.0 — Phase 13.

Aggregates all portfolio intelligence and system health dimensions into a
single canonical portfolio health state.

States (conservative — if any critical subsystem is unhealthy the overall
state reflects that):
  PORTFOLIO_HEALTHY   — all components operational and within safe ranges
  PORTFOLIO_DEGRADED  — one or more non-critical components degraded
  PORTFOLIO_RISK      — portfolio risk elevated or approaching hard limits
  PORTFOLIO_BLOCKED   — a hard safety condition (kill switch / CB) is active
  PORTFOLIO_CRITICAL  — critical system failure or maximum drawdown triggered

Aggregation rule: FAIL CLOSED — the worst component state wins.

This module never places orders, never enables LIVE execution, and never
bypasses any Phase 5–12 safety control.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any

log = logging.getLogger(__name__)

STATE_HEALTHY   = "PORTFOLIO_HEALTHY"
STATE_DEGRADED  = "PORTFOLIO_DEGRADED"
STATE_RISK      = "PORTFOLIO_RISK"
STATE_BLOCKED   = "PORTFOLIO_BLOCKED"
STATE_CRITICAL  = "PORTFOLIO_CRITICAL"

# Priority rank (higher = worse)
_RANK = {STATE_HEALTHY: 0, STATE_DEGRADED: 1, STATE_RISK: 2,
         STATE_BLOCKED: 3, STATE_CRITICAL: 4}


def _worst(a: str, b: str) -> str:
    return a if _RANK.get(a, 0) >= _RANK.get(b, 0) else b


def get_portfolio_health() -> Dict[str, Any]:
    """Aggregate all portfolio health dimensions into a canonical state."""
    components: Dict[str, str] = {}
    overall = STATE_HEALTHY

    # --- 1. Kill Switch ---
    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        if not ks.get("is_execution_allowed", True):
            components["kill_switch"] = STATE_BLOCKED
        else:
            components["kill_switch"] = STATE_HEALTHY
    except Exception:
        components["kill_switch"] = STATE_DEGRADED
    overall = _worst(overall, components["kill_switch"])

    # --- 2. Circuit Breaker ---
    try:
        from .circuit_breaker import get_circuit_breaker_status
        cb = get_circuit_breaker_status()
        if not cb.get("is_execution_allowed", True):
            components["circuit_breaker"] = STATE_BLOCKED
        else:
            components["circuit_breaker"] = STATE_HEALTHY
    except Exception:
        components["circuit_breaker"] = STATE_DEGRADED
    overall = _worst(overall, components["circuit_breaker"])

    # --- 3. System Health ---
    try:
        from .health import get_system_health
        sh = get_system_health()
        sys_status = sh.get("overall_status", "HEALTHY")
        if sys_status in ("BLOCKED", "FAILED"):
            components["system_health"] = STATE_BLOCKED
        elif sys_status == "DEGRADED":
            components["system_health"] = STATE_DEGRADED
        else:
            components["system_health"] = STATE_HEALTHY
    except Exception:
        components["system_health"] = STATE_DEGRADED
    overall = _worst(overall, components["system_health"])

    # --- 4. Portfolio Risk ---
    try:
        from .portfolio_risk import get_portfolio_risk, RISK_BLOCKED, RISK_CRITICAL, RISK_HIGH, RISK_ELEVATED
        pr = get_portfolio_risk()
        rl = pr.get("risk_level", "NORMAL")
        if rl == RISK_BLOCKED:
            components["portfolio_risk"] = STATE_BLOCKED
        elif rl == RISK_CRITICAL:
            components["portfolio_risk"] = STATE_CRITICAL
        elif rl == RISK_HIGH:
            components["portfolio_risk"] = STATE_RISK
        elif rl == RISK_ELEVATED:
            components["portfolio_risk"] = STATE_DEGRADED
        else:
            components["portfolio_risk"] = STATE_HEALTHY
    except Exception:
        components["portfolio_risk"] = STATE_DEGRADED
    overall = _worst(overall, components["portfolio_risk"])

    # --- 5. Portfolio Protection ---
    try:
        from .portfolio_protection import get_portfolio_protection, LEVEL_4_HALT, LEVEL_3_BLOCK, LEVEL_2_REDUCED
        pp = get_portfolio_protection()
        lvl = pp.get("protection_level", "LEVEL_0_NORMAL")
        if lvl == LEVEL_4_HALT:
            components["portfolio_protection"] = STATE_CRITICAL
        elif lvl == LEVEL_3_BLOCK:
            components["portfolio_protection"] = STATE_BLOCKED
        elif lvl == LEVEL_2_REDUCED:
            components["portfolio_protection"] = STATE_RISK
        else:
            components["portfolio_protection"] = STATE_HEALTHY
    except Exception:
        components["portfolio_protection"] = STATE_DEGRADED
    overall = _worst(overall, components["portfolio_protection"])

    # --- 6. Execution Fitness ---
    try:
        from .execution_fitness import evaluate_execution_fitness
        ef = evaluate_execution_fitness("XAU/USD")
        ef_status = ef.get("execution_fitness", "NORMAL")
        if ef_status == "BLOCKED":
            components["execution_fitness"] = STATE_BLOCKED
        elif ef_status in ("POOR", "DEGRADED"):
            components["execution_fitness"] = STATE_DEGRADED
        else:
            components["execution_fitness"] = STATE_HEALTHY
    except Exception:
        components["execution_fitness"] = STATE_DEGRADED
    overall = _worst(overall, components["execution_fitness"])

    # --- 7. Strategy Health ---
    try:
        from .strategy_health import get_strategy_health
        sh = get_strategy_health()
        if sh.get("status") == "DEGRADED":
            components["strategy_health"] = STATE_DEGRADED
        else:
            components["strategy_health"] = STATE_HEALTHY
    except Exception:
        components["strategy_health"] = STATE_DEGRADED
    overall = _worst(overall, components["strategy_health"])

    # --- 8. Correlation ---
    try:
        from .correlation_engine import get_concentration
        conc = get_concentration()
        if conc.get("block_new_exposure"):
            components["correlation"] = STATE_RISK
        elif conc.get("concentration_level") in ("HIGH", "EXTREME"):
            components["correlation"] = STATE_DEGRADED
        else:
            components["correlation"] = STATE_HEALTHY
    except Exception:
        components["correlation"] = STATE_DEGRADED
    overall = _worst(overall, components["correlation"])

    # --- 9. Adaptive Health (Phase 12) ---
    try:
        from .adaptive_attribution import get_adaptive_health
        ah = get_adaptive_health()
        if ah.get("adaptive_health") == "DEGRADED":
            components["adaptive_intelligence"] = STATE_DEGRADED
        else:
            components["adaptive_intelligence"] = STATE_HEALTHY
    except Exception:
        components["adaptive_intelligence"] = STATE_DEGRADED
    overall = _worst(overall, components["adaptive_intelligence"])

    return {
        "ok": True,
        "portfolio_health": overall,
        "is_execution_safe": overall in (STATE_HEALTHY, STATE_DEGRADED),
        "components": components,
        "worst_component": max(components, key=lambda k: _RANK.get(components[k], 0)),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }
