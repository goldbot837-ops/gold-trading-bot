"""
London Killzone Breakout + POC Confluence Strategy.

Logic:
  1. Calculate Asian session range (22:30 UTC prev day → 07:00 UTC today)
  2. During London killzone (07:00–10:30 UTC), wait for price to sweep
     one side of the Asian range (liquidity grab)
  3. Confirm POC is on the opposite side (price magnet)
  4. Enter on first H1 candle close back INSIDE the Asian range (MSS)
  5. Target: POC level | Stop: beyond the sweep wick
  6. Once one trade fires per day → lock out until next UTC midnight

One trade per day maximum. No trade if no sweep by 10:30 UTC.
Uses GC=F via yfinance — same data source as existing bot.
"""

import pandas as pd
import numpy as np
from abc import ABC, abstractmethod
from datetime import datetime, timezone

# Database persistence — same functions used by rest of bot
try:
    from database import save_memory, load_memory
    _DB_AVAILABLE = True
except Exception:
    _DB_AVAILABLE = False

# --- reuse the same abstract base used in poc_strategy.py ---
class Strategy(ABC):
    @property
    @abstractmethod
    def name(self): ...
    @property
    @abstractmethod
    def min_periods(self): ...
    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series: ...


# Killzone window in UTC hours
LONDON_START_UTC = 7    # 07:00 UTC  (12:30 IST)
LONDON_END_UTC   = 10   # 10:30 UTC  (16:00 IST)

# Asian session range in UTC hours
ASIAN_START_UTC  = 22   # 22:30 UTC prev day (04:00 IST)
ASIAN_END_UTC    = 7    # 07:00 UTC           (12:30 IST)

# Sweep must exceed Asian range by at least this much (avoid false sweeps)
SWEEP_BUFFER     = 0.0005   # 0.05% of price

# POC must be on the opposite side of sweep by at least this much
POC_SIDE_BUFFER  = 2.0      # $2 minimum distance

LOOKBACK_POC     = 200      # bars for POC calculation (50 H1 bars × 4 = 200 15m bars)


