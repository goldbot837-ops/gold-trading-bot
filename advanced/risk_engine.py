"""
Unified Risk Engine & Position Sizing for GoldBot.

Calculates exact lot sizing based on account equity, stop-loss distance,
daily loss limits, and drawdown controls.

Hard Protection: Kelly Criterion or statistical EV sizing recommendations are
ALWAYS hard-capped by the system max risk limit (default 1.0%, max cap 2.0%).
"""

import logging
from typing import Dict, Any, Tuple

log = logging.getLogger(__name__)

# System Risk Constants
DEFAULT_RISK_PCT = 0.01      # 1.0% per trade
MAX_RISK_CAP = 0.02          # 2.0% absolute maximum risk cap
MAX_OPEN_POSITIONS = 3       # Max simultaneous active positions
MAX_DAILY_LOSS_PCT = 0.05    # 5.0% max daily drawdown limit
LOT_STEP = 0.01
MIN_LOTS = 0.01
MAX_LOTS = 5.0
GOLD_CONTRACT_SIZE = 100.0   # 1 standard lot = 100 oz of Gold


def calculate_position_size(
    account_equity: float,
    entry_price: float,
    stop_loss_price: float,
    risk_pct: float = DEFAULT_RISK_PCT,
    kelly_recommendation_pct: float = None
) -> Dict[str, Any]:
    """Calculate position lot size with hard risk cap enforcement."""
    if account_equity <= 0 or entry_price <= 0 or stop_loss_price <= 0:
        return {
            "ok": False,
            "lots": 0.0,
            "reason": "Invalid input parameters (equity, entry, or SL <= 0)",
            "risk_amount": 0.0,
            "applied_risk_pct": 0.0
        }

    # 1. SL Distance & Risk Per Unit
    sl_distance = abs(entry_price - stop_loss_price)
    if sl_distance < 0.10:  # Noise stop guard (< $0.10 in Gold)
        return {
            "ok": False,
            "lots": 0.0,
            "reason": f"SL distance too tight (${sl_distance:.2f} < $0.10 noise floor)",
            "risk_amount": 0.0,
            "applied_risk_pct": 0.0
        }

    # 2. Hard Risk Cap Enforcement
    effective_risk_pct = min(risk_pct, MAX_RISK_CAP)
    if kelly_recommendation_pct is not None:
        # Kelly is advisory ONLY — capped strictly by MAX_RISK_CAP
        effective_risk_pct = min(kelly_recommendation_pct, MAX_RISK_CAP, effective_risk_pct)

    target_risk_amount = account_equity * effective_risk_pct

    # 3. Lot Calculation (Gold: 1 Lot = 100 oz -> $1.00 move per oz = $100 per lot)
    raw_lots = target_risk_amount / (sl_distance * GOLD_CONTRACT_SIZE)
    rounded_lots = round(raw_lots / LOT_STEP) * LOT_STEP
    final_lots = max(MIN_LOTS, min(MAX_LOTS, round(rounded_lots, 2)))

    actual_risk_amount = final_lots * sl_distance * GOLD_CONTRACT_SIZE
    actual_risk_pct = round((actual_risk_amount / account_equity) * 100.0, 2)

    return {
        "ok": True,
        "lots": final_lots,
        "sl_distance": round(sl_distance, 2),
        "target_risk_amount": round(target_risk_amount, 2),
        "actual_risk_amount": round(actual_risk_amount, 2),
        "applied_risk_pct": effective_risk_pct * 100.0,
        "actual_risk_pct": actual_risk_pct,
        "kelly_applied": kelly_recommendation_pct is not None,
        "reason": f"Risked {actual_risk_pct}% (${actual_risk_amount:.2f}) on {final_lots} lots with ${sl_distance:.2f} SL distance"
    }


def validate_risk_limits(
    account_equity: float,
    current_daily_loss: float = 0.0,
    open_position_count: int = 0,
    kill_switch_active: bool = False
) -> Tuple[bool, str]:
    """Validate global system risk limits before trade execution."""
    if kill_switch_active:
        return False, "Kill-switch is active"

    if open_position_count >= MAX_OPEN_POSITIONS:
        return False, f"Maximum open position limit reached ({open_position_count}/{MAX_OPEN_POSITIONS})"

    daily_loss_pct = current_daily_loss / account_equity if account_equity > 0 else 0.0
    if daily_loss_pct >= MAX_DAILY_LOSS_PCT:
        return False, f"Daily drawdown limit reached ({daily_loss_pct*100:.1f}% >= {MAX_DAILY_LOSS_PCT*100:.1f}%)"

    return True, "Risk limits clear"
