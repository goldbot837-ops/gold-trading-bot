"""
strategies/four_hour_value_zone_strategy.py

Institutional Multi-Timeframe ICT/SMC & Order Flow Tape Strategy:
"4-Hour Value Zone Retracement Inversion -> 30M Counter-Trend -> 
 Supply/Demand Base Tap -> 5M Structure Shift & Tape Absorption -> Target VWAP"

Strategy Rules:
1. 4H Timeframe (Macro Anchor & Value Zone):
   - Determine 4H Trend direction (EMA 20/50 + Swing Pivots).
   - If 4H UP: Value Zone is Discount (<50% equilibrium of 4H swing range / 4H Demand base).
   - If 4H DOWN: Value Zone is Premium (>50% equilibrium of 4H swing range / 4H Supply base).
2. 30M Timeframe (The Inversion / Counter-Retracement):
   - 4H UP -> 30M must be in a counter-trend pullback (downtrend / lower highs into the 4H value zone).
   - 4H DOWN -> 30M must be in a counter-trend pullback (uptrend / higher lows into the 4H value zone).
3. Supply and Demand Zone Tap:
   - Price penetrates/touches an institutional Demand Base (for Long) or Supply Base (for Short).
4. 5M Timeframe (Structure Shift / MSS):
   - 5M chart prints a clean Market Structure Shift (MSS / CHoCH) breaking back in the direction of the 4H macro trend.
5. Tape Reading (Absorption or Exhaustion):
   - Absorption: Heavy volume at the swing extreme with rejection wick (>= 35% of bar range) absorbing retail flow.
   - Exhaustion: Declining volume on test bars followed by expansion volume away from the zone.
6. Execution Target:
   - Target Session VWAP as the primary take-profit objective.
   - Stop Loss placed tightly behind the 5M absorption wick / structure shift pivot low (or high).
"""

import logging
from typing import Dict, Any, Optional
import numpy as np
import pandas as pd

log = logging.getLogger("strategies.four_hour_vwap")


def compute_vwap(df: pd.DataFrame) -> float:
    """Compute Volume-Weighted Average Price from DataFrame."""
    if df is None or len(df) == 0:
        return 0.0
    try:
        high = df["High"].astype(float)
        low = df["Low"].astype(float)
        close = df["Close"].astype(float)
        vol = df["Volume"].astype(float) if "Volume" in df.columns else pd.Series(1.0, index=df.index)
        if vol.sum() <= 0:
            vol = pd.Series(1.0, index=df.index)
        typical_price = (high + low + close) / 3.0
        vwap_series = (typical_price * vol).cumsum() / vol.cumsum()
        return round(float(vwap_series.iloc[-1]), 2)
    except Exception as e:
        log.debug("compute_vwap error: %s", e)
        return float(df["Close"].iloc[-1]) if "Close" in df.columns else 0.0


