"""
Agent 3 — SMC/ICT Strategy Agent
Your personal strategy coded as free logic.

Entry rules:
1. Identify BSL/SSL (liquidity) on 1H
2. Wait for sweep on 5min (wick beyond level, close back)
3. Wait for full candle close including wick
4. Confirm MSS on 5min (break of structure after sweep)
5. Find FVG created during sweep move
6. Enter when price retraces into FVG
7. SL: 1R above/below swept level
8. TP: previous opposite liquidity level
9. Minimum 1.5R filter — skip if TP too close
10. London (07-12 UTC) and New York (13-17 UTC) only
"""

import pandas as pd
import numpy as np
from datetime import datetime, timezone


# ── Session filter ─────────────────────────────────────────────
def is_valid_session() -> bool:
    hour = datetime.now(timezone.utc).hour
    london = 7 <= hour < 12
    new_york = 13 <= hour < 17
    return london or new_york


def get_session_name() -> str:
    hour = datetime.now(timezone.utc).hour
    if 7 <= hour < 12:
        return "LONDON"
    if 13 <= hour < 17:
        return "NEW_YORK"
    return "OFF_SESSION"


# ── Liquidity levels (BSL/SSL) on 1H ──────────────────────────
def find_liquidity_levels(df_1h: pd.DataFrame, lookback: int = 20) -> dict:
    """
    Finds the most recent BSL (buy side liquidity = swing high)
    and SSL (sell side liquidity = swing low) on 1H chart.
    A swing high = candle high higher than both neighbors.
    A swing low  = candle low lower than both neighbors.
    """
    highs = df_1h["High"].values
    lows  = df_1h["Low"].values
    recent = slice(-lookback, None)

    bsl_level = None  # buy side liquidity = recent swing high
    ssl_level = None  # sell side liquidity = recent swing low
    bsl_idx   = None
    ssl_idx   = None

    data_highs = highs[recent]
    data_lows  = lows[recent]

    for i in range(1, len(data_highs) - 1):
        if data_highs[i] > data_highs[i-1] and data_highs[i] > data_highs[i+1]:
            if bsl_level is None or data_highs[i] > bsl_level:
                bsl_level = data_highs[i]
                bsl_idx   = i

    for i in range(1, len(data_lows) - 1):
        if data_lows[i] < data_lows[i-1] and data_lows[i] < data_lows[i+1]:
            if ssl_level is None or data_lows[i] < ssl_level:
                ssl_level = data_lows[i]
                ssl_idx   = i

    return {
        "bsl": round(bsl_level, 2) if bsl_level else None,
        "ssl": round(ssl_level, 2) if ssl_level else None,
        "bsl_idx": bsl_idx,
        "ssl_idx": ssl_idx,
    }


# ── Previous liquidity (for TP target) ────────────────────────
def find_previous_liquidity(df_1h: pd.DataFrame, direction: str, lookback: int = 50) -> float:
    """
    For SHORT: find previous SSL (swing low) as TP target.
    For LONG:  find previous BSL (swing high) as TP target.
    """
    highs = df_1h["High"].values[-lookback:]
    lows  = df_1h["Low"].values[-lookback:]

    if direction == "SHORT":
        # TP = previous swing low
        candidates = []
        for i in range(1, len(lows) - 1):
            if lows[i] < lows[i-1] and lows[i] < lows[i+1]:
                candidates.append(lows[i])
        return round(min(candidates), 2) if candidates else None
    else:
        # TP = previous swing high
        candidates = []
        for i in range(1, len(highs) - 1):
            if highs[i] > highs[i-1] and highs[i] > highs[i+1]:
                candidates.append(highs[i])
        return round(max(candidates), 2) if candidates else None