class LondonKillzoneStrategy(Strategy):
    """
    One high-quality trade per day during London open.
    Fires only when Asian range sweep + POC confluence aligns.
    Locks out after first trade each UTC day.
    """
    name = "London_Killzone_POC"
    min_periods = LOOKBACK_POC + 96   # 200 bars + 1 day of 15m bars (96 per day)

    def __init__(self):
        self._daily_fired = {}   # in-memory cache — DB is source of truth

    def _db_key(self, date_key: str) -> str:
        return f"london_lockout_{date_key}"

    def _is_london_killzone(self, ts) -> bool:
        """Check if timestamp is inside London killzone (UTC)."""
        try:
            hour = ts.hour
            return LONDON_START_UTC <= hour < LONDON_END_UTC
        except Exception:
            return False

    def _already_traded_today(self, ts) -> bool:
        """
        Check if we already fired a trade today (UTC date).
        Checks PostgreSQL first — survives Railway restarts.
        Falls back to in-memory cache if DB unavailable.
        """
        try:
            date_key = str(ts.date()) if hasattr(ts, 'date') else str(ts)[:10]
            # Check in-memory cache first (fast)
            if self._daily_fired.get(date_key, False):
                return True
            # Check PostgreSQL (survives restarts)
            if _DB_AVAILABLE:
                db_val = load_memory(self._db_key(date_key), False)
                if db_val:
                    self._daily_fired[date_key] = True  # warm cache
                    return True
            return False
        except Exception:
            return False

    def _mark_traded(self, ts):
        """
        Mark today as traded — saved to PostgreSQL so restarts
        don't reset the lockout mid-day.
        """
        try:
            date_key = str(ts.date()) if hasattr(ts, 'date') else str(ts)[:10]
            self._daily_fired[date_key] = True
            # Persist to DB
            if _DB_AVAILABLE:
                save_memory(self._db_key(date_key), True)
            # Keep only last 7 days in memory
            if len(self._daily_fired) > 7:
                oldest = sorted(self._daily_fired.keys())[0]
                del self._daily_fired[oldest]
        except Exception:
            pass

    def _get_asian_range(self, df: pd.DataFrame, i: int):
        """
        Get Asian session high/low ending at bar i.
        Asian session = 22:30 UTC previous day to 07:00 UTC today.
        Returns (asian_high, asian_low) or None.
        """
        try:
            current_ts = df.index[i]
            current_date = current_ts.date()

            asian_bars = []
            for j in range(i - 1, max(0, i - 96), -1):  # 96 15m bars = 24 hours
                ts = df.index[j]
                bar_date = ts.date()
                bar_hour = ts.hour

                # Same day bars before 07:00 UTC
                if bar_date == current_date and bar_hour < ASIAN_END_UTC:
                    asian_bars.append(j)
                # Previous day bars after 22:30 UTC
                elif bar_date < current_date and bar_hour >= ASIAN_START_UTC:
                    asian_bars.append(j)

            if len(asian_bars) < 3:
                return None

            asian_highs = [float(df["High"].iloc[j]) for j in asian_bars]
            asian_lows  = [float(df["Low"].iloc[j])  for j in asian_bars]
            return max(asian_highs), min(asian_lows)

        except Exception:
            return None

    def _calculate_poc(self, df: pd.DataFrame, i: int) -> dict:
        """POC calculation — same approach as poc_strategy.py."""
        try:
            sl = df.iloc[max(0, i - LOOKBACK_POC):i]
            if len(sl) < 10:
                return None

            bucket_size = 5.0
            typical = (sl["High"] + sl["Low"] + sl["Close"]) / 3
            volume  = sl["Volume"] if "Volume" in sl.columns else pd.Series(1, index=sl.index)

            buckets = {}
            for price, vol in zip(typical, volume):
                bucket = round(price / bucket_size) * bucket_size
                buckets[bucket] = buckets.get(bucket, 0) + float(vol)

            if not buckets:
                return None

            poc = max(buckets, key=buckets.get)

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

            return {
                "poc": poc,
                "vah": max(value_area),
                "val": min(value_area)
            }
        except Exception:
            return None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index)

        for i in range(self.min_periods, len(df)):
            try:
                ts = df.index[i]

                # Only act inside London killzone
                if not self._is_london_killzone(ts):
                    continue

                # Already traded today — skip
                if self._already_traded_today(ts):
                    continue

                # Get Asian session range
                asian_range = self._get_asian_range(df, i)
                if asian_range is None:
                    continue
                asian_high, asian_low = asian_range
                asian_mid = (asian_high + asian_low) / 2

                price = float(df["Close"].iloc[i])
                prev  = float(df["Close"].iloc[i - 1])
                high  = float(df["High"].iloc[i])
                low   = float(df["Low"].iloc[i])

                # Get POC levels
                levels = self._calculate_poc(df, i)
                if levels is None:
                    continue
                poc = levels["poc"]

                sweep_low  = False
                sweep_high = False

                # Sweep of Asian HIGH: price wicked above asian_high then closed back inside
                if high > asian_high * (1 + SWEEP_BUFFER) and price < asian_high:
                    sweep_high = True

                # Sweep of Asian LOW: price wicked below asian_low then closed back inside
                if low < asian_low * (1 - SWEEP_BUFFER) and price > asian_low:
                    sweep_low = True

                # --- LONG setup ---
                # Sweep of Asian LOW + POC is above current price (magnet up)
                if sweep_low and poc > price + POC_SIDE_BUFFER:
                    signals.iloc[i] = 1
                    self._mark_traded(ts)

                # --- SHORT setup ---
                # Sweep of Asian HIGH + POC is below current price (magnet down)
                elif sweep_high and poc < price - POC_SIDE_BUFFER:
                    signals.iloc[i] = -1
                    self._mark_traded(ts)

            except Exception:
                continue

        return signals

    def get_setup_info(self, df: pd.DataFrame) -> dict:
        """
        Returns current setup context for dashboard display.
        Call this to show Asian range + POC on dashboard.
        """
        try:
            i = len(df) - 1
            asian_range = self._get_asian_range(df, i)
            levels = self._calculate_poc(df, i)
            ts = df.index[i]
            in_killzone = self._is_london_killzone(ts)
            traded_today = self._already_traded_today(ts)

            return {
                "in_killzone":   in_killzone,
                "traded_today":  traded_today,
                "asian_high":    asian_range[0] if asian_range else None,
                "asian_low":     asian_range[1] if asian_range else None,
                "poc":           levels["poc"] if levels else None,
                "vah":           levels["vah"] if levels else None,
                "val":           levels["val"] if levels else None,
                "current_price": float(df["Close"].iloc[-1]),
            }
        except Exception:
            return {}


if __name__ == "__main__":
    import yfinance as yf
    print("Testing London Killzone strategy...")
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if df.empty:
        print("No data.")
        exit()

    print(f"H1 bars: {len(df)}  Last: ${float(df['Close'].iloc[-1]):,.2f}")

    strat   = LondonKillzoneStrategy()
    signals = strat.generate_signals(df)
    info    = strat.get_setup_info(df)

    buys  = signals[signals ==  1]
    sells = signals[signals == -1]

    print(f"\nBUY signals : {len(buys)}")
    print(f"SELL signals: {len(sells)}")
    print(f"\nCurrent setup:")
    for k, v in info.items():
        print(f"  {k}: {v}")
