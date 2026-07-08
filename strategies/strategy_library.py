"""
Strategy Library — All 28 XAUUSD Strategies
Each strategy has:
- get_signal(df_1h, df_5m, df_4h, df_daily) → signal dict
- ideal_conditions → what market conditions suit this strategy
- self-evolving win tracking per condition
"""

import pandas as pd
import numpy as np
from datetime import datetime, timezone
from database import load_memory, save_memory


def get_atr(df, period=14):
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]
    tr = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
    return float(tr.ewm(span=period, adjust=False).mean().iloc[-1])


def get_session():
    hour = datetime.now(timezone.utc).hour
    if 0  <= hour < 7:  return "ASIAN"
    if 7  <= hour < 12: return "LONDON"
    if 12 <= hour < 17: return "NEW_YORK"
    return "OFF"


def is_session(*sessions):
    return get_session() in sessions


# ── Refinement 1: Confirmation Candle ───────────────────────────
def has_confirmation_candle(df_5m: pd.DataFrame, direction: str) -> bool:
    """
    Checks if the last CLOSED 5min candle confirms the trade direction.
    LONG confirmation: candle closed bullish (close > open) with body > 40% of range
    SHORT confirmation: candle closed bearish (close < open) with body > 40% of range
    Never enters on the forming candle — always uses index -2 (last closed).
    """
    if len(df_5m) < 3:
        return False
    candle = df_5m.iloc[-2]  # last fully closed candle
    o = float(candle["Open"])
    h = float(candle["High"])
    l = float(candle["Low"])
    c = float(candle["Close"])
    candle_range = h - l
    if candle_range == 0:
        return False
    body = abs(c - o)
    body_pct = body / candle_range
    if body_pct < 0.40:
        return False  # indecision candle — not a confirmation
    if direction == "LONG":
        return c > o  # bullish close
    else:
        return c < o  # bearish close


# ── Refinement 2: Displacement Candle Detection ─────────────────
def has_displacement_candle(df_5m: pd.DataFrame, direction: str, lookback: int = 5) -> bool:
    """
    Detects a displacement candle — a strong, impulsive move candle that
    shows institutional participation. ICT requires this to confirm a real move.
    Criteria:
    - Body is at least 1.5x the average body of last 10 candles
    - Candle closed in the trade direction
    - Minimal wicks (body > 60% of range)
    """
    if len(df_5m) < lookback + 5:
        return False
    recent = df_5m.iloc[-(lookback+5):-1]
    avg_body = float((recent["Close"] - recent["Open"]).abs().mean())
    if avg_body == 0:
        return False
    for i in range(-lookback, -1):
        candle = df_5m.iloc[i]
        o = float(candle["Open"])
        h = float(candle["High"])
        l = float(candle["Low"])
        c = float(candle["Close"])
        body = abs(c - o)
        rng  = h - l
        if rng == 0:
            continue
        body_pct = body / rng
        is_displacement = (
            body > avg_body * 1.5 and
            body_pct > 0.60
        )
        if is_displacement:
            if direction == "LONG" and c > o:
                return True
            if direction == "SHORT" and c < o:
                return True
    return False


# ── Refinement 3: HTF Bias Alignment Check ──────────────────────
def check_htf_bias(df_1h: pd.DataFrame, df_4h: pd.DataFrame, direction: str) -> dict:
    """
    Checks if 1H and 4H timeframes agree with the trade direction.
    Returns {"aligned": bool, "score": int, "reason": str}
    Score: 2 = both agree, 1 = one agrees, 0 = both conflict
    """
    score  = 0
    checks = []

    def get_bias(df):
        if df is None or len(df) < 20:
            return "NEUTRAL"
        closes = df["Close"].values
        ema20  = float(pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1])
        ema50  = float(pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1])
        price  = float(closes[-1])
        if price > ema20 > ema50:
            return "BULLISH"
        elif price < ema20 < ema50:
            return "BEARISH"
        return "NEUTRAL"

    bias_1h = get_bias(df_1h)
    bias_4h = get_bias(df_4h)

    if direction == "LONG":
        if bias_1h == "BULLISH":
            score += 1; checks.append("1H bullish")
        elif bias_1h == "BEARISH":
            checks.append("1H bearish — conflict")
        if bias_4h == "BULLISH":
            score += 1; checks.append("4H bullish")
        elif bias_4h == "BEARISH":
            checks.append("4H bearish — conflict")
    else:
        if bias_1h == "BEARISH":
            score += 1; checks.append("1H bearish")
        elif bias_1h == "BULLISH":
            checks.append("1H bullish — conflict")
        if bias_4h == "BEARISH":
            score += 1; checks.append("4H bearish")
        elif bias_4h == "BULLISH":
            checks.append("4H bullish — conflict")

    return {
        "aligned": score >= 1,  # at least one HTF agrees
        "score":   score,
        "reason":  " | ".join(checks) if checks else "No HTF data"
    }


# ── Minimum ATR Filter ───────────────────────────────────────────
def market_is_active(df_5m: pd.DataFrame, min_atr: float = 2.0) -> bool:
    """
    Returns False if market is too quiet to trade reliably.
    Gold minimum ATR of $2 filters out dead/weekend-adjacent sessions.
    """
    try:
        atr = get_atr(df_5m)
        return atr >= min_atr
    except Exception:
        return True  # fail open — don't block if check fails


# ── Strategy 1: SMC/ICT Sweep Entry ─────────────────────────────
class SMCICTStrategy:
    name = "SMC_ICT"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 15,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            from strategies.smc_agent import SMCAgent
            agent  = SMCAgent()
            result = agent.get_signal(df_1h, df_5m)
            if result["signal"] == "NONE":
                return result
            direction = result["signal"]
            if not has_confirmation_candle(df_5m, direction):
                return {"signal": "NONE", "reason": "No confirmation candle yet — waiting"}
            if not has_displacement_candle(df_5m, direction):
                return {"signal": "NONE", "reason": "No displacement candle — weak move"}
            htf = check_htf_bias(df_1h, df_4h, direction)
            if not htf["aligned"]:
                return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
            result["reason"] += f" | HTF: {htf['reason']}"
            return result
        except Exception as e:
            return {"signal": "NONE", "reason": f"SMC error: {e}"}


# ── Strategy 2: POC Mean Reversion ──────────────────────────────
class POCMeanReversionStrategy:
    name = "POC_REVERSION"
    ideal_conditions = {
        "regime":  ["RANGING", "CHOPPY"],
        "session": ["LONDON", "NEW_YORK", "ASIAN"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            closes = df_5m["Close"].values
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            poc    = float(pd.Series(closes[-20:]).mode().iloc[0])
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            if price < poc - atr * 0.3:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price, "sl": price - atr*1.5,
                        "tp": poc + atr*0.5, "rr": 1.8, "reason": "Price below POC — reversion LONG"}
            elif price > poc + atr * 0.3:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price, "sl": price + atr*1.5,
                        "tp": poc - atr*0.5, "rr": 1.8, "reason": "Price above POC — reversion SHORT"}
            return {"signal": "NONE", "reason": "Price at POC — no edge"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"POC error: {e}"}


