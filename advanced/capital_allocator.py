"""
Dynamic Capital Allocation Engine for GoldBot v3.0 — Phase 13.

Determines how much capital each eligible strategy may deploy based on:
  - Strategy fitness score
  - Current market regime
  - Execution fitness
  - Portfolio drawdown
  - Volatility
  - Correlation risk
  - Recent expectancy
  - Sample size adequacy
  - Anomaly status

Allocation states per strategy:
  INCREASE   — conditions support raising allocation toward maximum
  MAINTAIN   — current allocation is appropriate
  REDUCE     — conditions suggest partial allocation reduction
  HOLD       — continue current allocation pending more data
  ZERO       — allocation suspended (safety/health block)

Hard constraints (never bypassed):
  - Cannot allocate beyond configured maximum per strategy
  - Cannot increase allocation during BLOCKED portfolio state
  - Cannot override kill switches or circuit breakers
  - Cannot enable LIVE execution
  - Cannot increase allocation for strategies with < 20 trades or < 55% win rate

This module never places orders and never directly modifies execution parameters.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)

# Hard allocation constraints
MIN_SAMPLE_FOR_INCREASE = 20      # minimum trade sample before allocation can increase
MIN_WIN_RATE_FOR_INCREASE = 55.0  # minimum win rate (%) before allocation can increase
MAX_ALLOCATION_PCT = 35.0         # hard cap per strategy

ALLOC_INCREASE  = "INCREASE"
ALLOC_MAINTAIN  = "MAINTAIN"
ALLOC_REDUCE    = "REDUCE"
ALLOC_HOLD      = "HOLD"
ALLOC_ZERO      = "ZERO"


def _is_portfolio_blocked() -> bool:
    """Check whether any hard safety block is active."""
    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        if not ks.get("is_execution_allowed", True):
            return True
    except Exception:
        pass
    try:
        from .circuit_breaker import get_circuit_breaker_status
        cb = get_circuit_breaker_status()
        if not cb.get("is_execution_allowed", True):
            return True
    except Exception:
        pass
    try:
        from .portfolio_risk import get_portfolio_risk, RISK_BLOCKED, RISK_CRITICAL
        pr = get_portfolio_risk()
        if pr.get("risk_level") in (RISK_BLOCKED, RISK_CRITICAL):
            return True
    except Exception:
        pass
    return False


def _get_strategy_stats(strategy_id: str) -> Dict[str, Any]:
    """Pull win rate and sample count from existing journal data."""
    try:
        journal = load_memory("adv_journal", [])
        closed = [t for t in journal if t.get("status") == "CLOSED"
                  and t.get("strategy_id", "GOLD_SMC_CONFLUENCE") == strategy_id]
        wins = [t for t in closed if t.get("realized_pnl", 0.0) > 0.0]
        win_rate = (len(wins) / len(closed) * 100.0) if closed else 0.0
        return {"sample_count": len(closed), "win_rate": round(win_rate, 1)}
    except Exception:
        return {"sample_count": 0, "win_rate": 0.0}


def get_capital_allocation() -> Dict[str, Any]:
    """Calculate capital allocation recommendation for all active strategies."""
    try:
        from .strategy_registry import get_all_strategies, STATE_ACTIVE, STATE_SHADOW
        from .strategy_fitness import evaluate_strategy_fitness
        from .execution_fitness import evaluate_execution_fitness
        from .correlation_engine import get_concentration

        strategies = get_all_strategies().get("strategies", [])
        portfolio_blocked = _is_portfolio_blocked()
        concentration = get_concentration()
        concentration_blocked = concentration.get("block_new_exposure", False)

        allocations = []
        reserved_pct = 100.0

        for s in strategies:
            if s.get("status") not in (STATE_ACTIVE, STATE_SHADOW):
                continue

            sid = s["strategy_id"]
            max_alloc = s.get("max_allocation_pct", MAX_ALLOCATION_PCT)
            current_alloc = s.get("current_allocation_pct", 0.0)

            stats = _get_strategy_stats(sid)
            sample_count = stats["sample_count"]
            win_rate = stats["win_rate"]

            fitness = evaluate_strategy_fitness(sid)
            fitness_score = fitness.get("fitness_score_pct", 0.0)

            exec_fit = evaluate_execution_fitness("XAU/USD")
            exec_status = exec_fit.get("execution_fitness", "NORMAL")

            # Determine allocation recommendation
            reasons = []

            if portfolio_blocked:
                alloc_state = ALLOC_ZERO
                reasons.append("Portfolio is BLOCKED — all new allocation suspended")
            elif exec_status == "BLOCKED":
                alloc_state = ALLOC_ZERO
                reasons.append("Execution fitness BLOCKED")
            elif sample_count < MIN_SAMPLE_FOR_INCREASE:
                alloc_state = ALLOC_HOLD
                reasons.append(f"Insufficient sample ({sample_count} < {MIN_SAMPLE_FOR_INCREASE} trades)")
            elif win_rate < MIN_WIN_RATE_FOR_INCREASE:
                alloc_state = ALLOC_REDUCE
                reasons.append(f"Win rate {win_rate:.1f}% below minimum {MIN_WIN_RATE_FOR_INCREASE}%")
            elif concentration_blocked:
                alloc_state = ALLOC_HOLD
                reasons.append("Concentration block active — hold current allocation")
            elif fitness_score >= 80.0 and win_rate >= MIN_WIN_RATE_FOR_INCREASE and current_alloc < max_alloc:
                alloc_state = ALLOC_INCREASE
                reasons.append(f"Fitness {fitness_score:.1f}% and win rate {win_rate:.1f}% support increase")
            elif fitness_score >= 60.0:
                alloc_state = ALLOC_MAINTAIN
                reasons.append(f"Fitness {fitness_score:.1f}% supports maintaining current allocation")
            else:
                alloc_state = ALLOC_REDUCE
                reasons.append(f"Low fitness ({fitness_score:.1f}%) — reduce allocation")

            # Hard cap enforcement
            recommended_pct = min(current_alloc, max_alloc)
            if alloc_state == ALLOC_INCREASE:
                recommended_pct = min(current_alloc * 1.10, max_alloc)
            elif alloc_state == ALLOC_REDUCE:
                recommended_pct = max(current_alloc * 0.75, 0.0)
            elif alloc_state == ALLOC_ZERO:
                recommended_pct = 0.0

            reserved_pct -= recommended_pct

            allocations.append({
                "strategy_id": sid,
                "current_allocation_pct": round(current_alloc, 1),
                "recommended_allocation_pct": round(recommended_pct, 1),
                "max_allocation_pct": max_alloc,
                "allocation_state": alloc_state,
                "sample_count": sample_count,
                "win_rate_pct": win_rate,
                "fitness_score_pct": fitness_score,
                "reasons": reasons,
            })

        return {
            "ok": True,
            "portfolio_blocked": portfolio_blocked,
            "concentration_blocked": concentration_blocked,
            "strategy_allocations": allocations,
            "reserved_pct": round(max(0.0, reserved_pct), 1),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[CapitalAllocator] get_capital_allocation error: %s", e)
        return {
            "ok": True,
            "portfolio_blocked": False,
            "concentration_blocked": False,
            "strategy_allocations": [],
            "reserved_pct": 100.0,
            "error_detail": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def get_capital_allocation_for_strategy(strategy_id: str) -> Dict[str, Any]:
    """Retrieve capital allocation recommendation for a single strategy."""
    if not strategy_id:
        return {"ok": False, "reason": "Missing strategy_id"}

    try:
        from .strategy_registry import get_strategy
        sr_res = get_strategy(strategy_id)
        if not sr_res.get("ok"):
            return {
                "ok": False,
                "reason": f"Strategy '{strategy_id}' not found in registry",
                "strategy_id": strategy_id,
            }

        result = get_capital_allocation()
        allocs = result.get("strategy_allocations", [])
        match = next((a for a in allocs if a.get("strategy_id") == strategy_id), None)

        if not match:
            # Strategy exists in registry but has no allocation entries calculated yet — synthesize HOLD
            return {
                "ok": True,
                "strategy_id": strategy_id,
                "allocation": {
                    "strategy_id": strategy_id,
                    "current_allocation_pct": 0.0,
                    "recommended_allocation_pct": 0.0,
                    "max_allocation_pct": MAX_ALLOCATION_PCT,
                    "allocation_state": ALLOC_HOLD,
                    "sample_count": 0,
                    "win_rate_pct": 0.0,
                    "fitness_score_pct": 0.0,
                    "reasons": ["No allocation data available — strategy may not be active or has no trades"],
                },
                "portfolio_blocked": result.get("portfolio_blocked", False),
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            }

        return {
            "ok": True,
            "strategy_id": strategy_id,
            "allocation": match,
            "portfolio_blocked": result.get("portfolio_blocked", False),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[CapitalAllocator] get_capital_allocation_for_strategy error: %s", e)
        return {"ok": False, "reason": str(e), "strategy_id": strategy_id}
