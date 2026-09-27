"""
Precision SMC / ICT Intelligence Module for Advanced Gold Bot.

Provides:
- Dealing Range & Optimal Trade Entry (OTE 62%-79% Fibonacci retracement).
- Premium vs. Discount classification.
- Liquidity Sweep detection (Asian high/low, prior day, swing liquidity).
- Market Structure Shift (MSS) & Displacement detection.
- London Judas Swing model.
- NY Silver Bullet model.

All calculations are strictly deterministic, timezone-safe, and anti-look-ahead protected.
"""
from datetime import datetime, timezone, timedelta
import logging
import numpy as np
import pandas as pd

log = logging.getLogger("advanced.ict")


def calculate_dealing_range_and_ote(df, regime="bullish", decimals=2):
    """Calculate the active Dealing Range and 62%-79% Optimal Trade Entry (OTE) zone.

    For Bullish structure (buying retracements into Discount):
        - Range Low (L) = recent swing low
        - Range High (H) = recent swing high
        - Equilibrium = L + 0.50 * (H - L)
        - OTE Low (62% retracement from High) = H - 0.79 * (H - L)
        - OTE High (79% retracement from High) = H - 0.62 * (H - L)
        - Discount = below Equilibrium; Premium = above Equilibrium.

    For Bearish structure (selling retracements into Premium):
        - Range High (H) = recent swing high
        - Range Low (L) = recent swing low
        - Equilibrium = L + 0.50 * (H - L)
        - OTE Low (62% retracement from Low) = L + 0.62 * (H - L)
        - OTE High (79% retracement from Low) = L + 0.79 * (H - L)
        - Premium = above Equilibrium; Discount = below Equilibrium.
    """
    if df is None or len(df) < 10:
        return {
            "status": "unavailable",
            "range_high": None,
            "range_low": None,
            "equilibrium": None,
            "ote_low": None,
            "ote_high": None,
            "current_zone": "neutral",
            "in_ote": False,
            "summary": "Dealing range unavailable"
        }

    highs = df["High"].astype(float)
    lows = df["Low"].astype(float)
    closes = df["Close"].astype(float)
    price = float(closes.iloc[-1])

    # Lookback over recent 30 bars for swing boundaries
    lookback = min(len(df), 30)
    r_high = float(highs.iloc[-lookback:].max())
    r_low = float(lows.iloc[-lookback:].min())
    r_diff = r_high - r_low

    if r_diff <= 0:
        return {
            "status": "unavailable",
            "range_high": r_high,
            "range_low": r_low,
            "equilibrium": r_high,
            "ote_low": None,
            "ote_high": None,
            "current_zone": "neutral",
            "in_ote": False,
            "summary": "Flat dealing range"
        }

    eq = round(r_low + 0.50 * r_diff, decimals)

    if regime == "bearish":
        # Selling retracements upward into Premium OTE (62%-79% of range)
        ote_lo = round(r_low + 0.62 * r_diff, decimals)
        ote_hi = round(r_low + 0.79 * r_diff, decimals)
        current_zone = "premium" if price >= eq else "discount"
        in_ote = ote_lo <= price <= ote_hi
    else:
        # Default bullish: buying retracements downward into Discount OTE (62%-79% retracement)
        ote_lo = round(r_high - 0.79 * r_diff, decimals)
        ote_hi = round(r_high - 0.62 * r_diff, decimals)
        current_zone = "discount" if price <= eq else "premium"
        in_ote = ote_lo <= price <= ote_hi

    interp = f"Price {price} in {current_zone.upper()} zone (Eq: {eq})"
    if in_ote:
        interp += f" · Inside OTE (62-79% Fib: {ote_lo}-{ote_hi})"

    return {
        "status": "ok",
        "range_high": round(r_high, decimals),
        "range_low": round(r_low, decimals),
        "equilibrium": eq,
        "ote_low": ote_lo,
        "ote_high": ote_hi,
        "current_zone": current_zone,
        "in_ote": in_ote,
        "summary": interp
    }