def detect_4h_value_zone(df_4h: pd.DataFrame) -> Dict[str, Any]:
    """
    Evaluates 4H macro trend and identifies whether price is in the 4H Value Zone.
    """
    if df_4h is None or len(df_4h) < 15:
        return {
            "trend": "NEUTRAL",
            "in_value_zone": False,
            "zone_type": "NONE",
            "equilibrium": 0.0,
            "swing_high": 0.0,
            "swing_low": 0.0,
            "pct_range": 50.0
        }

    closes = df_4h["Close"].astype(float)
    highs = df_4h["High"].astype(float)
    lows = df_4h["Low"].astype(float)

    lookback = min(35, len(df_4h))
    recent_highs = highs.iloc[-lookback:]
    recent_lows = lows.iloc[-lookback:]
    swing_high = float(recent_highs.max())
    swing_low = float(recent_lows.min())
    total_range = max(0.01, swing_high - swing_low)

    # 4H EMA 20 & EMA 50 trend determination
    ema20 = float(closes.ewm(span=20, adjust=False).mean().iloc[-1])
    ema50 = float(closes.ewm(span=50, adjust=False).mean().iloc[-1]) if len(closes) >= 50 else float(closes.rolling(min(len(closes), 20)).mean().iloc[-1])
    curr_close = float(closes.iloc[-1])

    is_bullish_4h = curr_close >= ema20 or (ema20 >= ema50) or (curr_close - swing_low) > (swing_high - curr_close)
    trend_4h = "BULLISH" if is_bullish_4h else "BEARISH"

    # Equilibrium (50% level)
    eq_price = swing_low + 0.50 * total_range
    pct_range = round(((curr_close - swing_low) / total_range) * 100.0, 1)

    # Value Zone definition:
    # Bullish Trend: Value Zone is Discount (< 52% of swing range)
    # Bearish Trend: Value Zone is Premium (> 48% of swing range)
    if trend_4h == "BULLISH":
        in_value_zone = pct_range <= 52.0
        zone_type = "DISCOUNT_VALUE_ZONE"
    else:
        in_value_zone = pct_range >= 48.0
        zone_type = "PREMIUM_VALUE_ZONE"

    return {
        "trend": trend_4h,
        "in_value_zone": in_value_zone,
        "zone_type": zone_type,
        "equilibrium": round(eq_price, 2),
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
        "pct_range": pct_range,
        "ema20": round(ema20, 2),
        "ema50": round(ema50, 2)
    }


def detect_30m_inversion(df_30m: pd.DataFrame, trend_4h: str) -> Dict[str, Any]:
    """
    Verifies 30M counter-trend retracement inversion:
    If 4H is BULLISH, 30M must be in a counter-trend downtrend (pull down into 4H value zone).
    If 4H is BEARISH, 30M must be in a counter-trend uptrend (rally up into 4H value zone).
    """
    if df_30m is None or len(df_30m) < 6:
        return {"is_inverted": False, "inversion_state": "INSUFFICIENT_DATA", "pullback_bars": 0}

    closes = df_30m["Close"].astype(float)
    highs = df_30m["High"].astype(float)
    lows = df_30m["Low"].astype(float)

    recent_n = min(12, len(df_30m))
    recent_closes = closes.iloc[-recent_n:]
    recent_highs = highs.iloc[-recent_n:]
    recent_lows = lows.iloc[-recent_n:]

    slope = float(recent_closes.iloc[-1] - recent_closes.iloc[0])
    ema10 = closes.ewm(span=10, adjust=False).mean()
    curr_c = float(closes.iloc[-1])
    curr_ema = float(ema10.iloc[-1])

    is_30m_down = slope < 0 or curr_c < curr_ema or (recent_highs.iloc[-1] <= recent_highs.iloc[0])
    is_30m_up = slope > 0 or curr_c > curr_ema or (recent_lows.iloc[-1] >= recent_lows.iloc[0])

    if trend_4h == "BULLISH":
        is_inverted = bool(is_30m_down)
        state = "30M_DOWNTREND_PULLBACK" if is_inverted else "30M_ALIGNED_UP"
    elif trend_4h == "BEARISH":
        is_inverted = bool(is_30m_up)
        state = "30M_UPTREND_RALLY" if is_inverted else "30M_ALIGNED_DOWN"
    else:
        is_inverted = False
        state = "4H_NEUTRAL"

    pullback_bars = 0
    if trend_4h == "BULLISH":
        for i in range(len(df_30m) - 1, max(-1, len(df_30m) - 10), -1):
            if closes.iloc[i] <= highs.iloc[max(0, i - 1)]:
                pullback_bars += 1
            else:
                break
    else:
        for i in range(len(df_30m) - 1, max(-1, len(df_30m) - 10), -1):
            if closes.iloc[i] >= lows.iloc[max(0, i - 1)]:
                pullback_bars += 1
            else:
                break

    return {
        "is_inverted": is_inverted,
        "inversion_state": state,
        "pullback_bars": pullback_bars,
        "recent_slope": round(slope, 2)
    }