# ── Strategy 3: London Killzone ──────────────────────────────────
class LondonKillzoneStrategy:
    name = "LONDON_KILLZONE"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON"):
            return {"signal": "NONE", "reason": "Not London session"}
        try:
            hour = datetime.now(timezone.utc).hour
            if hour < 7 or hour > 10:
                return {"signal": "NONE", "reason": "Outside London Killzone (07-10 UTC)"}
            closes = df_5m["Close"].values
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            price  = float(closes[-1])
            recent_high = float(max(highs[-12:]))
            recent_low  = float(min(lows[-12:]))
            atr = get_atr(df_5m)
            if price > recent_high - atr * 0.1:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price, "sl": price - atr*1.5,
                        "tp": price + atr*2.5, "rr": 1.67, "reason": "London Killzone breakout LONG"}
            elif price < recent_low + atr * 0.1:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price, "sl": price + atr*1.5,
                        "tp": price - atr*2.5, "rr": 1.67, "reason": "London Killzone breakout SHORT"}
            return {"signal": "NONE", "reason": "No killzone breakout"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"London KZ error: {e}"}


# ── Strategy 4: HTF Sweep+MSS+FVG ───────────────────────────────
class HTFSweepStrategy:
    name = "HTF_SWEEP"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 25,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            highs  = df_1h["High"].values
            lows   = df_1h["Low"].values
            closes = df_1h["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_1h)
            recent_high = float(max(highs[-20:]))
            recent_low  = float(min(lows[-20:]))
            ema50 = float(pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1])
            if price < ema50 and float(lows[-2]) < recent_low and float(closes[-2]) > recent_low:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price, "sl": float(lows[-2]) - atr*0.5,
                        "tp": recent_high, "rr": 2.0, "reason": "HTF SSL sweep + MSS LONG"}
            elif price > ema50 and float(highs[-2]) > recent_high and float(closes[-2]) < recent_high:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price, "sl": float(highs[-2]) + atr*0.5,
                        "tp": recent_low, "rr": 2.0, "reason": "HTF BSL sweep + MSS SHORT"}
            return {"signal": "NONE", "reason": "No HTF sweep detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"HTF error: {e}"}


# ── Strategy 5: Power of 3 (PO3) ────────────────────────────────
class PowerOf3Strategy:
    name = "POWER_OF_3"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 20,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            hour  = datetime.now(timezone.utc).hour
            closes = df_5m["Close"].values
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            asian_high = float(max(highs[-36:-12]))
            asian_low  = float(min(lows[-36:-12]))
            asian_mid  = (asian_high + asian_low) / 2
            if hour >= 7:
                if price < asian_low and float(closes[-1]) > asian_low:
                    if not has_confirmation_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "LONG")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "LONG", "entry": price, "sl": price - atr*1.5,
                            "tp": asian_high + atr, "rr": 2.0,
                            "reason": "PO3: Manipulation below Asian low → Distribution LONG"}
                elif price > asian_high and float(closes[-1]) < asian_high:
                    if not has_confirmation_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "SHORT")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "SHORT", "entry": price, "sl": price + atr*1.5,
                            "tp": asian_low - atr, "rr": 2.0,
                            "reason": "PO3: Manipulation above Asian high → Distribution SHORT"}
            return {"signal": "NONE", "reason": "PO3: No manipulation phase detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"PO3 error: {e}"}


# ── Strategy 6: Judas Swing ──────────────────────────────────────
class JudasSwingStrategy:
    name = "JUDAS_SWING"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            hour   = datetime.now(timezone.utc).hour
            minute = datetime.now(timezone.utc).minute
            if not ((hour == 7 and minute <= 30) or (hour == 13 and minute <= 30)):
                return {"signal": "NONE", "reason": "Judas Swing only valid in first 30min of session"}
            closes = df_5m["Close"].values
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            prev_high = float(max(highs[-6:-1]))
            prev_low  = float(min(lows[-6:-1]))
            if float(highs[-2]) > prev_high and float(closes[-2]) < prev_high:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price, "sl": float(highs[-2]) + atr*0.3,
                        "tp": prev_low - atr, "rr": 2.0,
                        "reason": "Judas Swing: False break above → real move SHORT"}
            elif float(lows[-2]) < prev_low and float(closes[-2]) > prev_low:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price, "sl": float(lows[-2]) - atr*0.3,
                        "tp": prev_high + atr, "rr": 2.0,
                        "reason": "Judas Swing: False break below → real move LONG"}
            return {"signal": "NONE", "reason": "No Judas Swing detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Judas error: {e}"}


# ── Strategy 7: OTE Fibonacci Entry ─────────────────────────────
class OTEFibonacciStrategy:
    name = "OTE_FIBONACCI"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 20,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_1h["Close"].values
            highs  = df_1h["High"].values
            lows   = df_1h["Low"].values
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_5m)
            swing_high = float(max(highs[-20:]))
            swing_low  = float(min(lows[-20:]))
            ote_high = swing_low + (swing_high - swing_low) * 0.79
            ote_low  = swing_low + (swing_high - swing_low) * 0.618
            ema50    = float(pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1])
            if float(closes[-1]) > ema50 and ote_low <= price <= ote_high:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price, "sl": swing_low - atr*0.5,
                        "tp": swing_high + atr, "rr": 2.0,
                        "reason": f"OTE LONG: price in 61.8-79% retracement zone"}
            elif float(closes[-1]) < ema50 and ote_low <= price <= ote_high:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price, "sl": swing_high + atr*0.5,
                        "tp": swing_low - atr, "rr": 2.0,
                        "reason": f"OTE SHORT: price in 61.8-79% retracement zone"}
            return {"signal": "NONE", "reason": f"Price not in OTE zone ({ote_low:.1f}-{ote_high:.1f})"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"OTE error: {e}"}


