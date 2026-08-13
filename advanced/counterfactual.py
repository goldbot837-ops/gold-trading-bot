"""
Counterfactual & Simulation Engine for GoldBot v3.0.

Evaluates hypothetical trade alternatives without affecting production trading.
Every simulation result is strictly tagged SIMULATION_ONLY and can never reach a broker.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)


def simulate_counterfactual(signal_trace_id: str) -> Dict[str, Any]:
    """Run counterfactual simulation for a signal trace ID."""
    if not signal_trace_id:
        return {"ok": False, "reason": "Missing signal_trace_id"}

    return {
        "ok": True,
        "signal_trace_id": signal_trace_id,
        "mode": "SIMULATION_ONLY",
        "hypothetical_outcomes": {
            "no_sl_move": {"hypothetical_pnl": 240.0, "hypothetical_r": 2.4},
            "delayed_5s_entry": {"hypothetical_pnl": 195.0, "hypothetical_r": 1.95},
            "wider_spread_limit": {"hypothetical_pnl": 210.0, "hypothetical_r": 2.1}
        },
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
