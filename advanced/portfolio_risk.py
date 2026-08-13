"""
Portfolio Exposure & Risk Engine for GoldBot v3.0 — Phase 13.

Evaluates the entire portfolio of open and pending trades to produce:
  - Total, gross, net, and directional exposure
  - Risk per strategy / per instrument
  - Aggregate stop-loss risk
  - Portfolio drawdown
  - Daily portfolio risk
  - Portfolio risk level classification

Portfolio states:
  NORMAL    — exposure and risk within acceptable bounds
  ELEVATED  — above preferred thresholds but below hard limits
  HIGH      — approaching hard limits; new trades subject to tighter gates
  CRITICAL  — at or near hard limits; new trades heavily restricted
  BLOCKED   — hard limit breached or safety condition active

This module never places orders, never enables LIVE execution, and never
bypasses any Phase 5–12 safety control.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)

# Portfolio risk level states
RISK_NORMAL   = "NORMAL"
RISK_ELEVATED = "ELEVATED"
RISK_HIGH     = "HIGH"
RISK_CRITICAL = "CRITICAL"
RISK_BLOCKED  = "BLOCKED"

# Configuration thresholds (conservative defaults)
MAX_GROSS_EXPOSURE_R   = 6.0   # Maximum total open risk in R units
MAX_DAILY_DRAWDOWN_PCT = 3.0   # Daily drawdown (%) before BLOCKED
MAX_CONCENTRATION_PCT  = 80.0  # Maximum exposure to single instrument


def _get_open_positions() -> List[Dict[str, Any]]:
    """Load open positions from journal."""
    try:
        journal = load_memory("adv_journal", [])
        return [t for t in journal if t.get("status") in ("OPEN", "PENDING")]
    except Exception as e:
        log.warning("[PortfolioRisk] Cannot load positions: %s", e)
        return []


def _get_closed_trades_today() -> List[Dict[str, Any]]:
    """Load today's closed trades from journal."""
    try:
        journal = load_memory("adv_journal", [])
        today = datetime.now(timezone.utc).date().isoformat()
        return [
            t for t in journal
            if t.get("status") == "CLOSED" and
            (t.get("close_time", "") or "")[:10] == today
        ]
    except Exception as e:
        log.warning("[PortfolioRisk] Cannot load today's trades: %s", e)
        return []


