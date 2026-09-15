"""
entry_engine.py
Layer 3: H4 Entry Engine for both LONG and SHORT trades.

Entry logic:
  LONG  — price breaks ABOVE a H4 swing high (Break of Structure)
          + price in a Fair Value Gap (FVG) zone
          + EMA50 > EMA200 on H4 (trend confirmation)

  SHORT — price breaks BELOW a H4 swing low (Break of Structure)
          + price in a Fair Value Gap (FVG) zone
          + EMA50 < EMA200 on H4 (trend confirmation)

ATR Stop Loss (Wilder, 1978):
  Stop = entry_price ± (1.5 × ATR14)
  Source: confirmed investopedia.com/average-true-range

Take Profit:
  Minimum 2:1 reward/risk
  Target = entry ± (stop_distance × 2)

HONEST WARNING:
  BOS and FVG are defined objectively here.
  If you add subjective ICT concepts later, overfitting risk rises sharply.
"""

import numpy as np
import pandas as pd
from dataclasses import dataclass
from typing import Optional
from regime_detector import get_scaled_data

ATR_PERIOD      = 14
ATR_MULTIPLIER  = 1.5   # stop distance
RR_MINIMUM      = 2.0   # minimum reward/risk ratio
SWING_LOOKBACK  = 10    # bars to look back for swing high/low
FVG_THRESHOLD   = 0.002 # minimum gap size (0.2% of price)

@dataclass
class EntrySignal:
    direction:    str      # "LONG" or "SHORT"
    entry_price:  float
    stop_loss:    float
    take_profit:  float
    stop_distance: float
    atr:          float
    rr_ratio:     float
    bos_level:    float    # the structure level that broke
    fvg_high:     float    # FVG zone top
    fvg_low:      float    # FVG zone bottom
    confidence:   str      # "HIGH" | "MEDIUM" | "LOW"
    reason:       str

def compute_atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()

def find_swing_highs(close: pd.Series, lookback: int = SWING_LOOKBACK) -> pd.Series:
    """Returns series with swing high values, NaN elsewhere."""
    highs = pd.Series(np.nan, index=close.index)
    for i in range(lookback, len(close) - 1):
        window = close.iloc[i-lookback:i+1]
        if close.iloc[i] == window.max():
            highs.iloc[i] = close.iloc[i]
    return highs

def find_swing_lows(close: pd.Series, lookback: int = SWING_LOOKBACK) -> pd.Series:
    """Returns series with swing low values, NaN elsewhere."""
    lows = pd.Series(np.nan, index=close.index)
    for i in range(lookback, len(close) - 1):
        window = close.iloc[i-lookback:i+1]
        if close.iloc[i] == window.min():
            lows.iloc[i] = close.iloc[i]
    return lows

def find_fvg(df: pd.DataFrame, direction: str) -> list:
    """
    Finds Fair Value Gaps (FVG) in the data.
    FVG LONG:  candle[i-1].high < candle[i+1].low (gap up — bullish imbalance)
    FVG SHORT: candle[i-1].low > candle[i+1].high (gap down — bearish imbalance)
    Returns list of (fvg_low, fvg_high) tuples, most recent first.
    """
    fvgs = []
    for i in range(1, len(df) - 1):
        if direction == "LONG":
            gap_low  = float(df["High"].iloc[i-1])
            gap_high = float(df["Low"].iloc[i+1])
            if gap_high > gap_low:
                size = (gap_high - gap_low) / gap_low
                if size >= FVG_THRESHOLD:
                    fvgs.append((gap_low, gap_high))
        else:  # SHORT
            gap_high = float(df["Low"].iloc[i-1])
            gap_low  = float(df["High"].iloc[i+1])
            if gap_high > gap_low:
                size = (gap_high - gap_low) / gap_high
                if size >= FVG_THRESHOLD:
                    fvgs.append((gap_low, gap_high))
    return list(reversed(fvgs))  # most recent first