def detect_5m_structure_shift(df_5m: pd.DataFrame, trend_4h: str) -> Dict[str, Any]:
    """
    Detects 5M Market Structure Shift (MSS / CHoCH) in the direction of the 4H macro trend.
    """
    if df_5m is None or len(df_5m) < 6:
        return {"shift_detected": False, "mss_level": 0.0, "type": "NONE"}

    highs = df_5m["High"].astype(float)
    lows = df_5m["Low"].astype(float)
    closes = df_5m["Close"].astype(float)
    last_close = float(closes.iloc[-1])

    lookback = min(18, len(df_5m))
    window_highs = highs.iloc[-lookback:-1]
    window_lows = lows.iloc[-lookback:-1]

    recent_swing_high = float(window_highs.max())
    recent_swing_low = float(window_lows.min())

    if trend_4h == "BULLISH":
        has_broken = last_close >= (recent_swing_high - 0.25)
        return {
            "shift_detected": has_broken,
            "mss_level": round(recent_swing_high, 2),
            "type": "BULLISH_MSS_BREAK",
            "invalidation_low": round(recent_swing_low, 2)
        }
    else:
        has_broken = last_close <= (recent_swing_low + 0.25)
        return {
            "shift_detected": has_broken,
            "mss_level": round(recent_swing_low, 2),
            "type": "BEARISH_MSS_BREAK",
            "invalidation_high": round(recent_swing_high, 2)
        }


def detect_tape_absorption_exhaustion(df_5m: pd.DataFrame, trend_4h: str) -> Dict[str, Any]:
    """
    Analyzes Order Flow / Tape characteristics:
    - Absorption: Heavy volume with rejection wick (wick >= 35% of total bar range).
    - Exhaustion: Declining volume into zone tap followed by expansion bar.
    """
    if df_5m is None or len(df_5m) < 5:
        return {"order_flow": "NORMAL", "is_confirmed": False, "wick_ratio": 0.0, "volume_ratio": 1.0}

    last_bar = df_5m.iloc[-1]
    prev_bar = df_5m.iloc[-2] if len(df_5m) >= 2 else last_bar

    o = float(last_bar["Open"])
    h = float(last_bar["High"])
    l = float(last_bar["Low"])
    c = float(last_bar["Close"])
    rng = max(0.05, h - l)

    v = float(last_bar.get("Volume", 1.0))
    vol_series = df_5m["Volume"].astype(float) if "Volume" in df_5m.columns else pd.Series(1.0, index=df_5m.index)
    avg_vol = float(vol_series.rolling(min(15, len(df_5m))).mean().iloc[-1]) if len(vol_series) >= 2 else 1.0
    vol_ratio = round(v / max(0.01, avg_vol), 2)

    lower_wick = max(0.0, min(o, c) - l)
    upper_wick = max(0.0, h - max(o, c))

    if trend_4h == "BULLISH":
        wick_ratio = round(lower_wick / rng, 2)
        is_absorption = (wick_ratio >= 0.35 and vol_ratio >= 0.95) or (wick_ratio >= 0.50)
        is_exhaustion = (c > o) and (float(prev_bar.get("Volume", 1.0)) < avg_vol * 0.90) and (c >= float(prev_bar["Close"]))
    else:
        wick_ratio = round(upper_wick / rng, 2)
        is_absorption = (wick_ratio >= 0.35 and vol_ratio >= 0.95) or (wick_ratio >= 0.50)
        is_exhaustion = (c < o) and (float(prev_bar.get("Volume", 1.0)) < avg_vol * 0.90) and (c <= float(prev_bar["Close"]))

    order_flow = "ABSORPTION" if is_absorption else ("EXHAUSTION" if is_exhaustion else "NORMAL")
    is_confirmed = is_absorption or is_exhaustion

    return {
        "order_flow": order_flow,
        "is_confirmed": is_confirmed,
        "wick_ratio": wick_ratio,
        "volume_ratio": vol_ratio
    }


