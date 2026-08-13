"""
Portfolio-Level Risk Gate & Final Referee for GoldBot v3.0 — Phase 13.

This is the last deterministic checkpoint BEFORE the existing Phase 5–12
execution gateway.  It integrates all portfolio intelligence inputs:

  Data health         → from system_state
  Market regime       → from regime
  Strategy health     → from strategy_health
  Execution fitness   → from execution_fitness
  Correlation         → from correlation_engine
  Current exposure    → from portfolio_risk
  Portfolio drawdown  → from portfolio_protection
  Capital allocation  → from capital_allocator
  Kill switch         → from kill_switch
  Circuit breaker     → from circuit_breaker

Gate decisions:
  PORTFOLIO_APPROVED   — all checks pass; proceed to execution gateway
  PORTFOLIO_REDUCED    — marginal conditions; reduce size before proceeding
  PORTFOLIO_BLOCKED    — hard safety condition active; do not proceed
  PORTFOLIO_HOLD       — temporarily inconclusive; wait for next evaluation cycle

Every decision produces a deterministic explanation and preserves the
signal_trace_id for full correlation through the audit trail.

This gate NEVER bypasses the existing Phase 5–12 execution gateway.
It adds a portfolio-level check UPSTREAM of it.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)

GATE_APPROVED = "PORTFOLIO_APPROVED"
GATE_REDUCED  = "PORTFOLIO_REDUCED"
GATE_BLOCKED  = "PORTFOLIO_BLOCKED"
GATE_HOLD     = "PORTFOLIO_HOLD"


def get_portfolio_decision(signal_trace_id: str = "") -> Dict[str, Any]:
    """
    Evaluate all portfolio-level conditions for a given signal trace ID.

    Returns a deterministic PORTFOLIO_* decision with full explanation.
    If signal_trace_id is empty the gate still evaluates current portfolio state.
    """
    blocking_conditions: List[str] = []
    reducing_conditions: List[str] = []
    hold_conditions: List[str] = []
    supporting_conditions: List[str] = []

    try:
        # --- 1. Kill Switch ---
        try:
            from .kill_switch import get_kill_switch_status
            ks = get_kill_switch_status()
            if not ks.get("is_execution_allowed", True):
                blocking_conditions.append("Kill switch is TRIPPED — execution blocked")
            else:
                supporting_conditions.append("Kill switch ARMED")
        except Exception as e:
            hold_conditions.append(f"Kill switch unavailable: {e}")

        # --- 2. Circuit Breaker ---
        try:
            from .circuit_breaker import get_circuit_breaker_status
            cb = get_circuit_breaker_status()
            if not cb.get("is_execution_allowed", True):
                blocking_conditions.append(f"Circuit breaker {cb.get('state','TRIPPED')} — execution blocked")
            else:
                supporting_conditions.append("Circuit breaker ARMED")
        except Exception as e:
            hold_conditions.append(f"Circuit breaker unavailable: {e}")

        # --- 3. System State ---
        try:
            from .system_state import evaluate_system_state, STATE_BLOCKED, STATE_CRITICAL
            ss = evaluate_system_state()
            state = ss.get("system_state", "SYSTEM_OPERATIONAL")
            if state in (STATE_BLOCKED, STATE_CRITICAL):
                blocking_conditions.append(f"System state is {state}")
            elif "DEGRADED" in state:
                reducing_conditions.append(f"System state DEGRADED — reduce portfolio exposure")
            else:
                supporting_conditions.append(f"System state {state}")
        except Exception as e:
            hold_conditions.append(f"System state unavailable: {e}")

        # --- 4. Portfolio Risk ---
        try:
            from .portfolio_risk import get_portfolio_risk, RISK_BLOCKED, RISK_CRITICAL, RISK_HIGH
            pr = get_portfolio_risk()
            rl = pr.get("risk_level", "NORMAL")
            if rl == RISK_BLOCKED:
                blocking_conditions.append("Portfolio risk level BLOCKED")
            elif rl == RISK_CRITICAL:
                blocking_conditions.append("Portfolio risk level CRITICAL — at hard limit")
            elif rl == RISK_HIGH:
                reducing_conditions.append("Portfolio risk HIGH — reduce position size")
            else:
                supporting_conditions.append(f"Portfolio risk {rl}")
        except Exception as e:
            hold_conditions.append(f"Portfolio risk unavailable: {e}")

        # --- 5. Concentration ---
        try:
            from .correlation_engine import get_concentration
            conc = get_concentration()
            if conc.get("block_new_exposure"):
                blocking_conditions.append(
                    f"Concentration block — {conc.get('concentration_level')} correlation risk"
                )
            elif conc.get("concentration_level") in ("HIGH", "EXTREME"):
                reducing_conditions.append("Elevated concentration — reduce new exposure")
            else:
                supporting_conditions.append(f"Concentration {conc.get('concentration_level', 'LOW')}")
        except Exception as e:
            hold_conditions.append(f"Concentration check unavailable: {e}")

        # --- 6. Execution Fitness ---
        try:
            from .execution_fitness import evaluate_execution_fitness
            ef = evaluate_execution_fitness("XAU/USD")
            if ef.get("execution_fitness") == "BLOCKED":
                blocking_conditions.append("Execution fitness BLOCKED")
            elif ef.get("execution_fitness") in ("POOR", "DEGRADED"):
                reducing_conditions.append("Degraded execution fitness — reduce size")
            else:
                supporting_conditions.append(f"Execution fitness {ef.get('execution_fitness', 'NORMAL')}")
        except Exception as e:
            hold_conditions.append(f"Execution fitness unavailable: {e}")

        # --- 7. Portfolio Protection ---
        try:
            from .portfolio_protection import get_portfolio_protection, LEVEL_4_HALT, LEVEL_3_BLOCK
            pp = get_portfolio_protection()
            level = pp.get("protection_level", "LEVEL_0_NORMAL")
            if level == LEVEL_4_HALT:
                blocking_conditions.append("Portfolio protection LEVEL_4_PORTFOLIO_HALT active")
            elif level == LEVEL_3_BLOCK:
                blocking_conditions.append("Portfolio protection LEVEL_3_NEW_TRADES_BLOCKED active")
            elif "LEVEL_2" in level:
                reducing_conditions.append("Portfolio protection LEVEL_2 — reduced risk mode")
        except Exception as e:
            hold_conditions.append(f"Portfolio protection unavailable: {e}")

        # --- 8. Capital Allocation ---
        try:
            from .capital_allocator import get_capital_allocation
            ca = get_capital_allocation()
            if ca.get("portfolio_blocked"):
                blocking_conditions.append("Capital allocator reports portfolio BLOCKED")
        except Exception as e:
            hold_conditions.append(f"Capital allocation unavailable: {e}")

    except Exception as e:
        log.warning("[PortfolioGate] Outer evaluation error: %s", e)
        hold_conditions.append(f"Gate evaluation partial failure: {e}")

    # --- Determine final gate decision ---
    if blocking_conditions:
        decision = GATE_BLOCKED
        primary_reason = f"BLOCKED by: {'; '.join(blocking_conditions)}"
    elif hold_conditions and not reducing_conditions and not supporting_conditions:
        decision = GATE_HOLD
        primary_reason = f"HOLD — key subsystems unavailable: {'; '.join(hold_conditions)}"
    elif reducing_conditions:
        decision = GATE_REDUCED
        primary_reason = f"REDUCED — marginal conditions: {'; '.join(reducing_conditions)}"
    else:
        decision = GATE_APPROVED
        primary_reason = "All portfolio checks passed"

    return {
        "ok": True,
        "signal_trace_id": signal_trace_id or "",
        "decision": decision,
        "primary_reason": primary_reason,
        "blocking_conditions": blocking_conditions,
        "reducing_conditions": reducing_conditions,
        "hold_conditions": hold_conditions,
        "supporting_conditions": supporting_conditions,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }
