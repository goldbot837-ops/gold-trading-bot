"""
strategies/htf_strategy.py
HTF Delivery + Liquidity Sweep + MSS + FVG + POC
H1 timeframe — D1 scoring bias filter.

FIXED: Sweep → MSS → FVG must be sequential, not simultaneous.
  1. Sweep detected on bar i
  2. MSS must occur within 5 bars after sweep
  3. FVG must exist within 3 bars of MSS
"""

import pandas as pd
import numpy as np
from abc import ABC, abstractmethod
import yfinance as yf

SWING_LB       = 5
DISP_MULT      = 1.5
FVG_MIN_PCT    = 0.0002
POC_RANGE      = 50
POC_BUFFER     = 0.002
BIAS_THRESHOLD = 5
MSS_WINDOW     = 5    # bars after sweep to find MSS
FVG_LOOKBACK   = 3    # bars around MSS to find FVG


class Strategy(ABC):
    @property
    @abstractmethod
    def name(self): ...
    @property
    @abstractmethod
    def min_periods(self): ...
    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series: ...


class HTFStrategy(Strategy):
    name = "HTF_H1_Sweep_MSS_FVG_POC"
    min_periods = SWING_LB * 3 + 10

    def _get_d1_bias(self) -> str:
        try:
            d1 = yf.download("GC=F", period="1y", interval="1d",
                             auto_adjust=True, progress=False)
            if isinstance(d1.columns, pd.MultiIndex):
                d1.columns = d1.columns.get_level_values(0)
            if len(d1) < 30:
                return "NEUTRAL"
            highs, lows = [], []
            for j in range(10, len(d1)):
                wh = d1["High"].iloc[j-5:j+1]
                wl = d1["Low"].iloc[j-5:j+1]
                if float(d1["High"].iloc[j]) == float(wh.max()):
                    highs.append(float(d1["High"].iloc[j]))
                if float(d1["Low"].iloc[j]) == float(wl.min()):
                    lows.append(float(d1["Low"].iloc[j]))
            if len(highs) < 5 or len(lows) < 5:
                return "NEUTRAL"
            last5h, last5l = highs[-5:], lows[-5:]
            lh = sum(1 for i in range(1,5) if last5h[i] < last5h[i-1])
            hh = sum(1 for i in range(1,5) if last5h[i] > last5h[i-1])
            ll = sum(1 for i in range(1,5) if last5l[i] < last5l[i-1])
            hl = sum(1 for i in range(1,5) if last5l[i] > last5l[i-1])
            print(f"  [HTF] HH:{hh} LH:{lh} HL:{hl} LL:{ll}")
            print(f"  [HTF] Bearish:{lh+ll}/8  Bullish:{hh+hl}/8")
            if lh + ll >= BIAS_THRESHOLD:
                return "BEARISH"
            if hh + hl >= BIAS_THRESHOLD:
                return "BULLISH"
        except Exception as e:
            print(f"[HTF] bias error: {e}")
        return "NEUTRAL"

    def _approximate_poc(self, df, i):
        sl   = df.iloc[max(0, i-POC_RANGE):i]
        typ  = (sl["High"] + sl["Low"] + sl["Close"]) / 3
        buck = (typ / 5).round() * 5
        return float(buck.mode().iloc[0]) if not buck.empty else float(df["Close"].iloc[i])

    def _near_poc(self, price, poc):
        return abs(price - poc) / poc < POC_BUFFER

    def _bearish_sweep(self, df, i):
        highs = []
        for j in range(max(0, i-SWING_LB*2), i):
            w = df["High"].iloc[max(0,j-SWING_LB):j+1]
            if float(df["High"].iloc[j]) == float(w.max()):
                highs.append(float(df["High"].iloc[j]))
        if not highs:
            return False, 0
        sh = max(highs)
        if float(df["High"].iloc[i]) > sh and float(df["Close"].iloc[i]) < sh:
            return True, sh
        return False, 0

    def _bullish_sweep(self, df, i):
        lows = []
        for j in range(max(0, i-SWING_LB*2), i):
            w = df["Low"].iloc[max(0,j-SWING_LB):j+1]
            if float(df["Low"].iloc[j]) == float(w.min()):
                lows.append(float(df["Low"].iloc[j]))
        if not lows:
            return False, 0
        sl = min(lows)
        if float(df["Low"].iloc[i]) < sl and float(df["Close"].iloc[i]) > sl:
            return True, sl
        return False, 0

    def _bearish_mss(self, df, i):
        if i < 2:
            return False
        last_sl   = float(df["Low"].iloc[i-SWING_LB:i].min())
        close     = float(df["Close"].iloc[i])
        if close >= last_sl:
            return False
        avg_body  = float(abs(df["Close"]-df["Open"]).iloc[i-10:i].mean())
        this_body = abs(float(df["Close"].iloc[i]) - float(df["Open"].iloc[i]))
        return this_body > avg_body * DISP_MULT and avg_body > 0

    def _bullish_mss(self, df, i):
        if i < 2:
            return False
        last_sh   = float(df["High"].iloc[i-SWING_LB:i].max())
        close     = float(df["Close"].iloc[i])
        if close <= last_sh:
            return False
        avg_body  = float(abs(df["Close"]-df["Open"]).iloc[i-10:i].mean())
        this_body = abs(float(df["Close"].iloc[i]) - float(df["Open"].iloc[i]))
        return this_body > avg_body * DISP_MULT and avg_body > 0

    def _has_bearish_fvg_nearby(self, df, i):
        for k in range(max(2, i-FVG_LOOKBACK), min(i+FVG_LOOKBACK+1, len(df))):
            fvg_high = float(df["Low"].iloc[k-2])
            fvg_low  = float(df["High"].iloc[k])
            if fvg_high > fvg_low:
                if (fvg_high - fvg_low) / fvg_high >= FVG_MIN_PCT:
                    return True
        return False

    def _has_bullish_fvg_nearby(self, df, i):
        for k in range(max(2, i-FVG_LOOKBACK), min(i+FVG_LOOKBACK+1, len(df))):
            fvg_low  = float(df["High"].iloc[k-2])
            fvg_high = float(df["Low"].iloc[k])
            if fvg_high > fvg_low:
                if (fvg_high - fvg_low) / fvg_low >= FVG_MIN_PCT:
                    return True
        return False

    def generate_signals(self, df):
        signals = pd.Series(0, index=df.index)
        bias    = self._get_d1_bias()
        print(f"  [HTF] D1 bias: {bias}")
        if bias == "NEUTRAL":
            print("  [HTF] Neutral — no trades.")
            return signals

        i = self.min_periods
        while i < len(df):
            price = float(df["Close"].iloc[i])
            poc   = self._approximate_poc(df, i)

            if bias == "BEARISH":
                swept, sh = self._bearish_sweep(df, i)
                if swept:
                    # Look for MSS within next MSS_WINDOW bars
                    for j in range(i+1, min(i+MSS_WINDOW+1, len(df))):
                        if self._bearish_mss(df, j):
                            # Look for FVG near MSS
                            if self._has_bearish_fvg_nearby(df, j):
                                if not self._near_poc(float(df["Close"].iloc[j]), poc):
                                    signals.iloc[j] = -1
                                    i = j + 1  # skip ahead
                                    break
            elif bias == "BULLISH":
                swept, sl = self._bullish_sweep(df, i)
                if swept:
                    for j in range(i+1, min(i+MSS_WINDOW+1, len(df))):
                        if self._bullish_mss(df, j):
                            if self._has_bullish_fvg_nearby(df, j):
                                if not self._near_poc(float(df["Close"].iloc[j]), poc):
                                    signals.iloc[j] = 1
                                    i = j + 1
                                    break
            i += 1

        return signals


if __name__ == "__main__":
    print("Testing HTF strategy (sequential logic)...")
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if df.empty:
        print("No data.")
        exit()
    print(f"H1 bars: {len(df)}  Last: ${float(df['Close'].iloc[-1]):,.2f}")
    strat   = HTFStrategy()
    signals = strat.generate_signals(df)
    buys    = signals[signals ==  1]
    sells   = signals[signals == -1]
    print(f"\nBUY signals : {len(buys)}")
    print(f"SELL signals: {len(sells)}")
    if not sells.empty:
        print("\nRecent SELL signals:")
        for idx in sells.index[-5:]:
            print(f"  {str(idx)[:16]}  ${float(df.loc[idx,'Close']):,.2f}")
    if not buys.empty:
        print("\nRecent BUY signals:")
        for idx in buys.index[-5:]:
            print(f"  {str(idx)[:16]}  ${float(df.loc[idx,'Close']):,.2f}")
