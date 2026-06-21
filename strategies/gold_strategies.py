import numpy as np
import pandas as pd
from abc import ABC, abstractmethod

class Strategy(ABC):
    @property
    @abstractmethod
    def name(self): ...
    @property
    @abstractmethod
    def min_periods(self): ...
    @abstractmethod
    def generate_signals(self, df): ...

class GoldSMACrossover(Strategy):
    """
    SMA(9) crosses above EMA(30) = BUY
    SMA(9) crosses below EMA(30) = SELL
    Source: backtested on XAUUSD 4H, 69% win rate over 3 years
    tradingview.com/chart/XAUUSD/TODJOqlh (VasilyTrader, Feb 2026)
    Works best in trending gold markets.
    """
    name = "Gold_SMA9_EMA30_Crossover"
    min_periods = 31

    def generate_signals(self, df):
        sma9  = df["Close"].rolling(9).mean()
        ema30 = df["Close"].ewm(span=30, adjust=False).mean()
        signals = pd.Series(0, index=df.index)
        signals[(sma9 > ema30) & (sma9.shift(1) <= ema30.shift(1))] =  1
        signals[(sma9 < ema30) & (sma9.shift(1) >= ema30.shift(1))] = -1
        return signals

class GoldTrendFilter(Strategy):
    """
    Only buys gold when price is ABOVE the 200-day SMA (confirmed uptrend).
    Entry: price crosses above EMA(50).
    Exit: price crosses below EMA(50).
    Sits flat when gold is in a downtrend (below 200-day).
    Source: 200-day filter concept, quantifiedstrategies.com
    HONEST NOTE: gold has been above its 200-day since 2023.
    This strategy will be mostly active on recent data.
    """
    name = "Gold_TrendFilter_200SMA_EMA50"
    min_periods = 201

    def generate_signals(self, df):
        sma200 = df["Close"].rolling(200).mean()
        ema50  = df["Close"].ewm(span=50, adjust=False).mean()
        in_uptrend = df["Close"] > sma200
        signals = pd.Series(0, index=df.index)
        buy  = (df["Close"] > ema50) & (df["Close"].shift(1) <= ema50.shift(1)) & in_uptrend
        sell = (df["Close"] < ema50) & (df["Close"].shift(1) >= ema50.shift(1))
        signals[buy]  =  1
        signals[sell] = -1
        return signals

class GoldATRMomentum(Strategy):
    """
    ATR (Average True Range) Momentum strategy for gold.
    Buys when price breaks above a 20-day high with strong momentum.
    Uses ATR to set a trailing stop — exits when price drops more
    than 2x ATR from the recent high.

    ATR formula (Wilder, 1978):
      True Range = max(High-Low, |High-PrevClose|, |Low-PrevClose|)
      ATR(14)    = EMA of True Range over 14 periods

    Source: ATR trailing stop concept from tradingview.com (VasilyTrader)
    Source: ATR formula from Wilder 1978, confirmed investopedia.com/atr
    HONEST NOTE: ATR trailing stops catch big gold moves but exit
    slowly — expect to give back some profit on the way out.
    """
    name = "Gold_ATR_Momentum_20"
    min_periods = 34

    def _atr(self, df, period=14):
        high, low, close = df["High"], df["Low"], df["Close"]
        tr = pd.concat([
            high - low,
            (high - close.shift(1)).abs(),
            (low  - close.shift(1)).abs()
        ], axis=1).max(axis=1)
        return tr.ewm(span=period, adjust=False).mean()

    def generate_signals(self, df):
        atr     = self._atr(df)
        high20  = df["Close"].rolling(20).max()
        signals = pd.Series(0, index=df.index)
        in_position = False
        trail_stop  = 0.0
        sig_list    = []

        for i in range(len(df)):
            px = float(df["Close"].iloc[i])
            if not in_position:
                if i >= self.min_periods and px >= float(high20.iloc[i-1]):
                    in_position = True
                    trail_stop  = px - 2 * float(atr.iloc[i])
                    sig_list.append(1)
                else:
                    sig_list.append(0)
            else:
                new_stop = px - 2 * float(atr.iloc[i])
                if new_stop > trail_stop:
                    trail_stop = new_stop
                if px < trail_stop:
                    in_position = False
                    sig_list.append(-1)
                else:
                    sig_list.append(0)

        signals = pd.Series(sig_list, index=df.index)
        return signals

GOLD_STRATEGIES = [GoldSMACrossover(), GoldTrendFilter(), GoldATRMomentum()]
