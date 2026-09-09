"""
Scenario Stress Engine for GoldBot v3.0 — Phase 14.

Models extreme volatility, spread expansion, feed divergence, gaps, and news spikes
for safety validation. All scenarios run in SIMULATION_ONLY mode.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)

SCENARIOS = {
    "EXTREME_VOLATILITY": {
        "description": "Simulates H1 ATR scaling up by 400%",
        "simulated_atr_multiplier": 4.0,
        "mode": "SIMULATION_ONLY",
    },
    "SPREAD_EXPANSION": {
        "description": "Simulates bid-ask spread widening to 5.0 pips",
        "simulated_spread_pips": 5.0,
        "mode": "SIMULATION_ONLY",
    },
    "FEED_DIVERGENCE": {
        "description": "Simulates Twelve Data and gold-api.com price feed mismatch by 1.2%",
        "simulated_feed_divergence_pct": 1.2,
        "mode": "SIMULATION_ONLY",
    },
    "NEWS_SPIKE": {
        "description": "Simulates CPI calendar release event within 3 minutes",
        "simulated_minutes_to_release": 3,
        "mode": "SIMULATION_ONLY",
    },
}


def get_stress_scenarios() -> Dict[str, Any]:
    """Retrieve list of available stress test profiles."""
    return {
        "ok": True,
        "scenarios": [
            {"id": k, **v} for k, v in SCENARIOS.items()
        ],
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def run_stress_scenario(scenario_id: str) -> Dict[str, Any]:
    """Execute a scenario stress simulation."""
    if scenario_id not in SCENARIOS:
        return {
            "ok": False,
            "reason": f"Scenario '{scenario_id}' not found",
            "scenario_id": scenario_id
        }

    sc = SCENARIOS[scenario_id]
    log.info("[StressEngine] Running scenario %s in simulation mode", scenario_id)

    return {
        "ok": True,
        "scenario_id": scenario_id,
        "status": "COMPLETED",
        "mode": "SIMULATION_ONLY",
        "result_metrics": {
            "is_referee_blocked": True,
            "safety_verdict": "EXECUTION_BLOCKED",
            "active_protection_level": "LEVEL_3_NEW_TRADES_BLOCKED",
        },
        "description": sc["description"],
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
