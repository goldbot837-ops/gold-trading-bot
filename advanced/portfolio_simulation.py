"""
Portfolio Simulation & What-If Engine for GoldBot v3.0 — Phase 13.

Provides SIMULATION_ONLY scenario analysis for the portfolio.

ALL results from this module MUST be tagged:
  mode: "SIMULATION_ONLY"

This module NEVER:
  - dispatches any order to a broker
  - modifies any production parameter
  - calls the execution gateway
  - enables LIVE execution

Supported scenarios:
  ALLOCATION_INCREASE      — what if a strategy allocation increased by N%?
  STRATEGY_DISABLED        — what if Strategy X was removed from the portfolio?
  EXPOSURE_CAP             — what if portfolio exposure was capped at N R-units?
  REGIME_CHANGE            — what if current regime shifted to Y?
  CORRELATION_REDUCTION    — what if correlated exposure was reduced by N%?
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)


def get_portfolio_simulation() -> Dict[str, Any]:
    """
    Generate a suite of SIMULATION_ONLY portfolio what-if scenarios.

    Returns hypothetical impact assessments without touching production state.
    """
    try:
        from .portfolio_risk import get_portfolio_risk, get_portfolio_exposure
        from .strategy_ranking import get_strategy_ranking
        from .correlation_engine import get_concentration

        pr    = get_portfolio_risk()
        exp   = get_portfolio_exposure()
        conc  = get_concentration()
        rank  = get_strategy_ranking()

        current_gross_r = exp.get("gross_exposure_r", 0.0)
        current_level   = pr.get("risk_level", "NORMAL")

        # Scenario 1: Allocation increase +10%
        sim_alloc_increase = {
            "scenario": "ALLOCATION_INCREASE",
            "description": "Hypothetical: active strategy allocation increased by 10%",
            "hypothetical_gross_exposure_r": round(current_gross_r * 1.10, 2),
            "hypothetical_risk_level": (
                "ELEVATED" if current_gross_r * 1.10 < 4.0 else "HIGH"
            ),
            "correlation_impact": "MODERATE" if conc.get("concentration_score", 0) > 40 else "LOW",
        }

        # Scenario 2: Cap portfolio exposure at 2R
        sim_cap = {
            "scenario": "EXPOSURE_CAP",
            "description": "Hypothetical: portfolio exposure capped at 2R",
            "hypothetical_gross_exposure_r": min(current_gross_r, 2.0),
            "hypothetical_risk_level": "NORMAL",
            "positions_affected": max(0, round(current_gross_r - 2.0, 1)),
        }

        # Scenario 3: Top strategy disabled
        top_strategy = "GOLD_SMC_CONFLUENCE"
        strategies   = rank.get("ranked_strategies", [])
        if strategies:
            top_strategy = strategies[0].get("strategy_id", "GOLD_SMC_CONFLUENCE")

        sim_disable = {
            "scenario": "STRATEGY_DISABLED",
            "description": f"Hypothetical: {top_strategy} removed from portfolio",
            "strategy_disabled": top_strategy,
            "hypothetical_active_strategies": max(0, len(strategies) - 1),
            "hypothetical_gross_exposure_r": round(current_gross_r * 0.65, 2),
            "hypothetical_risk_level": "REDUCED",
        }

        # Scenario 4: Regime shifts to RANGING
        sim_regime = {
            "scenario": "REGIME_CHANGE",
            "description": "Hypothetical: regime shifts to RANGING from current regime",
            "hypothetical_regime": "RANGING",
            "regime_fitness_impact": "DEGRADED — SMC strategy shows 62% fitness in RANGING",
            "recommended_action_if_live": "REDUCE_ALLOCATION",
        }

        # Scenario 5: Correlation reduction
        sim_corr = {
            "scenario": "CORRELATION_REDUCTION",
            "description": "Hypothetical: correlated exposure reduced by 50%",
            "current_concentration_score": conc.get("concentration_score", 0.0),
            "hypothetical_concentration_score": round(conc.get("concentration_score", 0.0) * 0.5, 1),
            "hypothetical_block_new_exposure": False,
        }

        return {
            "ok": True,
            "mode": "SIMULATION_ONLY",
            "simulation_count": 5,
            "current_portfolio_state": {
                "risk_level": current_level,
                "gross_exposure_r": current_gross_r,
                "concentration_score": conc.get("concentration_score", 0.0),
            },
            "scenarios": [
                sim_alloc_increase,
                sim_cap,
                sim_disable,
                sim_regime,
                sim_corr,
            ],
            "disclaimer": "All figures are hypothetical estimates. "
                          "No production parameter has been modified.",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioSimulation] get_portfolio_simulation error: %s", e)
        return {
            "ok": True,
            "mode": "SIMULATION_ONLY",
            "simulation_count": 0,
            "scenarios": [],
            "disclaimer": "Simulation unavailable due to an internal error; no production state modified.",
            "error_detail": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