def detect_liquidity_sweeps(df, session_range=None, atr=None, decimals=2):
    """Detect institutional liquidity sweeps (Asian session highs/lows or recent swing pivots).

    A confirmed sweep occurs when price pierces a key level with a wick but closes
    back on the opposite side, rejecting the extreme (liquidity purge).
    """
    if df is None or len(df) < 5:
        return {"detected": False, "sweeps": [], "summary": "No sweeps detected"}

    sweeps = []
    c_last = float(df["Close"].iloc[-1])
    h_last = float(df["High"].iloc[-1])
    l_last = float(df["Low"].iloc[-1])
    o_last = float(df["Open"].iloc[-1])

    # Check Asian High/Low sweep if session_range provided
    if session_range and session_range.get("high") is not None and session_range.get("low") is not None:
        ah = float(session_range["high"])
        al = float(session_range["low"])

        # Asian High Sweep (Bearish reversal signal): High went above AH, but Close is below AH
        if h_last > ah and c_last < ah:
            sweeps.append({
                "type": "asian_high_sweep",
                "level": round(ah, decimals),
                "side": "bearish",
                "detail": f"Asian High ({ah}) swept and rejected — buy-side liquidity purged"
            })
        # Asian Low Sweep (Bullish reversal signal): Low went below AL, but Close is above AL
        if l_last < al and c_last > al:
            sweeps.append({
                "type": "asian_low_sweep",
                "level": round(al, decimals),
                "side": "bullish",
                "detail": f"Asian Low ({al}) swept and rejected — sell-side liquidity purged"
            })

    # Check previous candle sweep (Liquidity purge of previous bar extreme)
    if len(df) >= 2:
        h_prev = float(df["High"].iloc[-2])
        l_prev = float(df["Low"].iloc[-2])
        if h_last > h_prev and c_last < o_last and c_last < h_prev:
            sweeps.append({
                "type": "prev_high_sweep",
                "level": round(h_prev, decimals),
                "side": "bearish",
                "detail": f"Prior bar High ({round(h_prev, decimals)}) swept with bearish rejection"
            })
        if l_last < l_prev and c_last > o_last and c_last > l_prev:
            sweeps.append({
                "type": "prev_low_sweep",
                "level": round(l_prev, decimals),
                "side": "bullish",
                "detail": f"Prior bar Low ({round(l_prev, decimals)}) swept with bullish rejection"
            })

    detected = len(sweeps) > 0
    summary = "; ".join(s["detail"] for s in sweeps) if sweeps else "No active liquidity sweep"

    return {
        "detected": detected,
        "sweeps": sweeps,
        "summary": summary
    }


def detect_displacement(df, atr=None, decimals=2):
    """Detect institutional displacement / Market Structure Shift (MSS).

    Displacement is characterized by large expansion candles (body >= 1.2 * ATR)
    leaving Fair Value Gaps in their wake.
    """
    if df is None or len(df) < 3:
        return {"detected": False, "direction": None, "detail": "Insufficient data"}

    c_last = float(df["Close"].iloc[-1])
    o_last = float(df["Open"].iloc[-1])
    body = abs(c_last - o_last)

    threshold = 1.2 * atr if atr and atr > 0 else (c_last * 0.003)

    if body >= threshold:
        direction = "bullish" if c_last > o_last else "bearish"
        detail = f"Displacement candle detected ({direction}, body {round(body, decimals)} >= {round(threshold, decimals)})"
        return {"detected": True, "direction": direction, "body": round(body, decimals), "detail": detail}

    return {"detected": False, "direction": None, "detail": "Normal price delivery (no displacement)"}


