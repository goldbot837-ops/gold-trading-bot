"""
Best Opportunity Across Markets Engine for GoldBot v3.0 — Phase 15.
Evaluates and ranks opportunities across all supported instruments.
"""
from datetime import datetime, timezone
from typing import Dict, Any, List

from .market import supported_instruments
from .strategy_competition import rank_strategy_candidates

def get_market_opportunities() -> Dict[str, Any]:
    """Retrieve and rank the best trading opportunity across all supported markets."""
    try:
        instruments = supported_instruments()
        opportunities = []

        for inst in instruments:
            # We rank strategy candidates for each instrument
            res = rank_strategy_candidates(inst)
            if res.get("ok") and res.get("winner"):
                winner = res["winner"]
                opportunities.append({
                    "instrument": inst,
                    "score_pct": winner["score"],
                    "direction": winner["direction"],
                    "strategy_id": winner["strategy_id"],
                    "entry_price": winner["entry_price"],
                    "stop_loss": winner["stop_loss"],
                    "target_price": winner["target_price"],
                    "setup": winner["reason"]
                })

        # Sort opportunities by score_pct descending
        opportunities.sort(key=lambda x: x["score_pct"], reverse=True)

        # Determine overall best opportunity
        best = opportunities[0] if opportunities else None

        return {
            "ok": True,
            "best_opportunity": best,
            "opportunities": opportunities,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "opportunities": [],
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
