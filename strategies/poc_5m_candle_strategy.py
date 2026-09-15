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
from datetime import datetime, timezone
from abc import ABC, abstractmethod
from data_quality import validate_ohlc
from database import load_memory, save_memory

LOOKBACK      = 20
POSITION_SIZE = 0.02
ATR_SL_MULT   = 1.5
ATR_TP_MULT   = 2.5
GOLD_TICKER   = "GOLD"

# 5m bars only change every 5 minutes, but this function used to hit
# Twelve Data on EVERY single call with zero caching — and it's called
# from 8 different sites (every worker cycle, every dashboard endpoint
# that needs 5m data, every 30s dashboard auto-refresh). Audit found this
# was burning through the free-tier 800-credits/day quota by mid-morning
# (1536+ credits used against an 800 limit), silently degrading every
# strategy to delayed yfinance/GC=F futures data for the rest of the day
# even though the account has real, live XAU/USD spot access. A shared
# cache (bot_memory, so both Railway services share one budget) keeps
# the bot on live Twelve Data for the entire trading day instead.
CACHE_SECONDS = 150
RETRY_COOLDOWN_SECONDS = 60


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _df_to_records(df):
    records = []
    for ts, row in df.iterrows():
        rec = {"timestamp": pd.Timestamp(ts).isoformat()}
        for col in df.columns:
            rec[col] = float(row[col])
        records.append(rec)
    return records


def _records_to_df(records):
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.set_index("timestamp").sort_index()
    return df


def _sanitize_secrets(text: str) -> str:
    if not text:
        return text
    for key_env in ["TWELVE_DATA_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"]:
        val = os.environ.get(key_env, "")
        if val and val in text:
            text = text.replace(val, f"[{key_env}_REDACTED]")
    return text


def fetch_5m_data(free_data_only: bool = False) -> pd.DataFrame:
    """Fetch real-time 5min XAUUSD candles — Twelve Data (true spot pair)
    primary, yfinance (GC=F futures) fallback. Cached in bot_memory for
    CACHE_SECONDS and shared across both Railway services; a failed
    Twelve Data attempt is also remembered so nothing retries it again
    for RETRY_COOLDOWN_SECONDS (same backoff pattern used for the
    ForexFactory calendar fetch, for the same reason: don't hammer an
    already-rate-limited/exhausted free-tier endpoint)."""
    now = datetime.now(timezone.utc)
    try:
        cached = load_memory("td_5m_cache", {})
    except Exception:
        cached = {}

    cached_at = _parse_iso(cached.get("cached_at"))
    if cached_at and (now - cached_at).total_seconds() < CACHE_SECONDS:
        df = _records_to_df(cached.get("records", []))
        if not df.empty:
            return df

    last_td_attempt = _parse_iso(cached.get("last_td_attempt"))
    can_try_td = not free_data_only and not (last_td_attempt and (now - last_td_attempt).total_seconds() < RETRY_COOLDOWN_SECONDS)

    api_key = os.environ.get("TWELVE_DATA_API_KEY", "").strip().strip("'\"")
    if api_key and can_try_td:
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
                try:
                    save_memory("td_5m_cache", {
                        "cached_at": now.isoformat(), "records": _df_to_records(df),
                        "source": "twelvedata", "last_td_attempt": now.isoformat(),
                    })
                except Exception:
                    pass
                return df
            print(f"  [POC_5M] Twelve Data error: {_sanitize_secrets(str(data.get('message', data)))} — falling back to yfinance")
        except Exception as e:
            print(f"  [POC_5M] Twelve Data error: {_sanitize_secrets(str(e))} — falling back to yfinance")
        try:
            save_memory("td_5m_cache", {**cached, "last_td_attempt": now.isoformat()})
        except Exception:
            pass

    # Fallback to yfinance
    import yfinance as yf
    df = yf.download("GC=F", period="2d", interval="5m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    df, _ = validate_ohlc(df, "5m (yfinance fallback)")
    print(f"  [POC_5M] Fallback data: {len(df)} bars from yfinance")
    if not df.empty:
        # Preserve the real last-attempt time so the retry cooldown above
        # keeps counting from the actual failed Twelve Data call, not from
        # this fallback fetch (which never touched Twelve Data if we were
        # already inside the cooldown window).
        last_attempt = now.isoformat() if can_try_td else cached.get("last_td_attempt")
        try:
            save_memory("td_5m_cache", {
                "cached_at": now.isoformat(), "records": _df_to_records(df),
                "source": "yfinance", "last_td_attempt": last_attempt,
            })
        except Exception:
            pass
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