# ── Strategy 8: Order Block Retest ──────────────────────────────
class OrderBlockRetestStrategy:
    name = "ORDER_BLOCK_RETEST"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 20,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_1h["Close"].values
            opens  = df_1h["Open"].values
            highs  = df_1h["High"].values
            lows   = df_1h["Low"].values
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_1h)
            for i in range(len(closes)-3, max(0, len(closes)-15), -1):
                bearish = closes[i] < opens[i]
                bullish_after = closes[i+1] > highs[i]
                if bearish and bullish_after:
                    ob_high = highs[i]
                    ob_low  = lows[i]
                    if ob_low <= price <= ob_high:
                        if not has_confirmation_candle(df_5m, "LONG"):
                            return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                        if not has_displacement_candle(df_5m, "LONG"):
                            return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                        htf = check_htf_bias(df_1h, df_4h, "LONG")
                        if not htf["aligned"]:
                            return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                        return {"signal": "LONG", "entry": price,
                                "sl": ob_low - atr*0.3, "tp": price + atr*2.5,
                                "rr": 2.0, "reason": f"Bullish OB retest at {ob_low:.1f}-{ob_high:.1f}"}
                bullish = closes[i] > opens[i]
                bearish_after = closes[i+1] < lows[i]
                if bullish and bearish_after:
                    ob_high = highs[i]
                    ob_low  = lows[i]
                    if ob_low <= price <= ob_high:
                        if not has_confirmation_candle(df_5m, "SHORT"):
                            return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                        if not has_displacement_candle(df_5m, "SHORT"):
                            return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                        htf = check_htf_bias(df_1h, df_4h, "SHORT")
                        if not htf["aligned"]:
                            return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                        return {"signal": "SHORT", "entry": price,
                                "sl": ob_high + atr*0.3, "tp": price - atr*2.5,
                                "rr": 2.0, "reason": f"Bearish OB retest at {ob_low:.1f}-{ob_high:.1f}"}
            return {"signal": "NONE", "reason": "No order block retest found"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"OB error: {e}"}


# ── Strategy 9: Asian Range Breakout ────────────────────────────
class AsianRangeBreakoutStrategy:
    name = "ASIAN_RANGE_BREAKOUT"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON"):
            return {"signal": "NONE", "reason": "Asian breakout only trades at London open"}
        try:
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            asian_high = float(max(highs[-36:-6]))
            asian_low  = float(min(lows[-36:-6]))
            asian_range = asian_high - asian_low
            if asian_range < atr * 0.5:
                return {"signal": "NONE", "reason": "Asian range too narrow — no breakout edge"}
            if price > asian_high + atr * 0.1:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": asian_high - atr*0.3, "tp": price + asian_range * 1.5,
                        "rr": 2.0, "reason": f"Asian range breakout LONG above {asian_high:.1f}"}
            elif price < asian_low - atr * 0.1:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": asian_low + atr*0.3, "tp": price - asian_range * 1.5,
                        "rr": 2.0, "reason": f"Asian range breakout SHORT below {asian_low:.1f}"}
            return {"signal": "NONE", "reason": f"Price inside Asian range ({asian_low:.1f}-{asian_high:.1f})"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Asian RBO error: {e}"}


# ── Strategy 10: Silver Bullet (ICT 10-11am NY) ──────────────────
class SilverBulletStrategy:
    name = "SILVER_BULLET"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        hour   = datetime.now(timezone.utc).hour
        minute = datetime.now(timezone.utc).minute
        if not (10 <= hour < 11):
            return {"signal": "NONE", "reason": "Silver Bullet only 10:00-11:00 UTC"}
        try:
            closes = df_5m["Close"].values
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            for i in range(len(closes)-3, max(0,len(closes)-8), -1):
                c1h = highs[i]
                c1l = lows[i]
                c3h = highs[i+2]
                c3l = lows[i+2]
                if c1h < c3l:
                    fvg_low  = c1h
                    fvg_high = c3l
                    if fvg_low <= price <= fvg_high:
                        if not has_confirmation_candle(df_5m, "LONG"):
                            return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                        if not has_displacement_candle(df_5m, "LONG"):
                            return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                        htf = check_htf_bias(df_1h, df_4h, "LONG")
                        if not htf["aligned"]:
                            return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                        return {"signal": "LONG", "entry": price,
                                "sl": price - atr*1.5, "tp": price + atr*3,
                                "rr": 2.0, "reason": "Silver Bullet LONG FVG entry 10-11am"}
                elif c1l > c3h:
                    fvg_high = c1l
                    fvg_low  = c3h
                    if fvg_low <= price <= fvg_high:
                        if not has_confirmation_candle(df_5m, "SHORT"):
                            return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                        if not has_displacement_candle(df_5m, "SHORT"):
                            return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                        htf = check_htf_bias(df_1h, df_4h, "SHORT")
                        if not htf["aligned"]:
                            return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                        return {"signal": "SHORT", "entry": price,
                                "sl": price + atr*1.5, "tp": price - atr*3,
                                "rr": 2.0, "reason": "Silver Bullet SHORT FVG entry 10-11am"}
            return {"signal": "NONE", "reason": "No FVG in Silver Bullet window"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Silver Bullet error: {e}"}


# ── Strategy 11: VWAP Reversion ──────────────────────────────────
class VWAPReversionStrategy:
    name = "VWAP_REVERSION"
    ideal_conditions = {
        "regime":  ["RANGING", "CHOPPY"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            typical = (df_5m["High"] + df_5m["Low"] + df_5m["Close"]) / 3
            volume  = df_5m["Volume"] if "Volume" in df_5m.columns else pd.Series([1]*len(df_5m))
            vwap    = (typical * volume).cumsum() / volume.cumsum()
            price   = float(df_5m["Close"].iloc[-1])
            vwap_val= float(vwap.iloc[-1])
            atr     = get_atr(df_5m)
            dist    = (price - vwap_val) / atr
            if dist < -1.5:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": price - atr*1.0, "tp": vwap_val + atr*0.5,
                        "rr": 1.8, "reason": f"VWAP reversion LONG: price {dist:.1f} ATR below VWAP"}
            elif dist > 1.5:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": price + atr*1.0, "tp": vwap_val - atr*0.5,
                        "rr": 1.8, "reason": f"VWAP reversion SHORT: price {dist:.1f} ATR above VWAP"}
            return {"signal": "NONE", "reason": f"Price near VWAP ({dist:.1f} ATR) — no edge"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"VWAP error: {e}"}


# ── Strategy 12: Opening Range Breakout ──────────────────────────
class ORBStrategy:
    name = "OPENING_RANGE_BREAKOUT"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 15,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            hour = datetime.now(timezone.utc).hour
            if not (hour in [8, 9, 14, 15]):
                return {"signal": "NONE", "reason": "ORB trades 1-2hrs after session open only"}
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            orb_high = float(max(highs[-12:-1]))
            orb_low  = float(min(lows[-12:-1]))
            orb_range = orb_high - orb_low
            if orb_range < atr * 0.3:
                return {"signal": "NONE", "reason": "Opening range too narrow"}
            if price > orb_high + atr*0.1:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": orb_high - atr*0.2, "tp": price + orb_range*1.5,
                        "rr": 2.0, "reason": f"ORB breakout LONG above {orb_high:.1f}"}
            elif price < orb_low - atr*0.1:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": orb_low + atr*0.2, "tp": price - orb_range*1.5,
                        "rr": 2.0, "reason": f"ORB breakout SHORT below {orb_low:.1f}"}
            return {"signal": "NONE", "reason": "No ORB breakout"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"ORB error: {e}"}