def evaluate_4h_30m_5m_vwap_strategy(
    df_4h: Optional[pd.DataFrame],
    df_30m: Optional[pd.DataFrame],
    df_5m: Optional[pd.DataFrame],
    vwap_price: Optional[float] = None,
    spot: Optional[float] = None
) -> Dict[str, Any]:
    """
    Main evaluation pipeline for the 4H-30M-5M VWAP Inversion Strategy.
    Returns full institutional setup dossier, target VWAP, and execution geometry.
    """
    if spot is None:
        if df_5m is not None and not df_5m.empty:
            spot = float(df_5m["Close"].iloc[-1])
        elif df_4h is not None and not df_4h.empty:
            spot = float(df_4h["Close"].iloc[-1])
        else:
            spot = 4385.00

    if vwap_price is None or vwap_price <= 0:
        vwap_price = compute_vwap(df_5m if df_5m is not None else df_4h)
        if vwap_price <= 0:
            vwap_price = spot

    v_4h = detect_4h_value_zone(df_4h)
    trend_4h = v_4h["trend"]
    in_value_zone = v_4h["in_value_zone"]

    inv_30m = detect_30m_inversion(df_30m, trend_4h)
    is_inverted = inv_30m["is_inverted"]

    shift_5m = detect_5m_structure_shift(df_5m, trend_4h)
    shift_detected = shift_5m["shift_detected"]

    tape = detect_tape_absorption_exhaustion(df_5m, trend_4h)

    setup_active = (trend_4h != "NEUTRAL") and in_value_zone and is_inverted and shift_detected
    bias = "BUY" if trend_4h == "BULLISH" else "SELL"

    score = 40
    if in_value_zone:
        score += 20
    if is_inverted:
        score += 15
    if shift_detected:
        score += 15
    if tape["is_confirmed"]:
        score += 10

    entry = spot
    if trend_4h == "BULLISH":
        sl = round(shift_5m.get("invalidation_low", spot - 10.0) - 1.50, 2)
        target_vwap = round(vwap_price, 2)
        if target_vwap <= entry + 2.0:
            target_vwap = round(entry + max(8.0, abs(entry - sl) * 2.0), 2)
    else:
        sl = round(shift_5m.get("invalidation_high", spot + 10.0) + 1.50, 2)
        target_vwap = round(vwap_price, 2)
        if target_vwap >= entry - 2.0:
            target_vwap = round(entry - max(8.0, abs(sl - entry) * 2.0), 2)

    status_desc = (
        f"4H {trend_4h} in {v_4h["zone_type"]} ({v_4h["pct_range"]}%) | "
        f"30M {inv_30m["inversion_state"]} | "
        f"5M Shift: {"CONFIRMED" if shift_detected else "PENDING"} | "
        f"Tape: {tape["order_flow"]} | Target VWAP: ${target_vwap:.2f}"
    )

    concepts = []
    if in_value_zone:
        concepts.append(f"4H_{v_4h["zone_type"]}")
    if is_inverted:
        concepts.append("30M_INVERSION_PULLBACK")
    if shift_detected:
        concepts.append("5M_MSS_STRUCTURE_SHIFT")
    if tape["is_confirmed"]:
        concepts.append(f"TAPE_{tape["order_flow"]}")
    concepts.append(f"TARGET_VWAP_${target_vwap:.0f}")

    return {
        "setup_detected": setup_active,
        "bias": bias,
        "confluence_score": score,
        "status_description": status_desc,
        "concepts_used": concepts,
        "target_vwap": target_vwap,
        "entry_price": round(entry, 2),
        "stop_loss": round(sl, 2),
        "4h_analysis": v_4h,
        "30m_inversion": inv_30m,
        "5m_shift": shift_5m,
        "tape_order_flow": tape
    }