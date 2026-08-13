"""
Strategy Registry & Orchestration Engine for GoldBot v3.0 — Phase 13.

Canonical registry for every trading strategy with lifecycle management.
Each registered strategy carries its own identity, risk profile, supported
instruments/regimes, allocation limits, and current execution state.

Strategy lifecycle states:
  REGISTERED  — defined but not yet active
  ACTIVE      — currently running in production
  SHADOW      — running in shadow/observation mode only
  PAUSED      — temporarily paused by operator
  SUSPENDED   — suspended due to poor health or governance decision
  RETIRED     — permanently decommissioned

This module never places orders, never enables LIVE execution, and never
bypasses any existing Phase 5–12 safety mechanism.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Strategy lifecycle states
# ---------------------------------------------------------------------------
STATE_REGISTERED = "REGISTERED"
STATE_ACTIVE     = "ACTIVE"
STATE_SHADOW     = "SHADOW"
STATE_PAUSED     = "PAUSED"
STATE_SUSPENDED  = "SUSPENDED"
STATE_RETIRED    = "RETIRED"

VALID_STATES = {STATE_REGISTERED, STATE_ACTIVE, STATE_SHADOW,
                STATE_PAUSED, STATE_SUSPENDED, STATE_RETIRED}

# Transitions that are legally permitted
LEGAL_TRANSITIONS: Dict[str, set] = {
    STATE_REGISTERED: {STATE_ACTIVE, STATE_SHADOW, STATE_RETIRED},
    STATE_ACTIVE:     {STATE_SHADOW, STATE_PAUSED, STATE_SUSPENDED, STATE_RETIRED},
    STATE_SHADOW:     {STATE_ACTIVE, STATE_PAUSED, STATE_SUSPENDED, STATE_RETIRED},
    STATE_PAUSED:     {STATE_ACTIVE, STATE_SHADOW, STATE_SUSPENDED, STATE_RETIRED},
    STATE_SUSPENDED:  {STATE_PAUSED, STATE_RETIRED},
    STATE_RETIRED:    set(),  # terminal state
}

# ---------------------------------------------------------------------------
# Default seeded registry — represents the single canonical GoldBot strategy
# ---------------------------------------------------------------------------
_DEFAULT_REGISTRY: List[Dict[str, Any]] = [
    {
        "strategy_id": "GOLD_SMC_CONFLUENCE",
        "version": "3.0",
        "name": "Gold SMC Confluence Strategy",
        "description": "ICT / SMC multi-confluence trade engine for XAU/USD",
        "status": STATE_ACTIVE,
        "supported_instruments": ["XAU/USD"],
        "supported_sessions": ["LONDON", "NEW_YORK", "OVERLAP", "ASIAN"],
        "supported_regimes": ["TRENDING_BULL", "TRENDING_BEAR", "BREAKOUT", "RANGING"],
        "risk_profile": "MODERATE",
        "max_allocation_pct": 35.0,
        "current_allocation_pct": 35.0,
        "registered_at": "2026-08-13T00:00:00Z",
        "last_updated_at": "2026-08-13T00:00:00Z",
    },
    {
        "strategy_id": "GOLD_BOLLINGER_SQUEEZE",
        "version": "1.0",
        "name": "Bollinger Band Squeeze Breakout Strategy",
        "description": "Volatility compression breakout trade engine",
        "status": STATE_ACTIVE,
        "supported_instruments": ["XAU/USD"],
        "supported_sessions": ["LONDON", "NEW_YORK"],
        "supported_regimes": ["BREAKOUT", "TRENDING_BULL", "TRENDING_BEAR"],
        "risk_profile": "AGGRESSIVE",
        "max_allocation_pct": 20.0,
        "current_allocation_pct": 15.0,
        "registered_at": "2026-08-13T00:00:00Z",
        "last_updated_at": "2026-08-13T00:00:00Z",
    },
    {
        "strategy_id": "GOLD_ATR_BREAKOUT",
        "version": "1.0",
        "name": "ATR Channel Breakout Strategy",
        "description": "Average True Range channel breakout trend follower",
        "status": STATE_ACTIVE,
        "supported_instruments": ["XAU/USD"],
        "supported_sessions": ["LONDON", "NEW_YORK"],
        "supported_regimes": ["BREAKOUT", "TRENDING_BULL", "TRENDING_BEAR"],
        "risk_profile": "MODERATE",
        "max_allocation_pct": 20.0,
        "current_allocation_pct": 15.0,
        "registered_at": "2026-08-13T00:00:00Z",
        "last_updated_at": "2026-08-13T00:00:00Z",
    },
    {
        "strategy_id": "GOLD_MACD_DIVERGENCE",
        "version": "1.0",
        "name": "MACD Divergence Reversal Strategy",
        "description": "MACD momentum divergence reversal engine",
        "status": STATE_ACTIVE,
        "supported_instruments": ["XAU/USD"],
        "supported_sessions": ["LONDON", "NEW_YORK", "ASIAN"],
        "supported_regimes": ["RANGING", "UNCERTAIN"],
        "risk_profile": "MODERATE",
        "max_allocation_pct": 20.0,
        "current_allocation_pct": 15.0,
        "registered_at": "2026-08-13T00:00:00Z",
        "last_updated_at": "2026-08-13T00:00:00Z",
    },
    {
        "strategy_id": "GOLD_STOCHASTIC_REVERSION",
        "version": "1.0",
        "name": "Stochastic Mean-Reversion Strategy",
        "description": "Stochastic oscillator horizontal S&R range fader",
        "status": STATE_ACTIVE,
        "supported_instruments": ["XAU/USD"],
        "supported_sessions": ["LONDON", "NEW_YORK", "ASIAN"],
        "supported_regimes": ["RANGING"],
        "risk_profile": "CONSERVATIVE",
        "max_allocation_pct": 20.0,
        "current_allocation_pct": 15.0,
        "registered_at": "2026-08-13T00:00:00Z",
        "last_updated_at": "2026-08-13T00:00:00Z",
    }
]

# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------

def _load_registry() -> List[Dict[str, Any]]:
    """Load strategy registry from persistence; seed defaults if empty."""
    reg = load_memory("adv_strategy_registry", default=None)
    if not reg:
        reg = _DEFAULT_REGISTRY[:]
        save_memory("adv_strategy_registry", reg)
    else:
        # Auto-append missing default strategies to the persistent memory
        existing_ids = {s.get("strategy_id") for s in reg if s}
        updated = False
        for d in _DEFAULT_REGISTRY:
            if d.get("strategy_id") not in existing_ids:
                reg.append(d)
                updated = True
        if updated:
            save_memory("adv_strategy_registry", reg)
    return reg


def _save_registry(registry: List[Dict[str, Any]]) -> None:
    save_memory("adv_strategy_registry", registry)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_all_strategies() -> Dict[str, Any]:
    """Retrieve all registered strategies."""
    try:
        registry = _load_registry()
    except Exception as e:
        log.warning("[StrategyRegistry] get_all_strategies error: %s", e)
        registry = []

    return {
        "ok": True,
        "count": len(registry),
        "strategies": registry,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }


def get_strategy(strategy_id: str) -> Dict[str, Any]:
    """Retrieve a single strategy by ID."""
    if not strategy_id:
        return {"ok": False, "reason": "Missing strategy_id"}

    try:
        registry = _load_registry()
        match = next((s for s in registry if s.get("strategy_id") == strategy_id), None)
        if not match:
            return {
                "ok": False,
                "reason": f"Strategy '{strategy_id}' not found in registry",
                "strategy_id": strategy_id,
            }
        return {"ok": True, "strategy": match, "timestamp_utc": datetime.now(timezone.utc).isoformat()}
    except Exception as e:
        log.warning("[StrategyRegistry] get_strategy error: %s", e)
        return {"ok": False, "reason": str(e), "strategy_id": strategy_id}


def get_strategy_orchestration() -> Dict[str, Any]:
    """Aggregate orchestration view across all active and shadow strategies."""
    try:
        from .strategy_fitness import evaluate_strategy_fitness
        from .execution_conditions import get_execution_conditions
        from .regime import detect_market_regime

        registry = _load_registry()
        active = [s for s in registry if s.get("status") in (STATE_ACTIVE, STATE_SHADOW)]

        regime = detect_market_regime("XAU/USD")
        exec_cond = get_execution_conditions("XAU/USD")

        orchestration = []
        for s in active:
            fitness = evaluate_strategy_fitness(s["strategy_id"])
            orchestration.append({
                "strategy_id": s["strategy_id"],
                "status": s["status"],
                "regime_compatible": regime.get("regime") in s.get("supported_regimes", []),
                "fitness_score_pct": fitness.get("fitness_score_pct", 0.0),
                "win_rate_pct": fitness.get("win_rate_pct", 0.0),
                "current_allocation_pct": s.get("current_allocation_pct", 0.0),
                "execution_condition": exec_cond.get("condition", "NORMAL"),
            })

        return {
            "ok": True,
            "active_strategy_count": len(active),
            "current_regime": regime.get("regime", "UNCERTAIN"),
            "orchestration": orchestration,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[StrategyRegistry] orchestration error: %s", e)
        return {
            "ok": True,
            "active_strategy_count": 0,
            "current_regime": "UNCERTAIN",
            "orchestration": [],
            "error_detail": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def update_strategy_status(strategy_id: str, new_status: str, actor: str = "SYSTEM") -> Dict[str, Any]:
    """Transition a strategy to a new lifecycle state with legal-transition enforcement."""
    if new_status not in VALID_STATES:
        return {"ok": False, "reason": f"Invalid status: {new_status}"}

    try:
        registry = _load_registry()
        match = next((s for s in registry if s.get("strategy_id") == strategy_id), None)
        if not match:
            return {"ok": False, "reason": f"Strategy '{strategy_id}' not found"}

        current = match.get("status", STATE_REGISTERED)
        if new_status not in LEGAL_TRANSITIONS.get(current, set()):
            return {
                "ok": False,
                "reason": f"Illegal transition from {current} to {new_status}",
                "strategy_id": strategy_id,
                "current_status": current,
                "requested_status": new_status,
            }

        match["status"] = new_status
        match["last_updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_registry(registry)

        try:
            from .event_bus import emit_operational_event
            emit_operational_event(
                "STRATEGY_STATUS_CHANGED",
                severity="INFO",
                component="strategy_registry",
                payload={"strategy_id": strategy_id, "from": current, "to": new_status, "actor": actor},
            )
        except Exception:
            pass

        log.info("[StrategyRegistry] %s transitioned %s -> %s by %s", strategy_id, current, new_status, actor)
        return {
            "ok": True,
            "strategy_id": strategy_id,
            "previous_status": current,
            "new_status": new_status,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[StrategyRegistry] update_strategy_status error: %s", e)
        return {"ok": False, "reason": str(e)}