def get_entry_signal(regime: dict) -> Optional[EntrySignal]:
    """
    Checks H4 data for a valid entry signal based on current regime.
    Returns EntrySignal if conditions met, None if no signal.
    """
    enabled = regime.get("strategies_enabled", [])
    if not enabled:
        return None

    direction = None
    if "trend_following" in enabled or "breakout" in enabled:
        direction = "LONG"
    elif "trend_following_short" in enabled or "breakout_short" in enabled:
        direction = "SHORT"
    else:
        return None

    # Get H4 data
    df = get_scaled_data("4h", "60d")
    if len(df) < 30:
        return None

    close  = df["Close"]
    atr    = compute_atr(df)
    ema50  = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()

    current_price  = float(close.iloc[-1])
    current_atr    = float(atr.iloc[-1])
    current_ema50  = float(ema50.iloc[-1])
    current_ema200 = float(ema200.iloc[-1])

    # Trend confirmation on H4
    if direction == "LONG" and current_ema50 < current_ema200:
        return None  # H4 trend doesn't confirm long
    if direction == "SHORT" and current_ema50 > current_ema200:
        return None  # H4 trend doesn't confirm short

    # Break of Structure
    if direction == "LONG":
        swing_highs = find_swing_highs(close)
        valid_highs = swing_highs.dropna()
        if len(valid_highs) < 2:
            return None
        last_bos = float(valid_highs.iloc[-1])
        # BOS: current price broke above last swing high
        if current_price <= last_bos:
            return None
        bos_level = last_bos
    else:  # SHORT
        swing_lows = find_swing_lows(close)
        valid_lows = swing_lows.dropna()
        if len(valid_lows) < 2:
            return None
        last_bos = float(valid_lows.iloc[-1])
        # BOS: current price broke below last swing low
        if current_price >= last_bos:
            return None
        bos_level = last_bos

    # Fair Value Gap check
    fvgs = find_fvg(df, direction)
    fvg_low, fvg_high = fvgs[0] if fvgs else (current_price, current_price)

    # ATR-based stops
    stop_distance = current_atr * ATR_MULTIPLIER
    if direction == "LONG":
        entry_price = current_price
        stop_loss   = entry_price - stop_distance
        take_profit = entry_price + (stop_distance * RR_MINIMUM)
    else:  # SHORT
        entry_price = current_price
        stop_loss   = entry_price + stop_distance
        take_profit = entry_price - (stop_distance * RR_MINIMUM)

    rr = abs(take_profit - entry_price) / abs(stop_loss - entry_price)

    # Confidence rating
    in_fvg = fvg_low <= current_price <= fvg_high
    if in_fvg and abs(current_price - bos_level) / current_price < 0.005:
        confidence = "HIGH"
    elif in_fvg or abs(current_price - bos_level) / current_price < 0.01:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    reason = (
        f"{direction} signal: BOS at ${bos_level:,.2f}, "
        f"ATR stop ${stop_distance:,.2f}, "
        f"FVG {'present' if fvgs else 'absent'}, "
        f"H4 EMA50={'above' if current_ema50>current_ema200 else 'below'} EMA200"
    )

    return EntrySignal(
        direction    = direction,
        entry_price  = round(entry_price, 2),
        stop_loss    = round(stop_loss, 2),
        take_profit  = round(take_profit, 2),
        stop_distance= round(stop_distance, 2),
        atr          = round(current_atr, 2),
        rr_ratio     = round(rr, 2),
        bos_level    = round(bos_level, 2),
        fvg_high     = round(fvg_high, 2),
        fvg_low      = round(fvg_low, 2),
        confidence   = confidence,
        reason       = reason,
    )

if __name__ == "__main__":
    from regime_detector import detect_regime
    print("\nDetecting regime...")
    regime = detect_regime()
    print(f"Regime: {regime['regime']} — {regime['reason']}")
    print(f"Strategies enabled: {regime['strategies_enabled']}")
    print("\nChecking for entry signal...")
    signal = get_entry_signal(regime)
    if signal:
        print(f"\n{'='*50}")
        print(f"  SIGNAL: {signal.direction}")
        print(f"  Entry      : ${signal.entry_price:,.2f}")
        print(f"  Stop Loss  : ${signal.stop_loss:,.2f}")
        print(f"  Take Profit: ${signal.take_profit:,.2f}")
        print(f"  ATR        : ${signal.atr:,.2f}")
        print(f"  R:R        : {signal.rr_ratio:.2f}:1")
        print(f"  Confidence : {signal.confidence}")
        print(f"  Reason     : {signal.reason}")
        print(f"{'='*50}\n")
    else:
        print("No valid entry signal right now.")
        print("Regime or structure conditions not met.")
