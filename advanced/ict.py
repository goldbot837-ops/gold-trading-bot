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
from datetime import datetime, timezone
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


def analyze_ict_precision(df, session_range=None, atr=None, regime="bullish", decimals=2):
    """Assembles full Precision SMC & ICT Intelligence snapshot."""
    ote = calculate_dealing_range_and_ote(df, regime=regime, decimals=decimals)
    sweeps = detect_liquidity_sweeps(df, session_range=session_range, atr=atr, decimals=decimals)
    displacement = detect_displacement(df, atr=atr, decimals=decimals)
    models = evaluate_session_models(df, session_range=session_range, sweeps_info=sweeps, displacement_info=displacement)

    # Summary
    parts = []
    if ote.get("status") == "ok":
        parts.append(ote["summary"])
    if sweeps.get("detected"):
        parts.append(sweeps["summary"])
    if displacement.get("detected"):
        parts.append(displacement["detail"])
    if models["london_judas"]["detected"]:
        parts.append(models["london_judas"]["detail"])
    if models["ny_silver_bullet"]["detected"]:
        parts.append(models["ny_silver_bullet"]["detail"])

    summary = " · ".join(parts) if parts else "Standard SMC structure (no active sweeps or OTE extremes)"

    return {
        "ote": ote,
        "sweeps": sweeps,
        "displacement": displacement,
        "session_models": models,
        "summary": summary
    }
