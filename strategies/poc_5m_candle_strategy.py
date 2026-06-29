"""
POC 5min Candle Strategy — No TradingView needed.

Runs every 5 minutes. Fetches latest 5min XAUUSD candles,
calculates POC using 10-bucket price distribution,
fires BUY if last closed candle closed above POC,
fires SELL if last closed candle closed below POC.

Same logic as the TradingView Pine Script version.
"""

import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime
from abc import ABC, abstractmethod

LOOKBACK      = 20    # candles to calculate POC from
POSITION_SIZE = 0.02  # 2% per trade
ATR_SL_MULT   = 1.5
ATR_TP_MULT   = 2.5
GOLD_TICKER   = "GOLD"


def fetch_5m_data() -> pd.DataFrame:
    df = yf.download("GC=F", period="2d", interval="5m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    return df


def calculate_poc(df: pd.DataFrame, lookback: int = LOOKBACK) -> float | None:
    """
    Calculate POC using 10 price buckets over last N candles.
    Same algorithm as the Pine Script version.
    """
    if len(df) < lookback:
        return None

    sl = df.iloc[-lookback:]
    h  = float(sl["High"].max())
    l  = float(sl["Low"].min())

    if h == l:
        return (h + l) / 2

    step = (h - l) / 10
    buckets = []
    for i in range(10):
        mid = l + step * (i + 0.5)
        buckets.append(mid)

    counts = []
    for b in buckets:
        count = int(((sl["High"] >= b) & (sl["Low"] <= b)).sum())
        counts.append(count)

    max_count = max(counts)
    poc_idx   = counts.index(max_count)
    return buckets[poc_idx]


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


class POC5mCandleStrategy(Strategy):
    """
    5min candle POC crossover strategy.
    Signal on the CLOSED candle, trade on next candle open.
    """
    name        = "POC_5M_CANDLE"
    min_periods = LOOKBACK + 1

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index)

        for i in range(self.min_periods, len(df)):
            # Use candles UP TO but not including current (i-1 = last closed)
            window = df.iloc[max(0, i - LOOKBACK):i]
            poc    = calculate_poc(window, LOOKBACK)
            if poc is None:
                continue

            prev_close = float(df["Close"].iloc[i - 1])  # last closed candle
            prev_prev  = float(df["Close"].iloc[i - 2])  # candle before that

            # Candle closed above POC (crossover from below)
            if prev_close > poc and prev_prev <= poc:
                signals.iloc[i] = 1   # BUY on this candle open

            # Candle closed below POC (crossover from above)
            elif prev_close < poc and prev_prev >= poc:
                signals.iloc[i] = -1  # SELL on this candle open

        return signals

    def get_current_signal(self, df: pd.DataFrame) -> tuple[int, float, float]:
        """
        Returns (signal, current_price, poc) for the latest bar.
        signal: 1=BUY, -1=SELL, 0=HOLD
        """
        if len(df) < self.min_periods:
            return 0, 0.0, 0.0

        poc         = calculate_poc(df.iloc[-LOOKBACK:], LOOKBACK)
        if poc is None:
            return 0, 0.0, 0.0

        last_close  = float(df["Close"].iloc[-1])   # most recent closed candle
        prev_close  = float(df["Close"].iloc[-2])   # candle before that
        price       = float(df["Close"].iloc[-1])

        if last_close > poc and prev_close <= poc:
            return 1, price, poc
        elif last_close < poc and prev_close >= poc:
            return -1, price, poc
        return 0, price, poc

    def get_sl_tp(self, df: pd.DataFrame, price: float) -> tuple[float, float]:
        atr    = get_atr(df)
        sl_pct = (atr * ATR_SL_MULT) / price
        tp_pct = (atr * ATR_TP_MULT) / price
        return sl_pct, tp_pct


if __name__ == "__main__":
    print("Testing POC 5min Candle Strategy...")
    df = fetch_5m_data()
    if df.empty:
        print("No data.")
        exit()

    print(f"5min bars: {len(df)}  Last close: ${float(df['Close'].iloc[-1]):,.2f}")

    strat  = POC5mCandleStrategy()
    signal, price, poc = strat.get_current_signal(df)

    print(f"POC: ${poc:,.2f}")
    print(f"Signal: {'BUY' if signal==1 else 'SELL' if signal==-1 else 'HOLD'}")

    signals = strat.generate_signals(df)
    buys    = signals[signals ==  1]
    sells   = signals[signals == -1]
    print(f"BUY signals : {len(buys)}")
    print(f"SELL signals: {len(sells)}")
