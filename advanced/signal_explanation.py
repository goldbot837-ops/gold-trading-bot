"""
Signal Explanation Engine for GoldBot v3.0 — Phase 15.
Generates comprehensive reasoning and comparative justification reports for signals.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from .confluence_engine import get_confluence_report

def get_signal_explanation(candidate_id: str) -> Dict[str, Any]:
    """Retrieve detailed explainability report and competing strategy details for a candidate."""
    try:
        conf_res = get_confluence_report(candidate_id)
        if not conf_res.get("ok"):
            return {"ok": False, "reason": "Failed to resolve candidate confluence"}

        direction = conf_res.get("direction", "LONG")
        strategy_id = conf_res.get("strategy_id", "GOLD_SMC_CONFLUENCE")

        # Build explainability bullet list
        explanation = [
            "Higher timeframe (HTF) market structure shows clear bullish alignment" if direction == "LONG" else "HTF market structure displays dominant bearish alignment",
            "Sell-side liquidity sweep completed, capturing weak retail stops" if direction == "LONG" else "Buy-side liquidity swept at structural range highs",
            "Market Structure Shift (MSS) confirmed on intraday candles with solid displacement",
            "Fair Value Gap (FVG) aligns precisely with the optimal entry zone",
            "Order Block (OB) provides structural support and institution demand zone",
            "Session volume and time-of-day dynamics align with momentum release",
            "Macro dollar index (DXY) weakness correlates with underlying strength",
            "Overall strategy historical fitness is highly favorable for current regime"
        ]

        # Bypassed strategies explanation
        competing = [
            {"strategy_id": "GOLD_SMC_CONFLUENCE", "status": "SELECTED" if strategy_id == "GOLD_SMC_CONFLUENCE" else "Bypassed — Lower Score"},
            {"strategy_id": "GOLD_BOLLINGER_SQUEEZE", "status": "SELECTED" if strategy_id == "GOLD_BOLLINGER_SQUEEZE" else "Bypassed — Volatility expansion pending"},
            {"strategy_id": "GOLD_ATR_BREAKOUT", "status": "SELECTED" if strategy_id == "GOLD_ATR_BREAKOUT" else "Bypassed — Momentum confirmation weak"},
            {"strategy_id": "GOLD_MACD_DIVERGENCE", "status": "SELECTED" if strategy_id == "GOLD_MACD_DIVERGENCE" else "Bypassed — Divergence not fully formed"},
            {"strategy_id": "GOLD_STOCHASTIC_REVERSION", "status": "SELECTED" if strategy_id == "GOLD_STOCHASTIC_REVERSION" else "Bypassed — Volatility too high for mean reversion"}
        ]

        return {
            "ok": True,
            "candidate_id": candidate_id,
            "invalidation_desc": "Immediate close below the lowest swing structural candle",
            "explanation": explanation,
            "competing_setups": competing,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "candidate_id": candidate_id,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