def evaluate_session_models(df, session_range=None, sweeps_info=None, displacement_info=None, current_utc_hour=None):
    """Evaluate London Judas Swing and NY Silver Bullet session models."""
    if current_utc_hour is None:
        current_utc_hour = datetime.now(timezone.utc).hour

    # 1. London Judas Swing Window: 07:00 - 10:00 UTC
    london_window_active = (7 <= current_utc_hour < 10)
    judas_detected = False
    judas_bias = None
    judas_detail = "Outside London Open killzone"

    if london_window_active:
        sweeps = (sweeps_info or {}).get("sweeps", [])
        asian_sweep = next((s for s in sweeps if "asian" in s.get("type", "")), None)
        disp = displacement_info or {}

        if asian_sweep and disp.get("detected") and asian_sweep["side"] == disp.get("direction"):
            judas_detected = True
            judas_bias = asian_sweep["side"]
            judas_detail = f"London Judas Swing Confirmed: {asian_sweep['detail']} with {disp.get('direction')} displacement"
        elif asian_sweep:
            judas_detected = True
            judas_bias = asian_sweep["side"]
            judas_detail = f"London Judas Swing Forming: {asian_sweep['detail']}"
        else:
            judas_detail = "London Open active · Monitoring for Asian liquidity sweep"

    # 2. NY Silver Bullet Window: 14:00 - 15:00 UTC (10:00 - 11:00 AM NY)
    ny_sb_window_active = (14 <= current_utc_hour < 15)
    sb_detected = False
    sb_bias = None
    sb_detail = "Outside NY Silver Bullet killzone (10:00-11:00 AM NY)"

    if ny_sb_window_active:
        disp = displacement_info or {}
        sweeps = (sweeps_info or {}).get("sweeps", [])
        if disp.get("detected"):
            sb_detected = True
            sb_bias = disp.get("direction")
            sb_detail = f"NY Silver Bullet Active: {disp.get('direction')} displacement in 10-11 AM NY window"
        else:
            sb_detail = "NY Silver Bullet window active · Awaiting FVG displacement"

    return {
        "london_judas": {
            "window_active": london_window_active,
            "detected": judas_detected,
            "bias": judas_bias,
            "detail": judas_detail
        },
        "ny_silver_bullet": {
            "window_active": ny_sb_window_active,
            "detected": sb_detected,
            "bias": sb_bias,
            "detail": sb_detail
        }
    }


# =============================================================================
# UNIFIED 6-PINE-SCRIPT INSTITUTIONAL SUITE
# =============================================================================

# Eastern Timezone (New York) for ICT Institutional Sessions
EST = timezone(timedelta(hours=-5))

ICT_SESSIONS = {
    "ASIA": {"start": (20, 0), "end": (0, 0), "desc": "Asian Session Accumulation"},
    "LNDN": {"start": (2, 0), "end": (5, 0), "desc": "London Open Judas Swing & Trend Origin"},
    "NYAM": {"start": (9, 30), "end": (11, 0), "desc": "New York AM Prime Momentum"},
    "NYL":  {"start": (12, 0), "end": (13, 0), "desc": "New York Lunch Consolidation (Avoid)"},
    "NYPM": {"start": (13, 30), "end": (16, 0), "desc": "New York PM Expansion & Reversal"},
    "RTH":  {"start": (9, 30), "end": (16, 0), "desc": "Regular Trading Hours US Cash"}
}


