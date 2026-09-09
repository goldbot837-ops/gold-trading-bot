"""
Performance Attribution Engine & MAE/MFE Analytics for GoldBot v3.0.

Calculates Maximum Adverse Excursion (MAE), Maximum Favorable Excursion (MFE),
realized R-multiples, and categorizes trade performance by instrument, setup type,
session, ICT elements, and macro conditions.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)


def calculate_mae_mfe(
    entry_price: float,
    stop_loss: float,
    max_high: float,
    min_low: float,
    close_price: float,
    side: str
) -> Dict[str, float]:
    """Calculate MAE, MFE in pips and R-multiple."""
    if not entry_price or not stop_loss:
        return {"mae_pips": 0.0, "mfe_pips": 0.0, "realized_r": 0.0}

    sl_distance = abs(entry_price - stop_loss)
    if sl_distance == 0:
        sl_distance = 1.0

    side_upper = (side or "").upper()
    if "BUY" in side_upper:
        adverse_diff = max(0.0, entry_price - min_low)
        favorable_diff = max(0.0, max_high - entry_price)
        realized_diff = close_price - entry_price
    else:  # SELL
        adverse_diff = max(0.0, max_high - entry_price)
        favorable_diff = max(0.0, entry_price - min_low)
        realized_diff = entry_price - close_price

    mae_pips = round(adverse_diff * 10.0, 1)  # For Gold, 1.0 = 10 pips
    mfe_pips = round(favorable_diff * 10.0, 1)
    realized_r = round(realized_diff / sl_distance, 2)

    return {
        "mae_pips": mae_pips,
        "mfe_pips": mfe_pips,
        "realized_r": realized_r
    }


def record_trade_attribution(trade_data: Dict[str, Any]) -> Dict[str, Any]:
    """Record multi-dimensional attribution for a completed trade."""
    trace_id = trade_data.get("signal_trace_id", "")
    key = "perf_attribution_history"
    records = load_memory(key, default=[])

    attribution_item = {
        "signal_trace_id": trace_id,
        "instrument": trade_data.get("instrument", "XAU/USD"),
        "direction": trade_data.get("direction", "BUY"),
        "session": trade_data.get("session", "NY"),
        "setup_type": trade_data.get("setup_type", "SMC/ICT"),
        "mae_pips": trade_data.get("mae_pips", 0.0),
        "mfe_pips": trade_data.get("mfe_pips", 0.0),
        "realized_r": trade_data.get("realized_r", 0.0),
        "execution_quality": trade_data.get("execution_quality", "ACCEPTABLE"),
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }

    records.append(attribution_item)
    if len(records) > 200:
        records = records[-200:]
    save_memory(key, records)

    return attribution_item


def get_performance_attribution_summary() -> Dict[str, Any]:
    """Retrieve aggregated performance metrics grouped by setup and session."""
    records = load_memory("perf_attribution_history", default=[])
    total = len(records)
    if total == 0:
        return {
            "total_trades": 0,
            "avg_realized_r": 0.0,
            "avg_mae_pips": 0.0,
            "avg_mfe_pips": 0.0,
            "by_direction": {},
            "by_session": {}
        }

    sum_r = sum(r.get("realized_r", 0.0) for r in records)
    sum_mae = sum(r.get("mae_pips", 0.0) for r in records)
    sum_mfe = sum(r.get("mfe_pips", 0.0) for r in records)

    by_dir: Dict[str, int] = {}
    by_sess: Dict[str, int] = {}

    for r in records:
        d = r.get("direction", "UNKNOWN")
        s = r.get("session", "UNKNOWN")
        by_dir[d] = by_dir.get(d, 0) + 1
        by_sess[s] = by_sess.get(s, 0) + 1

    return {
        "total_trades": total,
        "avg_realized_r": round(sum_r / total, 2),
        "avg_mae_pips": round(sum_mae / total, 1),
        "avg_mfe_pips": round(sum_mfe / total, 1),
        "by_direction": by_dir,
        "by_session": by_sess
    }
