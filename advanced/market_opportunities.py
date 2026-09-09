"""
Best Opportunity Across Markets Engine for GoldBot v3.0 — Phase 15.
Evaluates and ranks opportunities across all supported instruments.
"""
from datetime import datetime, timezone
from typing import Dict, Any, List
from concurrent.futures import ThreadPoolExecutor

from .market import supported_instruments
from .strategy_competition import rank_strategy_candidates

def get_market_opportunities() -> Dict[str, Any]:
    """Retrieve and rank the best trading opportunity across all supported markets."""
    try:
        instruments = supported_instruments()
        opportunities = []

        def process_instrument(inst: str):
            try:
                res = rank_strategy_candidates(inst, free_data_only=True)
                if res.get("ok") and res.get("winner"):
                    winner = res["winner"]
                    return {
                        "instrument": inst,
                        "score_pct": winner["score"],
                        "direction": winner["direction"],
                        "strategy_id": winner["strategy_id"],
                        "entry_price": winner["entry_price"],
                        "stop_loss": winner["stop_loss"],
                        "target_price": winner["target_price"],
                        "setup": winner["reason"]
                    }
            except Exception:
                pass
            return None

        # Execute candidate scoring concurrently across instruments to prevent timeouts
        with ThreadPoolExecutor(max_workers=len(instruments)) as executor:
            results = list(executor.map(process_instrument, instruments))

        opportunities = [r for r in results if r is not None]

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