# ── Strategy 13: London-NY Handoff ───────────────────────────────
class LondonNYHandoffStrategy:
    name = "LONDON_NY_HANDOFF"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["NEW_YORK"],
        "min_adx": 20,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        hour = datetime.now(timezone.utc).hour
        if hour != 12 and hour != 13:
            return {"signal": "NONE", "reason": "London-NY handoff only 12:00-13:00 UTC"}
        try:
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            london_high = float(max(highs[-24:-1]))
            london_low  = float(min(lows[-24:-1]))
            if float(highs[-2]) > london_high and float(closes[-2]) < london_high:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": float(highs[-2]) + atr*0.3,
                        "tp": london_low - atr*0.5, "rr": 2.0,
                        "reason": "London-NY handoff: BSL grab → SHORT into NY"}
            elif float(lows[-2]) < london_low and float(closes[-2]) > london_low:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": float(lows[-2]) - atr*0.3,
                        "tp": london_high + atr*0.5, "rr": 2.0,
                        "reason": "London-NY handoff: SSL grab → LONG into NY"}
            return {"signal": "NONE", "reason": "No London-NY handoff pattern"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Handoff error: {e}"}


# ── Strategy 14: News Fade ───────────────────────────────────────
class NewsFadeStrategy:
    name = "NEWS_FADE"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_5m["Close"].values
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            recent_range = float(highs[-3]) - float(lows[-3])
            if recent_range > atr * 2.5:
                spike_up = float(closes[-3]) > float(closes[-4])
                if spike_up and float(closes[-1]) < float(closes[-2]):
                    if not has_confirmation_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "SHORT")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "SHORT", "entry": price,
                            "sl": float(highs[-3]) + atr*0.3,
                            "tp": price - atr*2.5, "rr": 2.0,
                            "reason": f"News fade SHORT: spike up {recent_range:.1f} fading"}
                elif not spike_up and float(closes[-1]) > float(closes[-2]):
                    if not has_confirmation_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "LONG")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "LONG", "entry": price,
                            "sl": float(lows[-3]) - atr*0.3,
                            "tp": price + atr*2.5, "rr": 2.0,
                            "reason": f"News fade LONG: spike down {recent_range:.1f} fading"}
            return {"signal": "NONE", "reason": "No news spike to fade"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"News fade error: {e}"}


# ── Strategy 15: Institutional Order Flow ────────────────────────
class InstitutionalOrderFlowStrategy:
    name = "INSTITUTIONAL_ORDER_FLOW"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 25,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            if df_4h is None or len(df_4h) < 20:
                return {"signal": "NONE", "reason": "No 4H data for institutional analysis"}
            closes_4h = df_4h["Close"].values
            highs_4h  = df_4h["High"].values
            lows_4h   = df_4h["Low"].values
            opens_4h  = df_4h["Open"].values
            price     = float(df_5m["Close"].iloc[-1])
            atr       = get_atr(df_5m)
            for i in range(len(closes_4h)-2, max(0, len(closes_4h)-10), -1):
                candle_range = highs_4h[i] - lows_4h[i]
                avg_range    = float(pd.Series(highs_4h[:i] - lows_4h[:i]).mean())
                if candle_range > avg_range * 2:
                    if closes_4h[i] < opens_4h[i]:
                        ob_high = highs_4h[i]
                        ob_low  = lows_4h[i]
                        if ob_low <= price <= ob_high:
                            if not has_confirmation_candle(df_5m, "LONG"):
                                return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                            if not has_displacement_candle(df_5m, "LONG"):
                                return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                            htf = check_htf_bias(df_1h, df_4h, "LONG")
                            if not htf["aligned"]:
                                return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                            return {"signal": "LONG", "entry": price,
                                    "sl": ob_low - atr*0.5, "tp": price + atr*3,
                                    "rr": 2.5, "reason": f"Institutional 4H bullish OB retest"}
                    else:
                        ob_high = highs_4h[i]
                        ob_low  = lows_4h[i]
                        if ob_low <= price <= ob_high:
                            if not has_confirmation_candle(df_5m, "SHORT"):
                                return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                            if not has_displacement_candle(df_5m, "SHORT"):
                                return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                            htf = check_htf_bias(df_1h, df_4h, "SHORT")
                            if not htf["aligned"]:
                                return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                            return {"signal": "SHORT", "entry": price,
                                    "sl": ob_high + atr*0.5, "tp": price - atr*3,
                                    "rr": 2.5, "reason": f"Institutional 4H bearish OB retest"}
            return {"signal": "NONE", "reason": "No institutional order block nearby"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"IOF error: {e}"}


# ── Strategy 16: Premium/Discount OTE ───────────────────────────
class PremiumDiscountStrategy:
    name = "PREMIUM_DISCOUNT"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 20,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_1h["Close"].values
            highs  = df_1h["High"].values
            lows   = df_1h["Low"].values
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_5m)
            swing_high = float(max(highs[-20:]))
            swing_low  = float(min(lows[-20:]))
            rng        = swing_high - swing_low
            if rng == 0:
                return {"signal": "NONE", "reason": "No range to measure"}
            midpoint   = swing_low + rng * 0.5
            discount   = swing_low + rng * 0.382
            premium    = swing_low + rng * 0.618
            ema20      = float(pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1])
            if price <= discount and price > ema20:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": swing_low - atr*0.5, "tp": swing_high,
                        "rr": 2.0, "reason": f"Discount zone LONG at {price:.1f} (discount={discount:.1f})"}
            elif price >= premium and price < ema20:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": swing_high + atr*0.5, "tp": swing_low,
                        "rr": 2.0, "reason": f"Premium zone SHORT at {price:.1f} (premium={premium:.1f})"}
            return {"signal": "NONE", "reason": f"Price at midpoint — no premium/discount edge"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"PD error: {e}"}


