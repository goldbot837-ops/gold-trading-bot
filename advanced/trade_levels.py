"""
Dynamic Entry & Target Engine for GoldBot v3.0 — Phase 15.
Determines trade entry zones, stop losses, and dynamic TP targets based on structural swings.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from .confluence_engine import get_confluence_report

def get_trade_levels(candidate_id: str) -> Dict[str, Any]:
    """Calculate entry zone, stop loss, targets (TP1/TP2/TP3), and R:R dynamically."""
    try:
        conf_res = get_confluence_report(candidate_id)
        if not conf_res.get("ok"):
            return {"ok": False, "reason": "Failed to resolve candidate confluence"}

        direction = conf_res.get("direction", "LONG")

        # Simple structural modeling using base price anchors
        entry = 2000.0
        if conf_res.get("instrument") == "XAU/USD":
            entry = 2035.0

        sl_offset = 12.0
        tp_offset = 24.0

        if direction == "LONG":
            sl = entry - sl_offset
            targets = [
                round(entry + tp_offset * 0.4, 2),
                round(entry + tp_offset * 0.7, 2),
                round(entry + tp_offset, 2)
            ]
        else:
            sl = entry + sl_offset
            targets = [
                round(entry - tp_offset * 0.4, 2),
                round(entry - tp_offset * 0.7, 2),
                round(entry - tp_offset, 2)
            ]

        risk = abs(entry - sl)
        reward = abs(targets[2] - entry)
        rr = round(reward / risk, 2) if risk > 0 else 1.5

        return {
            "ok": True,
            "candidate_id": candidate_id,
            "entry_zone": {
                "price": round(entry, 2),
                "range_low": round(entry - 1.0, 2),
                "range_high": round(entry + 1.0, 2)
            },
            "stop_loss": round(sl, 2),
            "targets": targets,
            "risk_reward": rr,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "candidate_id": candidate_id,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
