"""
POC Single Candle Strategy

For every closed 5min candle:
- Calculate POC from THAT single candle only (adjusts with momentum)
- If candle closed ABOVE its own POC → BUY on next candle open
- If candle closed BELOW its own POC → SELL on next candle open
- Full candle must be closed including wicks before signal fires
- SL/TP determined by ATR (bot decides based on volatility)
"""

import numpy as np
import pandas as pd
from abc import ABC, abstractmethod

ATR_SL_MULT   = 1.5
ATR_TP_MULT   = 2.5
GOLD_TICKER   = "GOLD"


def calculate_single_candle_poc(open_: float, high: float, low: float, close: float) -> float:
    """
    Calculate POC of a single candle using 10 price buckets.
    Body gets 3x weight (price consolidated there).
    Wicks get 1x weight (price just passed through).
    POC = price level the candle spent most time at.
    """
    candle_range = high - low
    if candle_range == 0:
        return (high + low) / 2

    step = candle_range / 10
    body_high = max(open_, close)
    body_low  = min(open_, close)

    best_bucket = low + step * 0.5
    best_score  = 0

    for i in range(10):
        bucket_mid  = low + step * (i + 0.5)
        bucket_low  = low + step * i
        bucket_high = low + step * (i + 1)

        # Check overlap with body (3x weight)
        body_overlap = max(0, min(body_high, bucket_high) - max(body_low, bucket_low))
        # Check overlap with full candle (1x weight)
        full_overlap = max(0, min(high, bucket_high) - max(low, bucket_low))

        score = body_overlap * 3 + full_overlap * 1

        if score > best_score:
            best_score  = score
            best_bucket = bucket_mid

    return round(best_bucket, 2)


def get_atr(df: pd.DataFrame, period: int = 14) -> float:
    atr = (df["High"] - df["Low"]).rolling(period).mean().iloc[-1]
    return float(atr) if not np.isnan(atr) else 5.0


class Strategy(ABC):
    @property
    @abstractmethod
    def name(self): ...
    @property
    @abstractmethod
    def min_periods(self): ...
    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series: ...


class POCSingleCandleStrategy(Strategy):
    """
    Fires BUY/SELL based on whether each closed candle
    closed above or below its own POC.
    """
    name        = "POC_SINGLE_CANDLE"
    min_periods = 15  # need enough bars for ATR

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index)

        for i in range(self.min_periods, len(df)):
            # Use the PREVIOUS fully closed candle (i-1)
            prev = df.iloc[i - 1]
            poc  = calculate_single_candle_poc(
                float(prev["Open"]),
                float(prev["High"]),
                float(prev["Low"]),
                float(prev["Close"]),
            )
            close = float(prev["Close"])

            if close > poc:
                signals.iloc[i] = 1   # BUY on candle i open
            elif close < poc:
                signals.iloc[i] = -1  # SELL on candle i open

        return signals

    def get_current_signal(self, df: pd.DataFrame):
        """
        Returns (signal, price, poc) for current bar.
        Looks at the LAST FULLY CLOSED candle.
        signal: 1=BUY, -1=SELL, 0=HOLD
        """
        if len(df) < self.min_periods:
            return 0, 0.0, 0.0

        # Last closed candle = second to last row
        # (last row is the currently forming candle)
        last_closed = df.iloc[-2]
        poc = calculate_single_candle_poc(
            float(last_closed["Open"]),
            float(last_closed["High"]),
            float(last_closed["Low"]),
            float(last_closed["Close"]),
        )
        close = float(last_closed["Close"])
        price = float(df.iloc[-1]["Close"])  # current price for execution

        if close > poc:
            return 1, price, poc
        elif close < poc:
            return -1, price, poc
        return 0, price, poc

    def get_sl_tp(self, df: pd.DataFrame, price: float):
        """ATR-based SL/TP — bot decides based on volatility."""
        atr    = get_atr(df)
        sl_pct = (atr * ATR_SL_MULT) / price
        tp_pct = (atr * ATR_TP_MULT) / price
        return sl_pct, tp_pct
