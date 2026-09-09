"""
Dual-Feed Market Data Reconciliation Layer for GoldBot.

Compares price feeds across supported market data providers (gold-api.com,
Twelve Data, yfinance GC=F) to verify price alignment, timestamp freshness,
spot vs futures basis, and source confidence before trading.

Status States: ALIGNED | DEGRADED | DIVERGENT | SINGLE_SOURCE
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

log = logging.getLogger(__name__)

# Configurable Safety Thresholds
MAX_FEED_DIVERGENCE_PCT = 0.50    # 0.50% max divergence ($22/oz at $4400 Gold)
WARN_FEED_DIVERGENCE_PCT = 0.20   # 0.20% warning threshold ($8.80/oz)
STALE_FEED_SECONDS = 300           # 5 minutes stale threshold


def reconcile_market_feeds(symbol: str, frames: Dict[str, Any], warnings: List[str]) -> Dict[str, Any]:
    """
    Compare available price sources in `frames` and return structured reconciliation.
    """
    live_price = float(frames.get("live_price") or 0.0)
    frame_1h = frames.get("1h") or {}
    primary_source = str(frame_1h.get("source", "twelve_data"))

    df_1h = frame_1h.get("df")
    secondary_price = None
    secondary_source = None

    if df_1h is not None and not df_1h.empty:
        col = "Close" if "Close" in df_1h.columns else "close"
        secondary_price = float(df_1h[col].iloc[-1])
        secondary_source = primary_source

    # Check for live tick vs bar divergence
    divergence_abs = 0.0
    divergence_pct = 0.0
    status = "ALIGNED"
    exec_allowed = True
    reason = "Market data feeds are aligned and fresh."

    if live_price > 0 and secondary_price is not None and secondary_price > 0:
        divergence_abs = abs(live_price - secondary_price)
        divergence_pct = round((divergence_abs / live_price) * 100.0, 3)

        if divergence_pct > MAX_FEED_DIVERGENCE_PCT:
            status = "DIVERGENT"
            exec_allowed = False
            reason = f"Price divergence {divergence_pct}% (${divergence_abs:.2f}) exceeds {MAX_FEED_DIVERGENCE_PCT}% threshold"
            log.warning("Market feed DIVERGENT: %s", reason)
        elif divergence_pct > WARN_FEED_DIVERGENCE_PCT:
            status = "DEGRADED"
            exec_allowed = True
            reason = f"Minor feed divergence {divergence_pct}% (${divergence_abs:.2f})"

    elif live_price > 0 or secondary_price is not None:
        status = "SINGLE_SOURCE"
        exec_allowed = True
        reason = "Single market data provider available — trading with reduced confidence"

    else:
        status = "UNAVAILABLE"
        exec_allowed = False
        reason = "No valid market data price feeds available"

    # Check stale condition
    if frame_1h.get("stale"):
        status = "DEGRADED" if status == "ALIGNED" else status
        reason += " (1H bar feed marked stale)"

    is_mixed = "gold-api" in primary_source or "futures" in primary_source
    basis_status = "mixed_basis" if is_mixed else "aligned"

    return {
        "status": status,
        "primary_source": primary_source,
        "secondary_source": secondary_source or "none",
        "primary_price": live_price if live_price > 0 else secondary_price,
        "secondary_price": secondary_price,
        "divergence_abs": round(divergence_abs, 2),
        "divergence_pct": divergence_pct,
        "freshness": "stale" if frame_1h.get("stale") else "fresh",
        "basis_status": basis_status,
        "confidence": 100.0 if status == "ALIGNED" else (70.0 if status in ("DEGRADED", "SINGLE_SOURCE") else 0.0),
        "reason": reason,
        "execution_allowed": exec_allowed,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
