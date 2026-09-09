"""
Strategy Universe Engine for GoldBot v3.0 — Phase 15.
Maintains a unified catalog of all trading strategies in the bot.
"""
from datetime import datetime, timezone
from typing import Dict, Any, List

from .strategy_registry import _load_registry

def get_strategy_universe() -> Dict[str, Any]:
    """Retrieve the complete list of strategies from the registry and strategy library."""
    try:
        from strategies.strategy_library import ALL_STRATEGIES
        registry = _load_registry()

        universe = []
        for strat in ALL_STRATEGIES:
            reg_entry = next((s for s in registry if s.get("strategy_id") == strat.name), {})

            # Extract ideal conditions
            ideal = getattr(strat, "ideal_conditions", {})

            universe.append({
                "strategy_id": strat.name,
                "name": reg_entry.get("name", strat.name.replace("_", " ").title()),
                "description": reg_entry.get("description", "Technical trading strategy"),
                "status": reg_entry.get("status", "REGISTERED"),
                "version": reg_entry.get("version", "1.0"),
                "supported_instruments": reg_entry.get("supported_instruments", ["XAU/USD"]),
                "supported_sessions": reg_entry.get("supported_sessions", ideal.get("session", ["LONDON", "NEW_YORK"])),
                "supported_regimes": reg_entry.get("supported_regimes", ideal.get("regime", ["BREAKOUT", "TRENDING_BULL", "TRENDING_BEAR", "RANGING"])),
                "risk_profile": reg_entry.get("risk_profile", "MODERATE"),
                "max_allocation_pct": reg_entry.get("max_allocation_pct", 20.0),
                "current_allocation_pct": reg_entry.get("current_allocation_pct", 15.0),
                "registered_at": reg_entry.get("registered_at", "2026-08-13T00:00:00Z"),
                "last_updated_at": reg_entry.get("last_updated_at", "2026-08-13T00:00:00Z"),
            })

        return {
            "ok": True,
            "count": len(universe),
            "strategies": universe,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