# ── Strategy 17: Breaker Block ───────────────────────────────────
class BreakerBlockStrategy:
    name = "BREAKER_BLOCK"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 25,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_1h["Close"].values
            highs  = df_1h["High"].values
            lows   = df_1h["Low"].values
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_5m)
            for i in range(len(closes)-3, max(0, len(closes)-15), -1):
                if closes[i] > closes[i-1] and closes[i+1] < lows[i]:
                    breaker_high = highs[i]
                    breaker_low  = lows[i]
                    if breaker_low <= price <= breaker_high:
                        if not has_confirmation_candle(df_5m, "SHORT"):
                            return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                        if not has_displacement_candle(df_5m, "SHORT"):
                            return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                        htf = check_htf_bias(df_1h, df_4h, "SHORT")
                        if not htf["aligned"]:
                            return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                        return {"signal": "SHORT", "entry": price,
                                "sl": breaker_high + atr*0.3,
                                "tp": price - atr*3, "rr": 2.5,
                                "reason": f"Bearish breaker block retest {breaker_low:.1f}-{breaker_high:.1f}"}
                elif closes[i] < closes[i-1] and closes[i+1] > highs[i]:
                    breaker_high = highs[i]
                    breaker_low  = lows[i]
                    if breaker_low <= price <= breaker_high:
                        if not has_confirmation_candle(df_5m, "LONG"):
                            return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                        if not has_displacement_candle(df_5m, "LONG"):
                            return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                        htf = check_htf_bias(df_1h, df_4h, "LONG")
                        if not htf["aligned"]:
                            return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                        return {"signal": "LONG", "entry": price,
                                "sl": breaker_low - atr*0.3,
                                "tp": price + atr*3, "rr": 2.5,
                                "reason": f"Bullish breaker block retest {breaker_low:.1f}-{breaker_high:.1f}"}
            return {"signal": "NONE", "reason": "No breaker block retest"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Breaker error: {e}"}


# ── Strategy 18: FRVP High Volume Node ──────────────────────────
class FRVPStrategy:
    name = "FRVP_HVN"
    ideal_conditions = {
        "regime":  ["RANGING", "CHOPPY"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes  = df_5m["Close"].values[-50:]
            price   = float(closes[-1])
            atr     = get_atr(df_5m)
            buckets = {}
            bucket_size = atr * 0.5
            for c in closes:
                bucket = round(c / bucket_size) * bucket_size
                buckets[bucket] = buckets.get(bucket, 0) + 1
            hvn = max(buckets, key=buckets.get)
            dist = abs(price - hvn)
            if dist < atr * 0.3:
                if price > hvn:
                    if not has_confirmation_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "LONG")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "LONG", "entry": price,
                            "sl": hvn - atr*1.0, "tp": price + atr*2,
                            "rr": 1.8, "reason": f"FRVP HVN support at {hvn:.1f}"}
                else:
                    if not has_confirmation_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "SHORT")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "SHORT", "entry": price,
                            "sl": hvn + atr*1.0, "tp": price - atr*2,
                            "rr": 1.8, "reason": f"FRVP HVN resistance at {hvn:.1f}"}
            return {"signal": "NONE", "reason": f"Price not near HVN ({hvn:.1f})"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"FRVP error: {e}"}


# ── Strategy 19: SMA9/EMA30 Trend ───────────────────────────────
class SMATrendStrategy:
    name = "SMA_TREND"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 25,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_1h["Close"]
            sma9   = float(closes.rolling(9).mean().iloc[-1])
            ema30  = float(closes.ewm(span=30, adjust=False).mean().iloc[-1])
            prev_sma9  = float(closes.rolling(9).mean().iloc[-2])
            prev_ema30 = float(closes.ewm(span=30, adjust=False).mean().iloc[-2])
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_5m)
            if prev_sma9 < prev_ema30 and sma9 > ema30:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": price - atr*2, "tp": price + atr*4,
                        "rr": 2.0, "reason": "SMA9 crossed above EMA30 — LONG"}
            elif prev_sma9 > prev_ema30 and sma9 < ema30:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": price + atr*2, "tp": price - atr*4,
                        "rr": 2.0, "reason": "SMA9 crossed below EMA30 — SHORT"}
            return {"signal": "NONE", "reason": "No SMA/EMA crossover"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"SMA trend error: {e}"}


# ── Strategy 20: Trend Filter 200SMA+EMA50 ──────────────────────
class TrendFilterStrategy:
    name = "TREND_FILTER"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 25,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes = df_1h["Close"]
            if len(closes) < 200:
                return {"signal": "NONE", "reason": "Not enough data for 200SMA"}
            sma200 = float(closes.rolling(200).mean().iloc[-1])
            ema50  = float(closes.ewm(span=50, adjust=False).mean().iloc[-1])
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_5m)
            ema20  = float(closes.ewm(span=20, adjust=False).mean().iloc[-1])
            prev_ema20 = float(closes.ewm(span=20, adjust=False).mean().iloc[-2])
            if price > sma200 and price > ema50 and prev_ema20 < ema50 and ema20 > ema50:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": price - atr*2, "tp": price + atr*5,
                        "rr": 2.5, "reason": "Trend Filter: price above 200SMA+EMA50, EMA20 crossed up"}
            elif price < sma200 and price < ema50 and prev_ema20 > ema50 and ema20 < ema50:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": price + atr*2, "tp": price - atr*5,
                        "rr": 2.5, "reason": "Trend Filter: price below 200SMA+EMA50, EMA20 crossed down"}
            return {"signal": "NONE", "reason": "No trend filter signal"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Trend filter error: {e}"}


# ── Strategy 21: CISD (Change in State of Delivery) ─────────────
class CISDStrategy:
    name = "CISD"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 15,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            opens  = df_1h["Open"].values
            closes = df_1h["Close"].values
            price  = float(df_5m["Close"].iloc[-1])
            atr    = get_atr(df_5m)

            # Most recent 2-candle bearish/bullish leg — a close back through its
            # open marks a change in state of delivery (sellers/buyers lost control).
            bear_open = None
            for i in range(len(closes) - 2, max(0, len(closes) - 15), -1):
                if closes[i] < opens[i] and closes[i-1] < opens[i-1]:
                    bear_open = float(opens[i])
                    break
            bull_open = None
            for i in range(len(closes) - 2, max(0, len(closes) - 15), -1):
                if closes[i] > opens[i] and closes[i-1] > opens[i-1]:
                    bull_open = float(opens[i])
                    break

            if bear_open is not None and price > bear_open and float(closes[-2]) <= bear_open:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": price - atr*1.5, "tp": price + atr*3,
                        "rr": 2.0, "reason": f"CISD LONG: closed back above bearish leg open {bear_open:.1f}"}
            elif bull_open is not None and price < bull_open and float(closes[-2]) >= bull_open:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": price + atr*1.5, "tp": price - atr*3,
                        "rr": 2.0, "reason": f"CISD SHORT: closed back below bullish leg open {bull_open:.1f}"}
            return {"signal": "NONE", "reason": "No change in state of delivery detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"CISD error: {e}"}


# ── Strategy 22: Equal High/Equal Low Sweep ─────────────────────
class EqualHighLowSweepStrategy:
    name = "EQH_EQL_SWEEP"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            tol    = atr * 0.15

            recent_highs = highs[-30:-2]
            recent_lows  = lows[-30:-2]
            if len(recent_highs) == 0 or len(recent_lows) == 0:
                return {"signal": "NONE", "reason": "Not enough data for EQH/EQL"}
            eqh = float(max(recent_highs))
            eql = float(min(recent_lows))
            eqh_count = sum(1 for h in recent_highs if abs(h - eqh) <= tol)
            eql_count = sum(1 for l in recent_lows if abs(l - eql) <= tol)

            if eqh_count >= 2 and float(highs[-2]) > eqh and float(closes[-2]) < eqh:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": float(highs[-2]) + atr*0.3, "tp": price - atr*2.5,
                        "rr": 2.0, "reason": f"Equal highs swept at {eqh:.1f} — SHORT"}
            elif eql_count >= 2 and float(lows[-2]) < eql and float(closes[-2]) > eql:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": float(lows[-2]) - atr*0.3, "tp": price + atr*2.5,
                        "rr": 2.0, "reason": f"Equal lows swept at {eql:.1f} — LONG"}
            return {"signal": "NONE", "reason": "No equal high/low sweep detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"EQH/EQL error: {e}"}


# ── Strategy 23: Balanced Price Range (BPR) ──────────────────────
class BPRStrategy:
    name = "BPR"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 15,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)

            # A BPR forms where a bullish FVG and a bearish FVG overlap —
            # a sharp move followed by a fast reversal that leaves an
            # imbalance in both directions. Price re-entering it tends to
            # rebalance then continue in the higher-timeframe direction.
            bpr = None
            for i in range(len(closes) - 4, max(0, len(closes) - 20), -1):
                bull_gap = lows[i+1] > highs[i-1]
                if not bull_gap:
                    continue
                for j in range(i+1, min(len(closes)-1, i+4)):
                    bear_gap = highs[j+1] < lows[j-1]
                    if bear_gap:
                        overlap_low  = max(highs[i-1], highs[j+1])
                        overlap_high = min(lows[i+1], lows[j-1])
                        if overlap_low < overlap_high:
                            bpr = (float(overlap_low), float(overlap_high))
                            break
                if bpr:
                    break

            if not bpr:
                return {"signal": "NONE", "reason": "No balanced price range detected"}

            bpr_low, bpr_high = bpr
            if not (bpr_low <= price <= bpr_high):
                return {"signal": "NONE", "reason": f"Price outside BPR ({bpr_low:.1f}-{bpr_high:.1f})"}

            ema20 = float(pd.Series(df_1h["Close"].values).ewm(span=20, adjust=False).mean().iloc[-1])
            direction = "LONG" if price > ema20 else "SHORT"

            if direction == "LONG":
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": bpr_low - atr*0.5, "tp": price + atr*2.5,
                        "rr": 2.0, "reason": f"BPR rebalance LONG at {bpr_low:.1f}-{bpr_high:.1f}"}
            else:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": bpr_high + atr*0.5, "tp": price - atr*2.5,
                        "rr": 2.0, "reason": f"BPR rebalance SHORT at {bpr_low:.1f}-{bpr_high:.1f}"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"BPR error: {e}"}