# ── Liquidity sweep detection on 5min ─────────────────────────
def detect_sweep(df_5m: pd.DataFrame, bsl: float, ssl: float) -> dict:
    """
    Detects a liquidity sweep on the last CLOSED 5min candle.
    BSL sweep: wick above BSL but candle CLOSES BELOW BSL (rejection)
    SSL sweep: wick below SSL but candle CLOSES ABOVE SSL (rejection)
    Always uses the last fully closed candle (index -2), not the forming one.
    """
    if len(df_5m) < 3:
        return {"sweep": None}

    candle = df_5m.iloc[-2]  # last CLOSED candle
    c_open  = float(candle["Open"])
    c_high  = float(candle["High"])
    c_low   = float(candle["Low"])
    c_close = float(candle["Close"])

    # BSL sweep: wick above BSL, close back below BSL
    if bsl and c_high > bsl and c_close < bsl:
        return {
            "sweep": "BSL",
            "swept_level": round(bsl, 2),
            "sweep_high": round(c_high, 2),
            "candle_close": round(c_close, 2),
            "direction": "SHORT",  # sweep of highs = expect SHORT
        }

    # SSL sweep: wick below SSL, close back above SSL
    if ssl and c_low < ssl and c_close > ssl:
        return {
            "sweep": "SSL",
            "swept_level": round(ssl, 2),
            "sweep_low": round(c_low, 2),
            "candle_close": round(c_close, 2),
            "direction": "LONG",  # sweep of lows = expect LONG
        }

    return {"sweep": None}


# ── Market Structure Shift (MSS) on 5min ──────────────────────
def detect_mss(df_5m: pd.DataFrame, direction: str, lookback: int = 10) -> bool:
    """
    After a sweep, confirms MSS (Market Structure Shift):
    SHORT: price breaks below the most recent 5min swing low
    LONG:  price breaks above the most recent 5min swing high
    Uses last 10 closed candles for structure reference.
    """
    if len(df_5m) < lookback + 2:
        return False

    recent = df_5m.iloc[-(lookback+2):-1]  # closed candles only
    current_close = float(df_5m.iloc[-2]["Close"])

    if direction == "SHORT":
        recent_lows = recent["Low"].values
        struct_low = min(recent_lows)
        return current_close < struct_low

    else:  # LONG
        recent_highs = recent["High"].values
        struct_high = max(recent_highs)
        return current_close > struct_high


# ── Fair Value Gap (FVG) detection on 5min ────────────────────
def find_fvg(df_5m: pd.DataFrame, direction: str, lookback: int = 5) -> dict:
    """
    Finds the most recent FVG (3-candle imbalance) in the sweep area.
    SHORT FVG: candle[i].low > candle[i+2].high (gap between candle 1 and 3)
    LONG FVG:  candle[i].high < candle[i+2].low
    Looks in the last 'lookback' closed candles.
    """
    closed = df_5m.iloc[-(lookback+3):-1]

    fvg_high = None
    fvg_low  = None

    for i in range(len(closed) - 2):
        c1 = closed.iloc[i]
        c3 = closed.iloc[i + 2]

        if direction == "SHORT":
            # Bearish FVG: gap between c1 low and c3 high
            if float(c1["Low"]) > float(c3["High"]):
                fvg_high = float(c1["Low"])
                fvg_low  = float(c3["High"])

        else:  # LONG
            # Bullish FVG: gap between c1 high and c3 low
            if float(c1["High"]) < float(c3["Low"]):
                fvg_high = float(c3["Low"])
                fvg_low  = float(c1["High"])

    if fvg_high and fvg_low:
        return {
            "fvg_found": True,
            "fvg_high": round(fvg_high, 2),
            "fvg_low":  round(fvg_low, 2),
            "fvg_mid":  round((fvg_high + fvg_low) / 2, 2),
        }
    return {"fvg_found": False}


# ── Price in FVG check ─────────────────────────────────────────
def price_in_fvg(current_price: float, fvg: dict) -> bool:
    if not fvg.get("fvg_found"):
        return False
    return fvg["fvg_low"] <= current_price <= fvg["fvg_high"]


# ── R:R filter ────────────────────────────────────────────────
def check_rr(entry: float, sl: float, tp: float, min_rr: float = 1.5) -> tuple:
    """
    Returns (passes, actual_rr).
    Only allows trade if TP gives at least min_rr reward.
    """
    if tp is None or sl is None:
        return False, 0
    risk   = abs(entry - sl)
    reward = abs(entry - tp)
    if risk == 0:
        return False, 0
    rr = reward / risk
    return rr >= min_rr, round(rr, 2)


