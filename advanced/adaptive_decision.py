"""
Adaptive Decision Engine for GoldBot v3.0.

Synthesizes Market Regime, Strategy Fitness, Execution Fitness, and Risk Conditions
into deterministic adaptation recommendations with full rationale.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)


def get_adaptive_decision(instrument: str = "XAU/USD") -> Dict[str, Any]:
    """Generate a deterministic adaptive recommendation for the trading system."""
    try:
        from .regime import detect_market_regime
        from .strategy_fitness import evaluate_strategy_fitness
        from .execution_fitness import evaluate_execution_fitness

        regime = detect_market_regime(instrument)
        sf = evaluate_strategy_fitness()
        ef = evaluate_execution_fitness(instrument)

        if ef.get("execution_fitness") == "BLOCKED":
            recommendation = "BLOCK"
            explanation = "Blocked by execution fitness (excessive spread or latency)"
        elif regime.get("regime") == "UNCERTAIN":
            recommendation = "MONITOR"
            explanation = "Regime uncertain; maintaining observation without parameter changes"
        elif sf.get("fitness_score_pct", 75.0) > 80.0:
            recommendation = "PREFER_SETUP"
            explanation = f"High strategy fitness ({sf.get('fitness_score_pct')}%) under {regime.get('regime')} regime"
        else:
            recommendation = "NO_CHANGE"
            explanation = "Current parameter set aligned with market conditions"
    except Exception as e:
        log.warning("[AdaptiveDecision] Exception generating decision: %s", e)
        recommendation = "NO_CHANGE"
        explanation = f"Default decision fallback: {e}"

    return {
        "ok": True,
        "instrument": instrument,
        "recommendation": recommendation,
        "explanation": explanation,
        "regime": regime.get("regime", "UNCERTAIN") if 'regime' in locals() else "UNCERTAIN",
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