# ── Strategy 24: US10Y Yield Correlation ─────────────────────────
class US10YCorrelationStrategy:
    name = "US10Y_CORRELATION"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        try:
            import yfinance as yf
            yields = yf.download("^TNX", period="5d", interval="1h", auto_adjust=True, progress=False)
            if isinstance(yields.columns, pd.MultiIndex):
                yields.columns = yields.columns.get_level_values(0)
            yields = yields.dropna()
            if len(yields) < 6:
                return {"signal": "NONE", "reason": "10Y yield data unavailable"}

            yclose = yields["Close"].values
            yield_change = (float(yclose[-1]) - float(yclose[-6])) / float(yclose[-6]) * 100

            price = float(df_5m["Close"].iloc[-1])
            atr   = get_atr(df_5m)

            # Gold moves inverse to real yields — falling yields cheapen the
            # opportunity cost of holding gold (bullish), rising yields raise it
            # (bearish).
            if yield_change < -0.5:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": price - atr*1.5, "tp": price + atr*3,
                        "rr": 2.0, "reason": f"10Y yields falling {yield_change:.2f}% — gold LONG"}
            elif yield_change > 0.5:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": price + atr*1.5, "tp": price - atr*3,
                        "rr": 2.0, "reason": f"10Y yields rising {yield_change:.2f}% — gold SHORT"}
            return {"signal": "NONE", "reason": f"10Y yield flat ({yield_change:.2f}%) — no correlation edge"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"US10Y error: {e}"}


# ── Strategy 25: COMEX Open Breakout ─────────────────────────────
class COMEXOpenStrategy:
    name = "COMEX_OPEN"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["NEW_YORK"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        hour   = datetime.now(timezone.utc).hour
        minute = datetime.now(timezone.utc).minute
        # COMEX gold futures pit session opens 8:20am NY = 13:20 UTC
        if not (hour == 13 and 20 <= minute <= 50):
            return {"signal": "NONE", "reason": "COMEX open window only 13:20-13:50 UTC"}
        try:
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            pre_open_high = float(max(highs[-8:-4]))
            pre_open_low  = float(min(lows[-8:-4]))
            if price > pre_open_high + atr*0.1:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": pre_open_high - atr*0.3, "tp": price + atr*2.5,
                        "rr": 2.0, "reason": f"COMEX open breakout LONG above {pre_open_high:.1f}"}
            elif price < pre_open_low - atr*0.1:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": pre_open_low + atr*0.3, "tp": price - atr*2.5,
                        "rr": 2.0, "reason": f"COMEX open breakout SHORT below {pre_open_low:.1f}"}
            return {"signal": "NONE", "reason": "No COMEX open breakout"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"COMEX open error: {e}"}


# ── Strategy 26: LVN Breakout ─────────────────────────────────────
class LVNBreakoutStrategy:
    name = "LVN_BREAKOUT"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 15,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        if not is_session("LONDON", "NEW_YORK"):
            return {"signal": "NONE", "reason": "Off session"}
        if not market_is_active(df_5m):
            return {"signal": "NONE", "reason": "Market too quiet — ATR below minimum"}
        try:
            closes  = df_5m["Close"].values[-50:]
            price   = float(closes[-1])
            atr     = get_atr(df_5m)
            bucket_size = atr * 0.5
            if bucket_size == 0:
                return {"signal": "NONE", "reason": "No range to bucket"}
            buckets = {}
            for c in closes:
                bucket = round(c / bucket_size) * bucket_size
                buckets[bucket] = buckets.get(bucket, 0) + 1
            # Low Volume Node — a price level barely traded. Little resting
            # liquidity there means a breakout through it tends to move fast
            # rather than stall like it would at a high volume node.
            lvn = min(buckets, key=buckets.get)
            dist = abs(price - lvn)
            if dist < atr * 0.3 and float(closes[-1]) != float(closes[-2]):
                direction = "LONG" if closes[-1] > closes[-2] else "SHORT"
                if direction == "LONG":
                    if not has_confirmation_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "LONG"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "LONG")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "LONG", "entry": price,
                            "sl": lvn - atr*1.0, "tp": price + atr*3,
                            "rr": 2.0, "reason": f"LVN breakout LONG through {lvn:.1f} — thin liquidity, fast continuation"}
                else:
                    if not has_confirmation_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                    if not has_displacement_candle(df_5m, "SHORT"):
                        return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                    htf = check_htf_bias(df_1h, df_4h, "SHORT")
                    if not htf["aligned"]:
                        return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                    return {"signal": "SHORT", "entry": price,
                            "sl": lvn + atr*1.0, "tp": price - atr*3,
                            "rr": 2.0, "reason": f"LVN breakout SHORT through {lvn:.1f} — thin liquidity, fast continuation"}
            return {"signal": "NONE", "reason": f"Price not breaking through LVN ({lvn:.1f})"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"LVN error: {e}"}


