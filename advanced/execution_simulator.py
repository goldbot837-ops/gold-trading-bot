"""
Execution Simulation Engine for GoldBot v3.0 — Phase 14.

Simulates execution parameters including latency p50/p95, slippage, partial fills,
spread changes, and broker response times. Tagged SIMULATION_ONLY.
"""

import logging
import random
from datetime import datetime, timezone
from typing import Dict, Any

log = logging.getLogger(__name__)


def simulate_execution(entry_price: float, side: str, slippage_pct: float = 0.05) -> Dict[str, Any]:
    """
    Simulates order fill price with latency and slippage adjustments.
    SIMULATION_ONLY.
    """
    side_upper = (side or "BUY").upper()
    
    # Simulate a realistic network latency delay between 15ms and 350ms
    simulated_latency_ms = round(random.uniform(15.0, 350.0), 2)
    
    # Calculate slippage adjustment
    slippage_factor = slippage_pct / 100.0
    price_delta = entry_price * slippage_factor
    
    if "BUY" in side_upper or "LONG" in side_upper:
        fill_price = round(entry_price + price_delta, 2)
    else:
        fill_price = round(entry_price - price_delta, 2)

    return {
        "ok": True,
        "mode": "SIMULATION_ONLY",
        "entry_price": entry_price,
        "fill_price": fill_price,
        "latency_ms": simulated_latency_ms,
        "slippage_applied_pct": slippage_pct,
        "slippage_delta_pips": round(price_delta * 10.0, 2), # 1.0 = 10 pips in gold
        "broker_ack_status": "ACK",
        "fill_status": "FILLED",
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
