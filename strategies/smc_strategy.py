"""
strategies/smc_strategy.py

BOS Breakout Strategy — simplified SMC.
Full SMC (FVG + OB) reserved for H1 timeframe when data is available.

Signal logic:
  BUY  — close above highest high of last 10 bars (bullish BOS)
  SELL — close below lowest low of last 10 bars (bearish BOS)

HONEST NOTE: This is swing breakout, not full SMC.
Full SMC requires H1 data for FVG and OB to work correctly.
"""

import pandas as pd
import numpy as np
from abc import ABC, abstractmethod

SWING_LOOKBACK = 10

class Strategy(ABC):
    @property
    @abstractmethod
    def name(self): ...
    @property
    @abstractmethod
    def min_periods(self): ...
    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series: ...

class SMCStrategy(Strategy):
    name = "SMC_BOS_Breakout"
    min_periods = SWING_LOOKBACK + 1

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals   = pd.Series(0, index=df.index)
        swing_high = df["High"].rolling(SWING_LOOKBACK).max()
        swing_low  = df["Low"].rolling(SWING_LOOKBACK).min()

        for i in range(self.min_periods, len(df)):
            close     = float(df["Close"].iloc[i])
            prev_close= float(df["Close"].iloc[i-1])
            sh        = float(swing_high.iloc[i-1])
            sl        = float(swing_low.iloc[i-1])

            # Bullish BOS: close crosses above prior 10-bar high
            if close > sh and prev_close <= sh:
                signals.iloc[i] = 1

            # Bearish BOS: close crosses below prior 10-bar low
            elif close < sl and prev_close >= sl:
                signals.iloc[i] = -1

        return signals

if __name__ == "__main__":
    import yfinance as yf
    print("Testing BOS Breakout strategy...")
    df = yf.download("GLD", period="1y", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    for col in ["Open","High","Low","Close"]:
        df[col] = df[col] * 10.766

    strat   = SMCStrategy()
    signals = strat.generate_signals(df)
    buys    = signals[signals == 1]
    sells   = signals[signals == -1]

    print(f"  Bars        : {len(df)}")
    print(f"  BUY signals : {len(buys)}")
    print(f"  SELL signals: {len(sells)}")

    if not buys.empty:
        print(f"\n  Recent BUY signals:")
        for idx in buys.index[-3:]:
            print(f"    {idx.strftime('%Y-%m-%d')}  ${float(df.loc[idx,'Close']):,.2f}")

    if not sells.empty:
        print(f"\n  Recent SELL signals:")
        for idx in sells.index[-3:]:
            print(f"    {idx.strftime('%Y-%m-%d')}  ${float(df.loc[idx,'Close']):,.2f}")