# ── Strategy 27: Stop Hunt Reversal ───────────────────────────────
class StopHuntReversalStrategy:
    name = "STOP_HUNT_REVERSAL"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING", "CHOPPY"],
        "session": ["LONDON", "NEW_YORK", "ASIAN"],
        "min_adx": 0,
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            highs  = df_5m["High"].values
            lows   = df_5m["Low"].values
            closes = df_5m["Close"].values
            opens  = df_5m["Open"].values
            price  = float(closes[-1])
            atr    = get_atr(df_5m)
            recent_high = float(max(highs[-20:-2]))
            recent_low  = float(min(lows[-20:-2]))

            wick_up   = float(highs[-2]) - max(float(opens[-2]), float(closes[-2]))
            wick_down = min(float(opens[-2]), float(closes[-2])) - float(lows[-2])

            if float(highs[-2]) > recent_high and wick_up > atr * 0.6 and float(closes[-2]) < recent_high:
                if not has_confirmation_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "SHORT"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "SHORT")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "SHORT", "entry": price,
                        "sl": float(highs[-2]) + atr*0.3, "tp": price - atr*2.5,
                        "rr": 2.0, "reason": f"Stop hunt above {recent_high:.1f} rejected — SHORT"}
            elif float(lows[-2]) < recent_low and wick_down > atr * 0.6 and float(closes[-2]) > recent_low:
                if not has_confirmation_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
                if not has_displacement_candle(df_5m, "LONG"):
                    return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}
                htf = check_htf_bias(df_1h, df_4h, "LONG")
                if not htf["aligned"]:
                    return {"signal": "NONE", "reason": f"HTF conflict: {htf['reason']}"}
                return {"signal": "LONG", "entry": price,
                        "sl": float(lows[-2]) - atr*0.3, "tp": price + atr*2.5,
                        "rr": 2.0, "reason": f"Stop hunt below {recent_low:.1f} rejected — LONG"}
            return {"signal": "NONE", "reason": "No stop hunt reversal detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Stop hunt error: {e}"}