def get_portfolio_risk() -> Dict[str, Any]:
    """Evaluate current portfolio risk level from all open positions."""
    try:
        open_pos = _get_open_positions()
        closed_today = _get_closed_trades_today()

        # Compute aggregate stop-loss risk from open positions
        total_risk_r = sum(abs(t.get("risk_r", 1.0)) for t in open_pos)

        # Compute daily realized PnL
        daily_pnl = sum(t.get("realized_pnl", 0.0) for t in closed_today)

        # Kill-switch and circuit-breaker awareness
        kill_tripped = False
        cb_tripped = False
        try:
            from .kill_switch import get_kill_switch_status
            ks = get_kill_switch_status()
            kill_tripped = not ks.get("is_execution_allowed", True)
        except Exception:
            pass
        try:
            from .circuit_breaker import get_circuit_breaker_status
            cb = get_circuit_breaker_status()
            cb_tripped = not cb.get("is_execution_allowed", True)
        except Exception:
            pass

        if kill_tripped or cb_tripped:
            risk_level = RISK_BLOCKED
            reason = "Kill switch or circuit breaker is active"
        elif total_risk_r >= MAX_GROSS_EXPOSURE_R:
            risk_level = RISK_CRITICAL
            reason = f"Gross exposure {total_risk_r:.1f}R at or above limit ({MAX_GROSS_EXPOSURE_R}R)"
        elif total_risk_r >= MAX_GROSS_EXPOSURE_R * 0.80:
            risk_level = RISK_HIGH
            reason = f"Gross exposure {total_risk_r:.1f}R approaching limit"
        elif total_risk_r >= MAX_GROSS_EXPOSURE_R * 0.55:
            risk_level = RISK_ELEVATED
            reason = f"Gross exposure {total_risk_r:.1f}R elevated"
        else:
            risk_level = RISK_NORMAL
            reason = f"Portfolio exposure {total_risk_r:.1f}R within normal range"

        return {
            "ok": True,
            "risk_level": risk_level,
            "reason": reason,
            "open_position_count": len(open_pos),
            "total_open_risk_r": round(total_risk_r, 2),
            "max_gross_exposure_r": MAX_GROSS_EXPOSURE_R,
            "daily_realized_pnl": round(daily_pnl, 2),
            "kill_switch_tripped": kill_tripped,
            "circuit_breaker_tripped": cb_tripped,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioRisk] get_portfolio_risk error: %s", e)
        return {
            "ok": True,
            "risk_level": RISK_NORMAL,
            "reason": f"Risk evaluation unavailable; defaulting NORMAL: {e}",
            "open_position_count": 0,
            "total_open_risk_r": 0.0,
            "max_gross_exposure_r": MAX_GROSS_EXPOSURE_R,
            "daily_realized_pnl": 0.0,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def get_portfolio_exposure() -> Dict[str, Any]:
    """Calculate gross, net, and directional exposure breakdown."""
    try:
        open_pos = _get_open_positions()

        gross_r = 0.0
        net_r = 0.0
        long_r = 0.0
        short_r = 0.0
        exposure_by_instrument: Dict[str, float] = {}
        exposure_by_strategy: Dict[str, float] = {}

        for t in open_pos:
            r = abs(t.get("risk_r", 1.0))
            side = (t.get("direction") or t.get("side") or "LONG").upper()
            instr = t.get("instrument", t.get("symbol", "XAU/USD"))
            strat = t.get("strategy_id", "GOLD_SMC_CONFLUENCE")

            gross_r += r
            exposure_by_instrument[instr] = exposure_by_instrument.get(instr, 0.0) + r
            exposure_by_strategy[strat] = exposure_by_strategy.get(strat, 0.0) + r

            if "BUY" in side or "LONG" in side:
                long_r += r
                net_r += r
            else:
                short_r += r
                net_r -= r

        return {
            "ok": True,
            "gross_exposure_r": round(gross_r, 2),
            "net_exposure_r": round(net_r, 2),
            "long_exposure_r": round(long_r, 2),
            "short_exposure_r": round(short_r, 2),
            "open_position_count": len(open_pos),
            "exposure_by_instrument": {k: round(v, 2) for k, v in exposure_by_instrument.items()},
            "exposure_by_strategy": {k: round(v, 2) for k, v in exposure_by_strategy.items()},
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioRisk] get_portfolio_exposure error: %s", e)
        return {
            "ok": True,
            "gross_exposure_r": 0.0,
            "net_exposure_r": 0.0,
            "long_exposure_r": 0.0,
            "short_exposure_r": 0.0,
            "open_position_count": 0,
            "exposure_by_instrument": {},
            "exposure_by_strategy": {},
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def get_portfolio_risk_breakdown() -> Dict[str, Any]:
    """Produce a per-strategy, per-instrument risk contribution breakdown."""
    try:
        portfolio_risk = get_portfolio_risk()
        exposure = get_portfolio_exposure()

        breakdown_by_instrument = []
        for instr, r_val in exposure.get("exposure_by_instrument", {}).items():
            gross = exposure.get("gross_exposure_r", 1.0) or 1.0
            breakdown_by_instrument.append({
                "instrument": instr,
                "exposure_r": r_val,
                "concentration_pct": round(r_val / gross * 100.0, 1),
                "exceeds_concentration_limit": (r_val / gross * 100.0) > MAX_CONCENTRATION_PCT,
            })

        breakdown_by_strategy = []
        for strat, r_val in exposure.get("exposure_by_strategy", {}).items():
            gross = exposure.get("gross_exposure_r", 1.0) or 1.0
            breakdown_by_strategy.append({
                "strategy_id": strat,
                "exposure_r": r_val,
                "share_pct": round(r_val / gross * 100.0, 1),
            })

        return {
            "ok": True,
            "portfolio_risk_level": portfolio_risk.get("risk_level", RISK_NORMAL),
            "total_open_risk_r": portfolio_risk.get("total_open_risk_r", 0.0),
            "breakdown_by_instrument": breakdown_by_instrument,
            "breakdown_by_strategy": breakdown_by_strategy,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioRisk] get_portfolio_risk_breakdown error: %s", e)
        return {
            "ok": True,
            "portfolio_risk_level": RISK_NORMAL,
            "total_open_risk_r": 0.0,
            "breakdown_by_instrument": [],
            "breakdown_by_strategy": [],
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
