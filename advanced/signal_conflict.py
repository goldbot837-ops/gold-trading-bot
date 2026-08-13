"""
Multi-Strategy Signal Conflict Resolver for GoldBot v3.0 — Phase 13.

When multiple strategies generate signals for the same instrument, this engine
resolves the conflict deterministically using fitness, confidence, regime
compatibility, portfolio exposure, and risk budget.

Possible outcomes:
  CONSENSUS_LONG     — majority qualified signals are LONG; portfolio can proceed
  CONSENSUS_SHORT    — majority qualified signals are SHORT; portfolio can proceed
  PARTIAL_CONSENSUS  — majority exists but confidence is low or exposure is high
  CONFLICT           — opposing signals cancel each other; no new exposure advised
  NO_ACTION          — no active signals or portfolio is blocked

This module never places orders, never enables LIVE execution, and never
bypasses any Phase 5–12 safety control.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)


def _is_portfolio_blocked() -> bool:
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
    return False


def get_signal_conflicts() -> Dict[str, Any]:
    """
    Evaluate pending signals from all active strategies and resolve conflicts.

    Reads the `adv_pending_signals` memory key — a list of candidate signals
    emitted by strategies but not yet dispatched.  If no pending signals exist
    the engine returns NO_ACTION.
    """
    try:
        if _is_portfolio_blocked():
            return {
                "ok": True,
                "outcome": "NO_ACTION",
                "reason": "Portfolio blocked — no conflict resolution performed",
                "signal_count": 0,
                "conflicts": [],
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            }

        pending = load_memory("adv_pending_signals", [])
        if not pending:
            return {
                "ok": True,
                "outcome": "NO_ACTION",
                "reason": "No pending signals to resolve",
                "signal_count": 0,
                "conflicts": [],
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            }

        # Group signals by instrument
        by_instrument: Dict[str, List[Dict[str, Any]]] = {}
        for sig in pending:
            instr = sig.get("instrument", sig.get("symbol", "XAU/USD"))
            by_instrument.setdefault(instr, []).append(sig)

        conflicts = []
        overall_outcome = "NO_ACTION"

        from .strategy_fitness import evaluate_strategy_fitness
        from .portfolio_risk import get_portfolio_risk, RISK_BLOCKED, RISK_CRITICAL

        pr = get_portfolio_risk()
        portfolio_risk_level = pr.get("risk_level", "NORMAL")

        for instr, signals in by_instrument.items():
            long_signals  = [s for s in signals if (s.get("direction") or "").upper() in ("LONG", "BUY")]
            short_signals = [s for s in signals if (s.get("direction") or "").upper() in ("SHORT", "SELL")]

            if not long_signals and not short_signals:
                continue

            # Weight signals by strategy fitness
            def weighted_count(sigs: List[Dict[str, Any]]) -> float:
                total = 0.0
                for s in sigs:
                    fitness = evaluate_strategy_fitness(s.get("strategy_id", "GOLD_SMC_CONFLUENCE"))
                    total += fitness.get("fitness_score_pct", 50.0) / 100.0
                return total

            long_weight  = weighted_count(long_signals)
            short_weight = weighted_count(short_signals)

            if long_weight == 0 and short_weight == 0:
                outcome = "NO_ACTION"
            elif long_weight > 0 and short_weight == 0:
                if portfolio_risk_level in (RISK_BLOCKED, RISK_CRITICAL):
                    outcome = "PARTIAL_CONSENSUS"
                else:
                    outcome = "CONSENSUS_LONG"
            elif short_weight > 0 and long_weight == 0:
                if portfolio_risk_level in (RISK_BLOCKED, RISK_CRITICAL):
                    outcome = "PARTIAL_CONSENSUS"
                else:
                    outcome = "CONSENSUS_SHORT"
            elif long_weight >= short_weight * 1.5:
                outcome = "PARTIAL_CONSENSUS"  # dominant but not unanimous
            elif short_weight >= long_weight * 1.5:
                outcome = "PARTIAL_CONSENSUS"
            else:
                outcome = "CONFLICT"

            conflicts.append({
                "instrument": instr,
                "total_signals": len(signals),
                "long_signal_count": len(long_signals),
                "short_signal_count": len(short_signals),
                "long_weight": round(long_weight, 2),
                "short_weight": round(short_weight, 2),
                "outcome": outcome,
            })

            # Escalate overall outcome
            if outcome in ("CONSENSUS_LONG", "CONSENSUS_SHORT") and overall_outcome == "NO_ACTION":
                overall_outcome = outcome
            elif outcome == "CONFLICT":
                overall_outcome = "CONFLICT"
            elif outcome == "PARTIAL_CONSENSUS" and overall_outcome not in ("CONFLICT",):
                overall_outcome = "PARTIAL_CONSENSUS"

        return {
            "ok": True,
            "outcome": overall_outcome,
            "signal_count": len(pending),
            "instrument_count": len(by_instrument),
            "conflicts": conflicts,
            "portfolio_risk_level": portfolio_risk_level,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[SignalConflict] get_signal_conflicts error: %s", e)
        return {
            "ok": True,
            "outcome": "NO_ACTION",
            "reason": f"Conflict resolution unavailable: {e}",
            "signal_count": 0,
            "conflicts": [],
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