# ── Strategy 28: Advanced Support & Resistance ────────────────────
class AdvancedSupportResistanceStrategy:
    name = "ADVANCED_SR"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 20,
    }

    ROUND_STEP = 25.0  # gold tends to respect $25 round-number levels

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if not is_session("LONDON", "NEW_YORK"):
                return {"signal": "NONE", "reason": "Advanced S/R only trades London/NY sessions"}

            if df_1h is None or len(df_1h) < 30 or df_5m is None or len(df_5m) < 25:
                return {"signal": "NONE", "reason": "Insufficient data for S/R analysis"}

            price = float(df_5m["Close"].iloc[-1])
            atr   = get_atr(df_5m)
            if atr == 0:
                return {"signal": "NONE", "reason": "Zero ATR — cannot size stop"}

            # Rejection candle: last CLOSED 5m candle. Distance-to-level and the
            # wick/close rejection pattern are both measured off THIS candle, not
            # the live price — by the time a displacement candle has followed the
            # rejection, price has already moved away from the level.
            c = df_5m.iloc[-2]
            o, h, l, cl = float(c["Open"]), float(c["High"]), float(c["Low"]), float(c["Close"])

            levels = self._find_levels(df_1h, df_4h, df_daily, cl)
            if not levels:
                return {"signal": "NONE", "reason": "No S/R levels identified"}

            # Nearest level within its (self-evolved) minimum approach distance
            candidate = None
            for lvl in levels:
                threshold = self._get_evolved_min_distance(lvl["type"])
                dist_pct = abs(cl - lvl["price"]) / cl
                if dist_pct <= threshold and (candidate is None or dist_pct < candidate["dist_pct"]):
                    candidate = {"price": lvl["price"], "type": lvl["type"], "dist_pct": dist_pct}

            if candidate is None:
                return {"signal": "NONE", "reason": "Price not within range of any key S/R level"}

            level_price = candidate["price"]
            level_type  = candidate["type"]

            # Rejection pattern: wicks beyond the level, closes back inside it.
            direction = None
            if l < level_price and cl > level_price:
                direction = "LONG"   # support held — wicked below, closed back above
            elif h > level_price and cl < level_price:
                direction = "SHORT"  # resistance held — wicked above, closed back below

            if direction is None:
                return {"signal": "NONE", "reason": f"No rejection candle at {level_type} ${level_price:.2f}"}

            # Volume spike confirmation at the rejection candle
            if "Volume" not in df_5m.columns or len(df_5m) < 21:
                return {"signal": "NONE", "reason": "No volume data — cannot confirm rejection"}
            volumes = df_5m["Volume"].values
            avg_vol = float(volumes[-21:-1].mean())
            rej_vol = float(volumes[-2])
            if avg_vol == 0 or rej_vol < avg_vol * 1.5:
                return {"signal": "NONE", "reason": f"Rejection volume {rej_vol:.0f} below 1.5x average ({avg_vol*1.5:.0f})"}

            # Strict HTF trend alignment — only LONG at support in an uptrend,
            # only SHORT at resistance in a downtrend; both 1H and 4H must agree.
            htf = check_htf_bias(df_1h, df_4h, direction)
            if htf["score"] < 2:
                return {"signal": "NONE", "reason": f"HTF trend not fully aligned for {direction}: {htf['reason']}"}

            if not has_confirmation_candle(df_5m, direction):
                return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
            if not has_displacement_candle(df_5m, direction):
                return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}

            sl = level_price - atr if direction == "LONG" else level_price + atr
            risk = abs(price - sl)
            if risk == 0:
                return {"signal": "NONE", "reason": "Zero risk distance — invalid setup"}

            next_level = self._next_opposite_level(levels, price, direction)
            tp = next_level["price"] if next_level else (price + risk * 1.5 if direction == "LONG" else price - risk * 1.5)
            rr = abs(tp - price) / risk
            if rr < 1.5:
                # Next level doesn't clear the minimum — extend to the 1.5R floor
                tp = price + risk * 1.5 if direction == "LONG" else price - risk * 1.5
                rr = 1.5

            return {
                "signal": direction, "entry": price, "sl": sl, "tp": tp, "rr": round(rr, 2),
                "reason": f"S/R rejection at {level_type} ${level_price:.2f} ({candidate['dist_pct']*100:.3f}% away) — {direction}",
                "level_type": level_type,
                "level_price": round(level_price, 2),
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"Advanced S/R error: {e}"}

    def _find_levels(self, df_1h, df_4h, df_daily, price) -> list:
        """Major S/R levels: swing highs/lows (1H + 4H), round numbers, and
        previous day's high/low."""
        levels = []

        def swings(df, window=3, lookback=100):
            found = []
            if df is None or len(df) < lookback:
                return found
            highs = df["High"].values[-lookback:]
            lows  = df["Low"].values[-lookback:]
            for i in range(window, len(highs) - window):
                seg_h = highs[i - window:i + window + 1]
                if highs[i] == max(seg_h):
                    found.append({"price": float(highs[i]), "type": "SWING_HIGH"})
                seg_l = lows[i - window:i + window + 1]
                if lows[i] == min(seg_l):
                    found.append({"price": float(lows[i]), "type": "SWING_LOW"})
            return found

        levels += swings(df_1h)
        levels += swings(df_4h)

        base = round(price / self.ROUND_STEP) * self.ROUND_STEP
        for mult in range(-3, 4):
            levels.append({"price": float(base + mult * self.ROUND_STEP), "type": "ROUND_NUMBER"})

        if df_daily is not None and len(df_daily) >= 2:
            levels.append({"price": float(df_daily["High"].iloc[-2]), "type": "PREV_DAY_HIGH"})
            levels.append({"price": float(df_daily["Low"].iloc[-2]),  "type": "PREV_DAY_LOW"})

        # De-duplicate near-identical levels (within 0.05% of each other)
        deduped = []
        for lvl in sorted(levels, key=lambda x: x["price"]):
            if deduped and abs(lvl["price"] - deduped[-1]["price"]) / max(lvl["price"], 1) < 0.0005:
                continue
            deduped.append(lvl)
        return deduped

    def _next_opposite_level(self, levels, price, direction):
        if direction == "LONG":
            above = [lvl for lvl in levels if lvl["price"] > price]
            return min(above, key=lambda x: x["price"]) if above else None
        below = [lvl for lvl in levels if lvl["price"] < price]
        return max(below, key=lambda x: x["price"]) if below else None

    def _get_evolved_min_distance(self, level_type: str) -> float:
        try:
            memory = load_memory("advanced_sr_evolution", {})
            return float(memory.get(level_type, {}).get("min_distance_pct", 0.001))
        except Exception:
            return 0.001

    def record_outcome(self, level_type: str, dist_pct: float, outcome: str):
        """
        Self-evolution: tracks win rate per S/R level type (round numbers, swing
        highs, swing lows, previous day high/low) and adjusts that type's minimum
        approach-distance threshold based on which distances actually win.
        Call this when a trade taken through this strategy closes.
        """
        try:
            memory = load_memory("advanced_sr_evolution", {})
            entry = memory.get(level_type, {"min_distance_pct": 0.001, "samples": []})
            samples = entry.get("samples", [])
            samples.append({"dist_pct": dist_pct, "outcome": outcome,
                             "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]
            entry["samples"] = samples

            if len(samples) >= 20:
                threshold = entry["min_distance_pct"]
                tight = [s for s in samples if s["dist_pct"] <= threshold]
                loose = [s for s in samples if s["dist_pct"] > threshold]
                if len(tight) >= 8 and len(loose) >= 8:
                    tight_win = sum(1 for s in tight if s["outcome"] == "WIN") / len(tight)
                    loose_win = sum(1 for s in loose if s["outcome"] == "WIN") / len(loose)
                    old = entry["min_distance_pct"]
                    if tight_win > loose_win + 0.15:
                        entry["min_distance_pct"] = max(0.0003, round(entry["min_distance_pct"] - 0.0002, 5))
                    elif loose_win > tight_win + 0.15:
                        entry["min_distance_pct"] = min(0.003, round(entry["min_distance_pct"] + 0.0002, 5))
                    if entry["min_distance_pct"] != old:
                        print(f"  [AdvancedSR] Self-evolved {level_type} min distance: {old:.4%} -> {entry['min_distance_pct']:.4%}")

            memory[level_type] = entry
            save_memory("advanced_sr_evolution", memory)
        except Exception as e:
            print(f"  [AdvancedSR] Evolution error: {e}")

    def get_stats(self) -> dict:
        """Win rate per S/R level type, for dashboard/inspection."""
        try:
            memory = load_memory("advanced_sr_evolution", {})
            stats = {}
            for level_type, entry in memory.items():
                samples = entry.get("samples", [])
                completed = [s for s in samples if s.get("outcome")]
                wins = sum(1 for s in completed if s["outcome"] == "WIN")
                stats[level_type] = {
                    "trades":     len(completed),
                    "wins":       wins,
                    "win_rate":   round(wins / len(completed) * 100, 1) if completed else 0,
                    "min_distance_pct": entry.get("min_distance_pct", 0.001),
                }
            return stats
        except Exception as e:
            return {"error": str(e)}


# ── Strategy Registry ────────────────────────────────────────────
ALL_STRATEGIES = [
    SMCICTStrategy(),
    POCMeanReversionStrategy(),
    LondonKillzoneStrategy(),
    HTFSweepStrategy(),
    PowerOf3Strategy(),
    JudasSwingStrategy(),
    OTEFibonacciStrategy(),
    OrderBlockRetestStrategy(),
    AsianRangeBreakoutStrategy(),
    SilverBulletStrategy(),
    VWAPReversionStrategy(),
    ORBStrategy(),
    LondonNYHandoffStrategy(),
    NewsFadeStrategy(),
    InstitutionalOrderFlowStrategy(),
    PremiumDiscountStrategy(),
    BreakerBlockStrategy(),
    FRVPStrategy(),
    SMATrendStrategy(),
    TrendFilterStrategy(),
    CISDStrategy(),
    EqualHighLowSweepStrategy(),
    BPRStrategy(),
    US10YCorrelationStrategy(),
    COMEXOpenStrategy(),
    LVNBreakoutStrategy(),
    StopHuntReversalStrategy(),
    AdvancedSupportResistanceStrategy(),
]

STRATEGY_MAP = {s.name: s for s in ALL_STRATEGIES}
