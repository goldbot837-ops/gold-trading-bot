"""
Portfolio Drawdown & Capital Preservation Engine for GoldBot v3.0 — Phase 13.

Implements multi-level capital preservation protection.  Levels are progressive
and each level tightens trading constraints further.

Protection levels:
  LEVEL_0_NORMAL              — within acceptable drawdown; all strategies eligible
  LEVEL_1_CAUTION             — mild drawdown; reduce position sizes by 25%
  LEVEL_2_REDUCED_RISK        — moderate drawdown; reduce sizes by 50%
  LEVEL_3_NEW_TRADES_BLOCKED  — severe drawdown; existing positions managed only
  LEVEL_4_PORTFOLIO_HALT      — critical drawdown; entire portfolio halted

Triggers for escalation:
  - Daily drawdown exceeds thresholds
  - Rolling (5-day) drawdown exceeds thresholds
  - Consecutive loss count
  - Execution degradation (indirect via portfolio risk)
  - Abnormal correlation

Recovery rules:
  - Only operators may manually reset LEVEL_3 or LEVEL_4
  - Automatic recovery to LEVEL_0 is only permitted from LEVEL_1 or LEVEL_2
    after drawdown normalises below the caution threshold
  - Automatic rollback NEVER enables LIVE execution
  - Existing Phase 5–12 kill switches are NOT removed by this module

This module never places orders and never bypasses existing safety mechanisms.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any

from database import load_memory, save_memory

log = logging.getLogger(__name__)

# Protection level constants
LEVEL_0_NORMAL = "LEVEL_0_NORMAL"
LEVEL_1_CAUTION = "LEVEL_1_CAUTION"
LEVEL_2_REDUCED = "LEVEL_2_REDUCED_RISK"
LEVEL_3_BLOCK   = "LEVEL_3_NEW_TRADES_BLOCKED"
LEVEL_4_HALT    = "LEVEL_4_PORTFOLIO_HALT"

# Drawdown thresholds (daily %)
THRESHOLD_CAUTION  = 1.0   # LEVEL_1
THRESHOLD_REDUCED  = 2.0   # LEVEL_2
THRESHOLD_BLOCK    = 3.0   # LEVEL_3
THRESHOLD_HALT     = 5.0   # LEVEL_4

# Consecutive loss triggers
CONSEC_LOSS_CAUTION = 3
CONSEC_LOSS_BLOCK   = 5
CONSEC_LOSS_HALT    = 7

_MEM_KEY = "adv_portfolio_protection"


def _load_protection_state() -> Dict[str, Any]:
    return load_memory(_MEM_KEY, {
        "protection_level": LEVEL_0_NORMAL,
        "reason": "Normal portfolio operation",
        "daily_drawdown_pct": 0.0,
        "consecutive_losses": 0,
        "manually_set": False,
        "last_updated_utc": datetime.now(timezone.utc).isoformat(),
    })


def _save_protection_state(state: Dict[str, Any]) -> None:
    save_memory(_MEM_KEY, state)


def _compute_daily_drawdown() -> float:
    """Compute today's realized PnL as a % of the active cycle baseline equity."""
    try:
        journal = load_memory("adv_journal", [])
        today = datetime.now(timezone.utc).date().isoformat()
        today_closed = [
            t for t in journal
            if t.get("status") == "CLOSED"
            and (t.get("close_time") or "")[:10] == today
        ]
        total_pnl = sum(t.get("realized_pnl", 0.0) for t in today_closed)
        try:
            from engine.portfolio_state import get_active_cycle
            baseline = float(get_active_cycle().get("day_start_equity", 5000.0))
        except Exception:
            baseline = 5000.0
        return round(-total_pnl / max(100.0, baseline) * 100.0, 3)
    except Exception:
        return 0.0


def _compute_consecutive_losses() -> int:
    """Count consecutive losses at the tail of the journal."""
    try:
        journal = load_memory("adv_journal", [])
        closed = [t for t in journal if t.get("status") == "CLOSED"]
        count = 0
        for t in reversed(closed):
            if t.get("realized_pnl", 0.0) <= 0.0:
                count += 1
            else:
                break
        return count
    except Exception:
        return 0


