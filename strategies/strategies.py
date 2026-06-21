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

class RSIMeanReversion(Strategy):
    name = "RSI_MeanReversion_14"
    min_periods = 15

    def _compute_rsi(self, close, period=14):
        delta    = close.diff()
        gain     = delta.clip(lower=0)
        loss     = (-delta).clip(lower=0)
        avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
        rs  = avg_gain / avg_loss.replace(0, np.nan)
        return 100 - (100 / (1 + rs))

    def generate_signals(self, df):
        rsi = self._compute_rsi(df["Close"])
        signals = pd.Series(0, index=df.index)
        signals[(rsi > 30) & (rsi.shift(1) <= 30)] =  1
        signals[(rsi > 70) & (rsi.shift(1) <= 70)] = -1
        return signals

class SMACrossover(Strategy):
    name = "SMA_Crossover_20_50"
    min_periods = 51

    def generate_signals(self, df):
        fast = df["Close"].rolling(20).mean()
        slow = df["Close"].rolling(50).mean()
        signals = pd.Series(0, index=df.index)
        signals[(fast > slow) & (fast.shift(1) <= slow.shift(1))] =  1
        signals[(fast < slow) & (fast.shift(1) >= slow.shift(1))] = -1
        return signals

class BollingerBreakout(Strategy):
    name = "Bollinger_Breakout_20_2sd"
    min_periods = 20

    def generate_signals(self, df):
        sma   = df["Close"].rolling(20).mean()
        std   = df["Close"].rolling(20).std()
        upper = sma + 2 * std
        signals = pd.Series(0, index=df.index)
        signals[(df["Close"] > upper) & (df["Close"].shift(1) <= upper.shift(1))] =  1
        signals[(df["Close"] < sma)   & (df["Close"].shift(1) >= sma.shift(1))]   = -1
        return signals

ALL_STRATEGIES = [RSIMeanReversion(), SMACrossover(), BollingerBreakout()]
