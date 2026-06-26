"""
POC Mean Reversion Strategy for RANGING markets.

Entry: price touches POC
LONG:  entry at POC, TP at VAH, SL at POC - buffer
SHORT: entry at POC, TP at VAL, SL at POC + buffer

POC/VAH/VAL approximated from OHLCV — not true tick volume.
"""

import pandas as pd
import numpy as np
from abc import ABC, abstractmethod

POC_BUFFER   = 5.0    # $5 buffer below/above POC for stop loss
TOUCH_BUFFER = 0.002  # 0.2% — how close price must be to POC to trigger
LOOKBACK     = 50     # bars to calculate volume profile

class Strategy(ABC):
    @property
    @abstractmethod
    def name(self): ...
    @property
    @abstractmethod
    def min_periods(self): ...
    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series: ...

class POCStrategy(Strategy):
    name = "POC_MeanReversion"
    min_periods = LOOKBACK + 1

    def _calculate_levels(self, df: pd.DataFrame, i: int) -> dict:
        """
        Approximates POC, VAH, VAL from last LOOKBACK bars.
        Uses price × volume weighting to find most traded level.
        """
        sl = df.iloc[max(0, i - LOOKBACK):i]
        if len(sl) < 10:
            return None

        # Price buckets of $5 each
        bucket_size = 5.0
        typical = (sl["High"] + sl["Low"] + sl["Close"]) / 3
        volume  = sl["Volume"] if "Volume" in sl.columns else pd.Series(1, index=sl.index)

        price_min = float(typical.min())
        price_max = float(typical.max())

        buckets = {}
        for price, vol in zip(typical, volume):
            bucket = round(price / bucket_size) * bucket_size
            buckets[bucket] = buckets.get(bucket, 0) + float(vol)

        if not buckets:
            return None

        # POC = bucket with most volume
        poc = max(buckets, key=buckets.get)

        # VAH/VAL = 70% of total volume around POC
        total_vol  = sum(buckets.values())
        target_vol = total_vol * 0.70
        sorted_buckets = sorted(buckets.items(), key=lambda x: x[1], reverse=True)

        value_area = []
        cumvol = 0
        for price, vol in sorted_buckets:
            value_area.append(price)
            cumvol += vol
            if cumvol >= target_vol:
                break

        vah = max(value_area)
        val = min(value_area)

        return {"poc": poc, "vah": vah, "val": val}

    def _near_level(self, price: float, level: float) -> bool:
        return abs(price - level) / level < TOUCH_BUFFER

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index)

        for i in range(self.min_periods, len(df)):
            price = float(df["Close"].iloc[i])
            prev  = float(df["Close"].iloc[i-1])
            levels = self._calculate_levels(df, i)
            if not levels:
                continue

            poc = levels["poc"]
            vah = levels["vah"]
            val = levels["val"]

            # LONG: price touches POC from above (pulled back to value)
            if self._near_level(price, poc) and prev > poc:
                signals.iloc[i] = 1

            # SHORT: price touches POC from below (risen to value)
            elif self._near_level(price, poc) and prev < poc:
                signals.iloc[i] = -1

        return signals

    def get_levels(self, df: pd.DataFrame) -> dict:
        """Returns current POC/VAH/VAL for the latest bar."""
        return self._calculate_levels(df, len(df))


if __name__ == "__main__":
    import yfinance as yf
    print("Testing POC Mean Reversion strategy...")
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if df.empty:
        print("No data.")
        exit()

    print(f"H1 bars: {len(df)}  Last: ${float(df['Close'].iloc[-1]):,.2f}")

    strat  = POCStrategy()
    levels = strat.get_levels(df)
    if levels:
        print(f"\nCurrent levels:")
        print(f"  POC: ${levels['poc']:,.2f}")
        print(f"  VAH: ${levels['vah']:,.2f}")
        print(f"  VAL: ${levels['val']:,.2f}")

    signals = strat.generate_signals(df)
    buys    = signals[signals ==  1]
    sells   = signals[signals == -1]
    print(f"\nBUY signals : {len(buys)}")
    print(f"SELL signals: {len(sells)}")

    if not buys.empty:
        print("\nRecent BUY signals:")
        for idx in buys.index[-3:]:
            print(f"  {str(idx)[:16]}  ${float(df.loc[idx,'Close']):,.2f}")
    if not sells.empty:
        print("\nRecent SELL signals:")
        for idx in sells.index[-3:]:
            print(f"  {str(idx)[:16]}  ${float(df.loc[idx,'Close']):,.2f}")