def get_portfolio_protection() -> Dict[str, Any]:
    """Evaluate and update current portfolio protection level."""
    try:
        state = _load_protection_state()

        # If manually set at LEVEL_3 or LEVEL_4, do not auto-override
        if state.get("manually_set") and state.get("protection_level") in (LEVEL_3_BLOCK, LEVEL_4_HALT):
            state["evaluation_note"] = "Manually locked — requires operator reset"
            return {"ok": True, **state, "timestamp_utc": datetime.now(timezone.utc).isoformat()}

        daily_dd = _compute_daily_drawdown()
        consec   = _compute_consecutive_losses()

        previous = state.get("protection_level", LEVEL_0_NORMAL)

        if daily_dd >= THRESHOLD_HALT or consec >= CONSEC_LOSS_HALT:
            level  = LEVEL_4_HALT
            reason = f"Portfolio HALT — DD {daily_dd:.2f}% / {consec} consecutive losses"
        elif daily_dd >= THRESHOLD_BLOCK or consec >= CONSEC_LOSS_BLOCK:
            level  = LEVEL_3_BLOCK
            reason = f"New trades BLOCKED — DD {daily_dd:.2f}% / {consec} consecutive losses"
        elif daily_dd >= THRESHOLD_REDUCED or consec >= CONSEC_LOSS_CAUTION:
            level  = LEVEL_2_REDUCED
            reason = f"Reduced risk mode — DD {daily_dd:.2f}% / {consec} consecutive losses"
        elif daily_dd >= THRESHOLD_CAUTION:
            level  = LEVEL_1_CAUTION
            reason = f"Caution — daily DD {daily_dd:.2f}%"
        else:
            level  = LEVEL_0_NORMAL
            reason = "Portfolio within acceptable risk parameters"

        # Only escalate automatically; do not silently de-escalate below LEVEL_1
        # (de-escalation of LEVEL_1 is automatic; LEVEL_2+ requires operator review)
        level_rank = {LEVEL_0_NORMAL: 0, LEVEL_1_CAUTION: 1, LEVEL_2_REDUCED: 2,
                      LEVEL_3_BLOCK: 3, LEVEL_4_HALT: 4}
        if level_rank.get(level, 0) < level_rank.get(previous, 0) and previous != LEVEL_1_CAUTION:
            level  = previous
            reason = f"Maintaining {previous} — operator review required to de-escalate"

        state.update({
            "protection_level": level,
            "reason": reason,
            "daily_drawdown_pct": daily_dd,
            "consecutive_losses": consec,
            "manually_set": False,
            "last_updated_utc": datetime.now(timezone.utc).isoformat(),
        })
        _save_protection_state(state)

        return {"ok": True, **state, "timestamp_utc": datetime.now(timezone.utc).isoformat()}
    except Exception as e:
        log.warning("[PortfolioProtection] get_portfolio_protection error: %s", e)
        return {
            "ok": True,
            "protection_level": LEVEL_0_NORMAL,
            "reason": f"Protection evaluation unavailable: {e}",
            "daily_drawdown_pct": 0.0,
            "consecutive_losses": 0,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def reset_portfolio_protection(actor: str = "OPERATOR") -> Dict[str, Any]:
    """
    Operator-initiated reset of the portfolio protection level to LEVEL_0.

    This NEVER removes existing kill switches.
    This NEVER enables LIVE execution.
    """
    try:
        state = {
            "protection_level": LEVEL_0_NORMAL,
            "reason": f"Manually reset to LEVEL_0 by {actor}",
            "daily_drawdown_pct": 0.0,
            "consecutive_losses": 0,
            "manually_set": False,
            "last_updated_utc": datetime.now(timezone.utc).isoformat(),
        }
        _save_protection_state(state)

        try:
            from .event_bus import emit_operational_event
            emit_operational_event(
                "PORTFOLIO_PROTECTION_RESET",
                severity="WARNING",
                component="portfolio_protection",
                reason=f"Protection level manually reset by {actor}",
            )
        except Exception:
            pass

        log.warning("[PortfolioProtection] RESET to LEVEL_0 by %s", actor)
        return {
            "ok": True,
            "protection_level": LEVEL_0_NORMAL,
            "actor": actor,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioProtection] reset error: %s", e)
        return {"ok": False, "reason": str(e)}