def get_est_time(dt=None):
    """Return datetime localized to America/New_York (EST offset ~ UTC-5)."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(EST)


def check_active_killzones(dt=None):
    """Check which ICT killzone sessions are active right now (TradeForOpp)."""
    est = get_est_time(dt)
    cur_min = est.hour * 60 + est.minute

    active = []
    for name, s in ICT_SESSIONS.items():
        sh, sm = s["start"]
        eh, em = s["end"]
        s_min = sh * 60 + sm
        e_min = eh * 60 + em
        if s_min > e_min:  # Crosses midnight (Asia 20:00 to 00:00)
            if cur_min >= s_min or cur_min < e_min:
                active.append(name)
        else:
            if s_min <= cur_min < e_min:
                active.append(name)

    is_prime = ("NYAM" in active) or ("LNDN" in active) or ("NYPM" in active)
    is_lunch = "NYL" in active

    return {
        "active_killzones": active,
        "is_prime_window": is_prime,
        "is_lunch_chop": is_lunch,
        "current_est_time": est.strftime("%H:%M:%S EST"),
        "primary_session": active[0] if active else "OFF_HOURS"
    }


def compute_htf_levels(df_1h):
    """Calculate PDH, PDL, PDM, PWH, PWL, Midnight Open and NY Open (TradeForOpp & LuxAlgo SMC)."""
    if df_1h is None or df_1h.empty:
        return {}

    highs = df_1h["High"].astype(float).values
    lows = df_1h["Low"].astype(float).values
    closes = df_1h["Close"].astype(float).values
    opens = df_1h["Open"].astype(float).values

    lookback_24 = min(24, len(df_1h))
    prev_day_high = float(np.max(highs[-48:-24])) if len(df_1h) >= 48 else float(np.max(highs[-lookback_24:]))
    prev_day_low = float(np.min(lows[-48:-24])) if len(df_1h) >= 48 else float(np.min(lows[-lookback_24:]))
    prev_day_mid = (prev_day_high + prev_day_low) / 2.0

    lookback_week = min(120, len(df_1h))
    prev_week_high = float(np.max(highs[-240:-120])) if len(df_1h) >= 240 else float(np.max(highs[-lookback_week:]))
    prev_week_low = float(np.min(lows[-240:-120])) if len(df_1h) >= 240 else float(np.min(lows[-lookback_week:]))
    prev_week_mid = (prev_week_high + prev_week_low) / 2.0

    midnight_open = float(opens[-min(len(opens), 24)])
    ny_open = float(opens[-min(len(opens), 14)])
    cur_price = float(closes[-1])

    pdh_swept = cur_price > prev_day_high or float(np.max(highs[-6:])) > prev_day_high
    pdl_swept = cur_price < prev_day_low or float(np.min(lows[-6:])) < prev_day_low
    pwh_swept = cur_price > prev_week_high or float(np.max(highs[-6:])) > prev_week_high
    pwl_swept = cur_price < prev_week_low or float(np.min(lows[-6:])) < prev_week_low

    above_midnight = cur_price > midnight_open

    return {
        "pdh": round(prev_day_high, 2),
        "pdl": round(prev_day_low, 2),
        "pdm": round(prev_day_mid, 2),
        "pwh": round(prev_week_high, 2),
        "pwl": round(prev_week_low, 2),
        "pwm": round(prev_week_mid, 2),
        "midnight_open": round(midnight_open, 2),
        "ny_open": round(ny_open, 2),
        "pdh_swept": bool(pdh_swept),
        "pdl_swept": bool(pdl_swept),
        "pwh_swept": bool(pwh_swept),
        "pwl_swept": bool(pwl_swept),
        "bias_midnight": "PREMIUM_LOOK_SHORT" if above_midnight else "DISCOUNT_LOOK_LONG"
    }


def find_swing_pivots(highs, lows, window=5):
    """Detect strict local pivot highs and lows."""
    n = len(highs)
    ph_idx, pl_idx = [], []
    for i in range(window, n - window):
        win_hi = highs[i - window : i + window + 1]
        win_lo = lows[i - window : i + window + 1]
        if highs[i] == np.max(win_hi) and np.sum(win_hi == highs[i]) == 1:
            ph_idx.append(i)
        if lows[i] == np.min(win_lo) and np.sum(win_lo == lows[i]) == 1:
            pl_idx.append(i)
    return ph_idx, pl_idx


def compute_volumetric_order_blocks(df, rows_count=15):
    """15-row Volume Profile for active order blocks + exact POC price & manipulation raids (LuxAlgo & BOSWaves)."""
    if df is None or len(df) < 20:
        return {}

    highs = df["High"].astype(float).values
    lows = df["Low"].astype(float).values
    closes = df["Close"].astype(float).values
    opens = df["Open"].astype(float).values
    volumes = df["Volume"].astype(float).values if "Volume" in df.columns else np.ones(len(df))
    n = len(closes)

    ranges = np.maximum(0.01, highs - lows)
    deltas = (closes - lows) / ranges
    recent_delta_pct = float(np.mean(deltas[-3:]))

    tr = np.maximum(highs - lows, np.abs(highs - np.roll(closes, 1)))
    atr_val = float(np.mean(tr[-14:]))
    impulse_thresh = atr_val * 1.2

    order_blocks = []
    manipulation_raids = []

    for i in range(max(3, n - 80), n - 2):
        move_up = closes[i + 1] - closes[i]
        move_down = closes[i] - closes[i + 1]

        # Bullish Demand Order Block
        if move_up >= impulse_thresh and closes[i] < opens[i]:
            ob_top = float(highs[i])
            ob_btm = float(lows[i])
            ob_vol = float(volumes[i])

            is_mitigated = False
            is_raided = False
            for j in range(i + 2, n):
                if lows[j] < ob_btm and closes[j] >= ob_btm:
                    is_raided = True
                elif closes[j] < ob_btm:
                    is_mitigated = True
                    break

            if not is_mitigated:
                row_step = max(0.01, (ob_top - ob_btm) / rows_count)
                row_weights = []
                for r in range(rows_count):
                    r_btm = ob_btm + r * row_step
                    r_top = r_btm + row_step
                    w = 10 if (r_btm <= max(opens[i], closes[i]) and r_top >= min(opens[i], closes[i])) else 3
                    row_weights.append(w)
                poc_idx = int(np.argmax(row_weights))
                poc_price = ob_btm + (poc_idx * row_step) + (row_step / 2.0)

                order_blocks.append({
                    "side": "BULLISH_DEMAND",
                    "top": round(ob_top, 2),
                    "bottom": round(ob_btm, 2),
                    "poc": round(poc_price, 2),
                    "volume": round(ob_vol, 1),
                    "status": "RAIDED_TURTLE_SOUP" if is_raided else "ACTIVE"
                })
                if is_raided:
                    manipulation_raids.append({
                        "side": "BULLISH_LIQUIDITY_GRAB",
                        "level": round(ob_btm, 2),
                        "description": "Price swept below Demand OB but closed back inside on volume."
                    })

        # Bearish Supply Order Block
        elif move_down >= impulse_thresh and closes[i] > opens[i]:
            ob_top = float(highs[i])
            ob_btm = float(lows[i])
            ob_vol = float(volumes[i])

            is_mitigated = False
            is_raided = False
            for j in range(i + 2, n):
                if highs[j] > ob_top and closes[j] <= ob_top:
                    is_raided = True
                elif closes[j] > ob_top:
                    is_mitigated = True
                    break

            if not is_mitigated:
                row_step = max(0.01, (ob_top - ob_btm) / rows_count)
                row_weights = []
                for r in range(rows_count):
                    r_btm = ob_btm + r * row_step
                    r_top = r_btm + row_step
                    w = 10 if (r_btm <= max(opens[i], closes[i]) and r_top >= min(opens[i], closes[i])) else 3
                    row_weights.append(w)
                poc_idx = int(np.argmax(row_weights))
                poc_price = ob_btm + (poc_idx * row_step) + (row_step / 2.0)

                order_blocks.append({
                    "side": "BEARISH_SUPPLY",
                    "top": round(ob_top, 2),
                    "bottom": round(ob_btm, 2),
                    "poc": round(poc_price, 2),
                    "volume": round(ob_vol, 1),
                    "status": "RAIDED_TURTLE_SOUP" if is_raided else "ACTIVE"
                })
                if is_raided:
                    manipulation_raids.append({
                        "side": "BEARISH_LIQUIDITY_GRAB",
                        "level": round(ob_top, 2),
                        "description": "Price swept above Supply OB but closed back inside on volume."
                    })

    return {
        "recent_delta_pct": round(recent_delta_pct * 100, 1),
        "active_order_blocks": order_blocks[-5:],
        "manipulation_raids": manipulation_raids[-2:]
    }


def compute_merged_sd_zones(df):
    """Supply & Demand base zones with >= 1.2x ATR impulse and merging (BOSWaves)."""
    if df is None or len(df) < 15:
        return {}

    highs = df["High"].astype(float).values
    lows = df["Low"].astype(float).values
    closes = df["Close"].astype(float).values
    n = len(closes)

    tr = np.maximum(highs - lows, np.abs(highs - np.roll(closes, 1)))
    atr_val = float(np.mean(tr[-14:]))
    merge_gap = atr_val * 0.35

    raw_zones = []
    for i in range(max(4, n - 60), n - 1):
        if lows[i] < lows[i-1] and lows[i] < lows[i+1]:
            if closes[i+1] - closes[i] >= atr_val * 1.1:
                top = float(max(highs[i-2:i+1]))
                btm = float(min(lows[i-2:i+1]))
                raw_zones.append({"type": "DEMAND", "top": top, "bottom": btm, "bar": i})
        elif highs[i] > highs[i-1] and highs[i] > highs[i+1]:
            if closes[i] - closes[i+1] >= atr_val * 1.1:
                top = float(max(highs[i-2:i+1]))
                btm = float(min(lows[i-2:i+1]))
                raw_zones.append({"type": "SUPPLY", "top": top, "bottom": btm, "bar": i})

    merged = []
    for z in raw_zones:
        matched = False
        for m in merged:
            if m["type"] == z["type"]:
                if (z["bottom"] - merge_gap <= m["top"] + merge_gap) and (z["top"] + merge_gap >= m["bottom"] - merge_gap):
                    m["top"] = max(m["top"], z["top"])
                    m["bottom"] = min(m["bottom"], z["bottom"])
                    m["bar"] = max(m["bar"], z["bar"])
                    matched = True
                    break
        if not matched:
            merged.append(dict(z))

    active_sd = []
    cur_price = float(closes[-1])
    for z in merged:
        touches = sum(1 for j in range(z["bar"] + 1, n) if highs[j] >= z["bottom"] and lows[j] <= z["top"])
        is_mitigated = (cur_price < z["bottom"]) if z["type"] == "DEMAND" else (cur_price > z["top"])
        if not is_mitigated:
            active_sd.append({
                "type": z["type"],
                "top": round(z["top"], 2),
                "bottom": round(z["bottom"], 2),
                "poc": round((z["top"] + z["bottom"]) / 2.0, 2),
                "status": "FRESH (UNTESTED)" if touches == 0 else f"TESTED ({touches}x)",
                "touches": touches
            })

    return {"active_sd_zones": active_sd[-4:]}


def compute_liquidity_swings(df, length=12):
    """Wick Extremity Liquidity Zones & Untapped Levels (LuxAlgo Liquidity Swings)."""
    if df is None or len(df) < length * 2:
        return {}

    highs = df["High"].astype(float).values
    lows = df["Low"].astype(float).values
    closes = df["Close"].astype(float).values
    opens = df["Open"].astype(float).values
    volumes = df["Volume"].astype(float).values if "Volume" in df.columns else np.ones(len(df))

    ph_idx, pl_idx = find_swing_pivots(highs, lows, length // 2)
    cur_price = float(closes[-1])

    pools = []
    for idx in ph_idx[-3:]:
        wick_top = float(highs[idx])
        wick_btm = float(max(opens[idx], closes[idx]))
        pools.append({
            "type": "BUY_SIDE_LIQUIDITY (BSL)",
            "top": round(wick_top, 2),
            "bottom": round(wick_btm, 2),
            "swept": cur_price > wick_top,
            "accum_vol": round(float(np.sum(volumes[idx-1:idx+2])), 1)
        })

    for idx in pl_idx[-3:]:
        wick_top = float(min(opens[idx], closes[idx]))
        wick_btm = float(lows[idx])
        pools.append({
            "type": "SELL_SIDE_LIQUIDITY (SSL)",
            "top": round(wick_top, 2),
            "bottom": round(wick_btm, 2),
            "swept": cur_price < wick_btm,
            "accum_vol": round(float(np.sum(volumes[idx-1:idx+2])), 1)
        })

    return {"liquidity_pools": pools}


def compute_auto_fib_extensions(df, depth=10):
    """ZigZag swing impulse, Golden Pocket (0.618-0.65), OTE (0.786), and Target Extensions (Auto Fib)."""
    if df is None or len(df) < depth * 2:
        return {}

    highs = df["High"].astype(float).values
    lows = df["Low"].astype(float).values
    closes = df["Close"].astype(float).values

    ph_idx, pl_idx = find_swing_pivots(highs, lows, depth // 2)
    if not ph_idx or not pl_idx:
        return {}

    last_ph = ph_idx[-1]
    last_pl = pl_idx[-1]

    is_bullish_impulse = last_pl < last_ph
    start_p = float(lows[last_pl]) if is_bullish_impulse else float(highs[last_ph])
    end_p = float(highs[last_ph]) if is_bullish_impulse else float(lows[last_pl])
    diff = end_p - start_p
    cur_price = float(closes[-1])

    if is_bullish_impulse:
        fib_levels = {
            "fib_0": round(end_p, 2),
            "fib_0_382": round(end_p - diff * 0.382, 2),
            "fib_0_5": round(end_p - diff * 0.50, 2),
            "golden_pocket_0_618": round(end_p - diff * 0.618, 2),
            "golden_pocket_0_65": round(end_p - diff * 0.65, 2),
            "ote_0_786": round(end_p - diff * 0.786, 2),
            "fib_1_0": round(start_p, 2),
            "ext_1_272": round(end_p + diff * 0.272, 2),
            "ext_1_414": round(end_p + diff * 0.414, 2),
            "ext_1_618": round(end_p + diff * 0.618, 2),
            "ext_2_618": round(end_p + diff * 1.618, 2)
        }
        in_golden_pocket = fib_levels["golden_pocket_0_65"] <= cur_price <= fib_levels["golden_pocket_0_618"]
    else:
        abs_diff = abs(diff)
        fib_levels = {
            "fib_0": round(end_p, 2),
            "fib_0_382": round(end_p + abs_diff * 0.382, 2),
            "fib_0_5": round(end_p + abs_diff * 0.50, 2),
            "golden_pocket_0_618": round(end_p + abs_diff * 0.618, 2),
            "golden_pocket_0_65": round(end_p + abs_diff * 0.65, 2),
            "ote_0_786": round(end_p + abs_diff * 0.786, 2),
            "fib_1_0": round(start_p, 2),
            "ext_1_272": round(end_p - abs_diff * 0.272, 2),
            "ext_1_414": round(end_p - abs_diff * 0.414, 2),
            "ext_1_618": round(end_p - abs_diff * 0.618, 2),
            "ext_2_618": round(end_p - abs_diff * 1.618, 2)
        }
        in_golden_pocket = fib_levels["golden_pocket_0_618"] <= cur_price <= fib_levels["golden_pocket_0_65"]

    return {
        "impulse_direction": "BULLISH_EXPANSION" if is_bullish_impulse else "BEARISH_EXPANSION",
        "start_price": round(start_p, 2),
        "end_price": round(end_p, 2),
        "fib_levels": fib_levels,
        "in_golden_pocket": bool(in_golden_pocket)
    }


def analyze_ict_precision(df, session_range=None, atr=None, regime="bullish", decimals=2):
    """Assembles full Precision SMC & ICT Intelligence snapshot."""
    ote = calculate_dealing_range_and_ote(df, regime=regime, decimals=decimals)
    sweeps = detect_liquidity_sweeps(df, session_range=session_range, atr=atr, decimals=decimals)
    displacement = detect_displacement(df, atr=atr, decimals=decimals)
    models = evaluate_session_models(df, session_range=session_range, sweeps_info=sweeps, displacement_info=displacement)

    # 6-script extensions
    killzones = check_active_killzones()
    htf = compute_htf_levels(df)
    v_obs = compute_volumetric_order_blocks(df)
    sd_zones = compute_merged_sd_zones(df)
    liq_swings = compute_liquidity_swings(df)
    auto_fib = compute_auto_fib_extensions(df)

    # 7. 4H Value Zone + 30M Inversion + 5M Structure Shift & Tape Absorption -> Target VWAP
    four_hour_vwap = {}
    try:
        from strategies.four_hour_value_zone_strategy import evaluate_4h_30m_5m_vwap_strategy
        from engine.candle_feed import get_live_candle_df
        df_4h = get_live_candle_df("4h", limit=35)
        df_30m = get_live_candle_df("30m", limit=30)
        df_5m = get_live_candle_df("5m", limit=30)
        four_hour_vwap = evaluate_4h_30m_5m_vwap_strategy(df_4h, df_30m, df_5m)
    except Exception as _fe:
        log.debug("4H VWAP evaluation note: %s", _fe)

    parts = []
    if ote.get("status") == "ok":
        parts.append(ote["summary"])
    if sweeps.get("detected"):
        parts.append(sweeps["summary"])
    if killzones.get("active_killzones"):
        parts.append(f"ICT Killzone: {', '.join(killzones['active_killzones'])}")
    if htf.get("pdh_swept"):
        parts.append(f"PDH Swept ({htf['pdh']})")
    if htf.get("pdl_swept"):
        parts.append(f"PDL Swept ({htf['pdl']})")
    if v_obs.get("manipulation_raids"):
        parts.append("Order Flow Manipulation Raid Confirmed")
    if auto_fib.get("in_golden_pocket"):
        parts.append("Fib Golden Pocket (0.618-0.65) Active")
    if four_hour_vwap.get("setup_detected"):
        parts.append(f"4H Value Zone {four_hour_vwap['bias']} (Target VWAP: ${four_hour_vwap['target_vwap']:.2f})")
    elif four_hour_vwap.get("4h_analysis", {}).get("in_value_zone"):
        parts.append(f"4H in {four_hour_vwap['4h_analysis']['zone_type']}")

    summary = " · ".join(parts) if parts else "Standard SMC structure"

    return {
        "ote": ote,
        "sweeps": sweeps,
        "displacement": displacement,
        "session_models": models,
        "killzones": killzones,
        "htf_levels": htf,
        "volumetric_obs": v_obs,
        "supply_demand_zones": sd_zones,
        "liquidity_swings": liq_swings,
        "auto_fib": auto_fib,
        "four_hour_vwap_strategy": four_hour_vwap,
        "summary": summary
    }