# ── Main signal generator ──────────────────────────────────────
class SMCAgent:
    """
    Agent 3 — SMC/ICT strategy.
    Receives 1H and 5min dataframes, returns trade signal.
    """
    name = "SMC_AGENT"

    def get_signal(self, df_1h: pd.DataFrame, df_5m: pd.DataFrame) -> dict:
        """
        Returns signal dict:
        {
          "signal": "LONG" | "SHORT" | "NONE",
          "entry": float,
          "sl": float,
          "tp": float,
          "rr": float,
          "reason": str,
          "confluence": list of confirmed conditions
        }
        """
        result = {"signal": "NONE", "entry": None, "sl": None, "tp": None, "rr": 0, "reason": "", "confluence": []}

        # Step 1: Session filter
        if not is_valid_session():
            result["reason"] = f"Off session ({get_session_name()}) — only London and NY"
            return result

        result["confluence"].append(f"Session: {get_session_name()}")

        # Step 2: Find liquidity levels on 1H
        levels = find_liquidity_levels(df_1h)
        if not levels["bsl"] and not levels["ssl"]:
            result["reason"] = "No clear liquidity levels found on 1H"
            return result

        result["confluence"].append(f"BSL={levels['bsl']} SSL={levels['ssl']}")

        # Step 3: Detect sweep on last closed 5min candle
        sweep = detect_sweep(df_5m, levels["bsl"], levels["ssl"])
        if not sweep["sweep"]:
            result["reason"] = "No liquidity sweep detected on 5min"
            return result

        direction = sweep["direction"]
        swept_level = sweep["swept_level"]
        result["confluence"].append(f"Sweep: {sweep['sweep']} at {swept_level}")

        # Step 4: Confirm MSS
        mss = detect_mss(df_5m, direction)
        if not mss:
            result["reason"] = f"No MSS confirmed after {sweep['sweep']} sweep"
            return result

        result["confluence"].append("MSS confirmed")

        # Step 5: Find FVG
        fvg = find_fvg(df_5m, direction)
        if not fvg["fvg_found"]:
            result["reason"] = "No FVG found in sweep area"
            return result

        result["confluence"].append(f"FVG: {fvg['fvg_low']}-{fvg['fvg_high']}")

        # Step 6: Check if current price is in FVG
        current_price = float(df_5m.iloc[-1]["Close"])
        if not price_in_fvg(current_price, fvg):
            result["reason"] = f"Price ${current_price:.2f} not yet in FVG ({fvg['fvg_low']}-{fvg['fvg_high']})"
            return result

        result["confluence"].append(f"Price in FVG at ${current_price:.2f}")

        # Step 7: Calculate SL (1R = distance from entry to swept level)
        entry = current_price
        if direction == "SHORT":
            sl = swept_level + (swept_level - entry) * 0  # 1R above swept high
            sl = sweep.get("sweep_high", swept_level) + 0.5  # just above wick
        else:
            sl = sweep.get("sweep_low", swept_level) - 0.5  # just below wick

        # Step 8: Find TP (previous opposite liquidity)
        tp = find_previous_liquidity(df_1h, direction)
        if not tp:
            result["reason"] = "No previous liquidity level found for TP"
            return result

        result["confluence"].append(f"TP target: {tp}")

        # Step 9: R:R filter (minimum 1.5R)
        passes_rr, rr = check_rr(entry, sl, tp)
        if not passes_rr:
            result["reason"] = f"R:R too low ({rr:.2f}R) — minimum 1.5R required, skipping trade"
            return result

        result["confluence"].append(f"R:R: {rr}R — passes minimum 1.5R filter")

        # All conditions met — return signal
        result["signal"]  = direction
        result["entry"]   = round(entry, 2)
        result["sl"]      = round(sl, 2)
        result["tp"]      = round(tp, 2)
        result["rr"]      = rr
        result["reason"]  = f"Full SMC confluence: {len(result['confluence'])} conditions met"

        return result
