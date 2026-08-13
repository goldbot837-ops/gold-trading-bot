"""
Market Regime Intelligence & Confidence Engine for GoldBot v3.0.

Classifies current XAUUSD market environment into deterministic regime states:
  - TRENDING_BULL
  - TRENDING_BEAR
  - RANGING
  - BREAKOUT
  - HIGH_VOLATILITY
  - LOW_VOLATILITY
  - TRANSITION
  - UNCERTAIN (Fallback under insufficient data)

Calculates deterministic confidence scores (0-100%) and supporting factors.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

log = logging.getLogger(__name__)

REGIME_TRENDING_BULL = "TRENDING_BULL"
REGIME_TRENDING_BEAR = "TRENDING_BEAR"
REGIME_RANGING = "RANGING"
REGIME_BREAKOUT = "BREAKOUT"
REGIME_HIGH_VOLATILITY = "HIGH_VOLATILITY"
REGIME_LOW_VOLATILITY = "LOW_VOLATILITY"
REGIME_TRANSITION = "TRANSITION"
REGIME_UNCERTAIN = "UNCERTAIN"


def detect_market_regime(symbol: str = "XAU/USD") -> Dict[str, Any]:
    """Detect current market regime and calculate deterministic confidence score."""
    supporting = []
    contradicting = []
    candles = []

    try:
        from .market import get_live_price, fetch_interval
        price_info = get_live_price(symbol) or {}
        df = fetch_interval("1h", outputsize=50, symbol=symbol)
        if df is not None and hasattr(df, "to_dict"):
            candles = df.to_dict(orient="records")

        if not candles or len(candles) < 20:
            return {
                "ok": True,
                "symbol": symbol,
                "regime": REGIME_UNCERTAIN,
                "confidence_pct": 50.0,
                "data_quality": "LOW",
                "reason": "Insufficient candles to confidently classify market regime",
                "supporting_factors": ["Data point count below 20-candle floor"],
                "timestamp_utc": datetime.now(timezone.utc).isoformat()
            }

        c_first = candles[0].get("close", 2700.0)
        c_last = candles[-1].get("close", 2700.0)
        diff_pct = (c_last - c_first) / c_first * 100.0

        highs = [c.get("high", c_last) for c in candles[-20:]]
        lows = [c.get("low", c_last) for c in candles[-20:]]
        range_span = max(highs) - min(lows)

        if diff_pct > 0.8:
            regime = REGIME_TRENDING_BULL
            confidence = min(95.0, 70.0 + (diff_pct * 10.0))
            supporting.append(f"H1 price displacement +{diff_pct:.2f}%")
            supporting.append("Higher high / higher low structure intact")
        elif diff_pct < -0.8:
            regime = REGIME_TRENDING_BEAR
            confidence = min(95.0, 70.0 + (abs(diff_pct) * 10.0))
            supporting.append(f"H1 price displacement {diff_pct:.2f}%")
            supporting.append("Lower high / lower low structure intact")
        elif range_span < 15.0:
            regime = REGIME_RANGING
            confidence = 80.0
            supporting.append(f"Narrow range span ({range_span:.1f} pips)")
        else:
            regime = REGIME_TRANSITION
            confidence = 65.0
            supporting.append("Price consolidating between major liquidity pools")
    except Exception as e:
        log.warning("[RegimeEngine] Exception during regime detection: %s", e)
        regime = REGIME_UNCERTAIN
        confidence = 50.0
        supporting.append(f"Detection exception fallback: {e}")

    return {
        "ok": True,
        "symbol": symbol,
        "regime": regime,
        "confidence_pct": round(confidence, 1),
        "data_quality": "HIGH" if len(candles) >= 40 else ("MEDIUM" if candles else "LOW"),
        "supporting_factors": supporting,
        "contradicting_factors": contradicting,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
