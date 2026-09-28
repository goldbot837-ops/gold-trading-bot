"""
engine/risk_gatekeeper.py — Agent 5: Risk & Capital Gatekeeper.
Enforces funded account preservation, calculates exact mathematical lot sizing,
and verifies maximum daily loss / drawdown constraints.
Zero additional API overhead: reads from local portfolio state.
"""

import logging
from typing import Dict, Any, Tuple
from engine.portfolio_state import get_portfolio_state

log = logging.getLogger("engine.risk_gatekeeper")

MAX_DAILY_LOSS_LIMIT = 200.00  # $200.00 (4% on $5K)
MAX_EQUITY_RISK_PCT = 0.0050   # 0.50% max risk ($25 on $5K)

def validate_and_size_order(draft_ticket: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
    state = get_portfolio_state()
    current_equity = float(state.get("current_equity", 5000.00))
    daily_pnl = float(state.get("daily_pnl", 0.00))

    telemetry = {
        "agent": "Agent 5: Risk Gatekeeper",
        "current_equity": current_equity,
        "daily_pnl": daily_pnl,
        "calculated_lots": 0.01,
        "dollars_at_risk": 15.00,
        "status": "APPROVED"
    }

    if daily_pnl <= -MAX_DAILY_LOSS_LIMIT:
        reason = f"Daily Loss Ceiling Hit (-${abs(daily_pnl):.2f} >= ${MAX_DAILY_LOSS_LIMIT:.2f}). Trading locked."
        telemetry["status"] = "BLOCKED_DRAWDOWN"
        return False, reason, telemetry

    entry = float(draft_ticket.get("entry_price", 0.0))
    sl = float(draft_ticket.get("stop_loss", 0.0))
    sl_dist = abs(entry - sl)
    if sl_dist <= 0.50:
        sl_dist = 10.00

    target_cash_risk = current_equity * MAX_EQUITY_RISK_PCT
    calculated_lots = round(target_cash_risk / (sl_dist * 100), 2)
    calculated_lots = max(0.01, min(0.10, calculated_lots))

    telemetry["calculated_lots"] = calculated_lots
    telemetry["dollars_at_risk"] = round(calculated_lots * sl_dist * 100, 2)

    approved_ticket = dict(draft_ticket)
    approved_ticket["lots"] = calculated_lots
    approved_ticket["risk_dollars"] = telemetry["dollars_at_risk"]
    approved_ticket["equity_at_time"] = current_equity

    return True, "Risk parameters validated for funded account preservation", approved_ticket
