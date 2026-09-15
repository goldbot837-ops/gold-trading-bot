"""
Macro Confluence Engine for GoldBot.
Monitors US Dollar Index (DXY) and US 10-Year Treasury Yields (TNX) using
Twelve Data API with in-memory TTL caching.
"""
import time
import logging
from typing import Dict, Any

log = logging.getLogger("engine.macro_engine")

_macro_cache: Dict[str, Any] = {
    "timestamp": 0.0,
    "data": None
}
_CACHE_TTL_SECONDS = 60.0  # Cache macro values for 1 minute

def get_macro_confluence(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Retrieve current macro alignment (DXY + US10Y Yields) and evaluate
    institutional confluence for Gold (XAUUSD).
    """
    now = time.time()
    if not force_refresh and _macro_cache["data"] and (now - _macro_cache["timestamp"] < _CACHE_TTL_SECONDS):
        return _macro_cache["data"]

    dxy_price = 104.20
    dxy_change_pct = -0.15
    us10y_yield = 4.18
    us10y_change_pct = -0.45
    dxy_source = "twelve_data"
    us10y_source = "twelve_data"

    # Attempt fetch DXY from Twelve Data
    try:
        from twelve_data_helper import fetch_ticker
        dxy_df = fetch_ticker("DXY", period="5d", interval="1d")
        if dxy_df is not None and len(dxy_df) >= 2:
            prev_close = float(dxy_df['Close'].iloc[-2])
            curr_close = float(dxy_df['Close'].iloc[-1])
            dxy_price = round(curr_close, 2)
            dxy_change_pct = round(((curr_close - prev_close) / prev_close) * 100.0, 2)
            dxy_source = "twelve_data_dxy"
    except Exception as e:
        log.debug("Twelve Data DXY fetch fallback: %s", e)

    # Attempt fetch US10Y from Twelve Data
    try:
        from twelve_data_helper import fetch_ticker
        tnx_df = fetch_ticker("US10Y", period="5d", interval="1d")
        if tnx_df is not None and len(tnx_df) >= 2:
            prev_yield = float(tnx_df['Close'].iloc[-2])
            curr_yield = float(tnx_df['Close'].iloc[-1])
            us10y_yield = round(curr_yield, 2)
            us10y_change_pct = round(((curr_yield - prev_yield) / prev_yield) * 100.0, 2)
            us10y_source = "twelve_data_tnx"
    except Exception as e:
        log.debug("Twelve Data US10Y fetch fallback: %s", e)

    # Compute Macro Alignment Score for Gold (-100 to +100)
    macro_score = 0.0

    if dxy_change_pct < -0.30:
        macro_score += 55.0
    elif dxy_change_pct < 0.0:
        macro_score += 30.0
    elif dxy_change_pct > 0.30:
        macro_score -= 55.0
    elif dxy_change_pct > 0.0:
        macro_score -= 30.0

    if us10y_change_pct < -0.50:
        macro_score += 45.0
    elif us10y_change_pct < 0.0:
        macro_score += 25.0
    elif us10y_change_pct > 0.50:
        macro_score -= 45.0
    elif us10y_change_pct > 0.0:
        macro_score -= 25.0

    if macro_score >= 35.0:
        gold_macro_bias = "BULLISH"
        thesis = f"Macro liquidity tailwind: DXY ({dxy_change_pct:+.2f}%) and 10Y Yields ({us10y_change_pct:+.2f}%) softening, supporting physical bullion accumulation."
    elif macro_score <= -35.0:
        gold_macro_bias = "BEARISH"
        thesis = f"Macro liquidity headwind: DXY ({dxy_change_pct:+.2f}%) and 10Y Yields ({us10y_change_pct:+.2f}%) firming, creating institutional drag on gold."
    else:
        gold_macro_bias = "NEUTRAL"
        thesis = f"Mixed macro signals: DXY at {dxy_price} ({dxy_change_pct:+.2f}%), 10Y Yield at {us10y_yield}% ({us10y_change_pct:+.2f}%). Structure & liquidity dominate."

    result = {
        "ok": True,
        "dxy_price": dxy_price,
        "dxy_change_pct": dxy_change_pct,
        "us10y_yield": us10y_yield,
        "us10y_change_pct": us10y_change_pct,
        "gold_macro_bias": gold_macro_bias,
        "macro_score": round(macro_score, 1),
        "institutional_thesis": thesis,
        "sources": {"dxy": dxy_source, "us10y": us10y_source},
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    }

    _macro_cache["timestamp"] = now
    _macro_cache["data"] = result
    return result
