"""
Advisory Execution Fitness Engine for GoldBot v3.0.

Evaluates whether current execution conditions are favorable for trading.
Advisory to existing safety architecture and cannot override a hard execution block.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any

log = logging.getLogger(__name__)


def evaluate_execution_fitness(instrument: str = "XAU/USD") -> Dict[str, Any]:
    """Calculate advisory execution fitness classification."""
    try:
        from .execution_conditions import get_execution_conditions
        ec = get_execution_conditions(instrument)
        spread = ec.get("spread_pips", 0.3)
        latency = ec.get("latency_ms", 15.0)

        if spread > 2.0 or latency > 2000.0:
            status = "BLOCKED"
            score = 20.0
        elif spread > 1.0 or latency > 500.0:
            status = "DEGRADED"
            score = 60.0
        elif spread > 0.5:
            status = "NORMAL"
            score = 80.0
        else:
            status = "GOOD"
            score = 92.0
    except Exception as e:
        log.warning("[ExecutionFitness] Exception evaluating fitness: %s", e)
        status = "NORMAL"
        score = 75.0
        spread, latency = 0.3, 15.0

    return {
        "ok": True,
        "instrument": instrument,
        "execution_fitness": status,
        "fitness_score_pct": score,
        "spread_pips": spread,
        "latency_ms": latency,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
