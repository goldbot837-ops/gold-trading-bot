"""
POC 5min Candle Strategy — Real-time via Twelve Data.

Fetches live 5min XAUUSD candles from Twelve Data API.
Calculates POC using 10-bucket price distribution.
BUY if last closed candle crossed above POC.
SELL if last closed candle crossed below POC.
"""

import os
import requests
import pandas as pd
import numpy as np
from datetime import datetime
from abc import ABC, abstractmethod
from data_quality import validate_ohlc

LOOKBACK      = 20
POSITION_SIZE = 0.02
ATR_SL_MULT   = 1.5
ATR_TP_MULT   = 2.5
GOLD_TICKER   = "GOLD"


def fetch_5m_data() -> pd.DataFrame:
    """Fetch real-time 5min candles from Twelve Data."""
    api_key = os.environ.get("TWELVE_DATA_API_KEY", "")

    if api_key:
        try:
            url = "https://api.twelvedata.com/time_series"
            params = {
                "symbol":     "XAU/USD",
                "interval":   "5min",
                "outputsize": 100,
                "apikey":     api_key,
                "format":     "JSON",
            }
            resp = requests.get(url, params=params, timeout=10)
            data = resp.json()

            if "values" in data:
                df = pd.DataFrame(data["values"])
                df = df.rename(columns={"datetime": "timestamp"})
                df["timestamp"] = pd.to_datetime(df["timestamp"])
                df = df.set_index("timestamp").sort_index()
                for col in ["open", "high", "low", "close"]:
                    df[col] = pd.to_numeric(df[col])
                df["volume"] = 0.0
                df.columns = [c.capitalize() for c in df.columns]
                df = df.dropna()
                df, _ = validate_ohlc(df, "5m (Twelve Data)")
                print(f"  [POC_5M] Live data: {len(df)} bars from Twelve Data")
                return df
        except Exception as e:
            print(f"  [POC_5M] Twelve Data error: {e} — falling back to yfinance")

    # Fallback to yfinance
    import yfinance as yf
    df = yf.download("GC=F", period="2d", interval="5m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    df, _ = validate_ohlc(df, "5m (yfinance fallback)")
    print(f"  [POC_5M] Fallback data: {len(df)} bars from yfinance")
    return df


def calculate_poc(df: pd.DataFrame, lookback: int = LOOKBACK) -> float | None:
    if len(df) < lookback:
        return None

    sl = df.iloc[-lookback:]
    h  = float(sl["High"].max())
    l  = float(sl["Low"].min())

    if h == l:
        return (h + l) / 2

    step = (h - l) / 10
    buckets = [l + step * (i + 0.5) for i in range(10)]
    counts  = [int(((sl["High"] >= b) & (sl["Low"] <= b)).sum()) for b in buckets]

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
    name        = "POC_5M_CANDLE"
    min_periods = LOOKBACK + 1

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index)
        for i in range(self.min_periods, len(df)):
            window = df.iloc[max(0, i - LOOKBACK):i]
            poc    = calculate_poc(window, LOOKBACK)
            if poc is None:
                continue
            prev_close = float(df["Close"].iloc[i - 1])
            prev_prev  = float(df["Close"].iloc[i - 2])
            if prev_close > poc and prev_prev <= poc:
                signals.iloc[i] = 1
            elif prev_close < poc and prev_prev >= poc:
                signals.iloc[i] = -1
        return signals

    def get_current_signal(self, df: pd.DataFrame) -> tuple:
        if len(df) < self.min_periods:
            return 0, 0.0, 0.0
        poc        = calculate_poc(df.iloc[-LOOKBACK:], LOOKBACK)
        if poc is None:
            return 0, 0.0, 0.0
        last_close = float(df["Close"].iloc[-1])
        prev_close = float(df["Close"].iloc[-2])
        price      = float(df["Close"].iloc[-1])
        if last_close > poc and prev_close <= poc:
            return 1, price, poc
        elif last_close < poc and prev_close >= poc:
            return -1, price, poc
        return 0, price, poc

    def get_sl_tp(self, df: pd.DataFrame, price: float) -> tuple:
        atr    = get_atr(df)
        sl_pct = (atr * ATR_SL_MULT) / price
        tp_pct = (atr * ATR_TP_MULT) / price
        return sl_pct, tp_pct
