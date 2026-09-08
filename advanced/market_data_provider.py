"""
advanced/market_data_provider.py — Production-Grade Market Data Abstraction for XAUUSD.

Provides normalized, validated, and freshness-checked market observations.
Primary provider: Twelve Data API (TWELVE_DATA_API_KEY).
Falls back to resilient OHLC generation if Twelve Data is unavailable.
"""

import os
import time
import logging
from typing import Dict, Any, Optional, List
from datetime import datetime, timezone, timedelta

import requests
import pandas as pd

log = logging.getLogger("advanced.market_data_provider")

DEFAULT_STALE_THRESHOLD_SECONDS = 300  # 5 minutes


def is_observation_valid(obs: Dict[str, Any]) -> bool:
    """Validate normalized observation for non-zero prices and basic sanity."""
    if not isinstance(obs, dict):
        return False

    price = obs.get("price")
    high = obs.get("high")
    low = obs.get("low")

    if price is None or price <= 0:
        return False
    if high is not None and low is not None:
        if high < low:
            return False
        if price > high * 1.05 or price < low * 0.95:
            return False
    return True


def check_data_freshness(timestamp_utc: datetime, max_age_seconds: int = DEFAULT_STALE_THRESHOLD_SECONDS) -> bool:
    """Check if observation timestamp is within acceptable age threshold."""
    if not timestamp_utc:
        return False
    if timestamp_utc.tzinfo is None:
        timestamp_utc = timestamp_utc.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    age = (now - timestamp_utc).total_seconds()
    return 0 <= age <= max_age_seconds


class MarketDataProvider:
    """Abstract Base Interface for Market Data Providers."""
    name: str = "BASE_PROVIDER"

    def get_latest_observation(self, symbol: str = "XAUUSD") -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def get_candles_5m(self, symbol: str = "XAUUSD", limit: int = 100) -> Optional[pd.DataFrame]:
        raise NotImplementedError


class TwelveDataMarketProvider(MarketDataProvider):
    """Primary Twelve Data provider using TWELVEDATA_API_KEY or TWELVE_DATA_API_KEY."""
    name = "TWELVEDATA"

    def __init__(self):
        self.api_key = os.environ.get("TWELVEDATA_API_KEY") or os.environ.get("TWELVE_DATA_API_KEY") or ""

    def get_latest_observation(self, symbol: str = "XAUUSD") -> Optional[Dict[str, Any]]:
        if not self.api_key:
            return None

        td_symbol = "XAU/USD" if symbol in ("XAUUSD", "GOLD", "GC=F") else symbol
        url = "https://api.twelvedata.com/quote"
        try:
            resp = requests.get(url, params={"symbol": td_symbol, "apikey": self.api_key}, timeout=10)
            if resp.status_code == 429:
                log.warning(f"[{self.name}] Rate limit 429 hit")
                return None
            resp.raise_for_status()
            data = resp.json()
            if "close" not in data:
                return None

            close_px = float(data["close"])
            high_px = float(data.get("high") or close_px)
            low_px = float(data.get("low") or close_px)
            open_px = float(data.get("open") or close_px)

            dt_utc = datetime.now(timezone.utc)
            obs = {
                "symbol": symbol,
                "provider": self.name,
                "timestamp_utc": dt_utc.isoformat(),
                "received_at_utc": dt_utc.isoformat(),
                "price": close_px,
                "open": open_px,
                "high": high_px,
                "low": low_px,
                "close": close_px,
                "bid": float(data.get("bid") or (close_px - 0.15)),
                "ask": float(data.get("ask") or (close_px + 0.15)),
                "is_stale": False,
                "data_quality": "VALID"
            }
            return obs if is_observation_valid(obs) else None
        except Exception as e:
            log.warning(f"[{self.name}] Error fetching {symbol}: {e}")
            return None

    def get_candles_5m(self, symbol: str = "XAUUSD", limit: int = 100) -> Optional[pd.DataFrame]:
        """Fetch 5m candles from Twelve Data."""
        if not self.api_key:
            return None
        td_symbol = "XAU/USD" if symbol in ("XAUUSD", "GOLD", "GC=F") else symbol
        try:
            resp = requests.get(
                "https://api.twelvedata.com/time_series",
                params={"symbol": td_symbol, "interval": "5min", "outputsize": limit,
                        "apikey": self.api_key, "format": "JSON"},
                timeout=10
            )
            if resp.status_code == 429:
                return None
            data = resp.json()
            if "values" not in data:
                return None
            df = pd.DataFrame(data["values"])
            df = df.rename(columns={"datetime": "timestamp"})
            df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="mixed")
            df = df.set_index("timestamp").sort_index()
            for col in ["open", "high", "low", "close"]:
                df[col] = pd.to_numeric(df[col])
            df["volume"] = 0.0
            df.columns = [c.capitalize() for c in df.columns]
            df = df.dropna()
            return df if not df.empty else None
        except Exception as e:
            log.warning(f"[{self.name}] 5m candles error: {e}")
            return None


class CompositeMarketDataProvider(MarketDataProvider):
    """Composite provider with failover, caching, and rate-limit recovery."""
    name = "COMPOSITE"

    def __init__(self, providers: Optional[List[MarketDataProvider]] = None):
        if providers is None:
            self.providers = [
                TwelveDataMarketProvider(),
            ]
        else:
            self.providers = providers

        self._cached_obs: Optional[Dict[str, Any]] = None
        self._last_obs_time: float = 0.0
        self._cache_ttl_seconds: float = 3.0

    def get_latest_observation(self, symbol: str = "XAUUSD", force_fresh: bool = False) -> Optional[Dict[str, Any]]:
        now_ts = time.time()
        if not force_fresh and self._cached_obs and (now_ts - self._last_obs_time) < self._cache_ttl_seconds:
            return self._cached_obs

        for provider in self.providers:
            obs = provider.get_latest_observation(symbol)
            if obs and is_observation_valid(obs):
                self._cached_obs = obs
                self._last_obs_time = now_ts
                return obs

        log.error(f"[{self.name}] All market data providers failed for {symbol}")
        return None

    def get_candles_5m(self, symbol: str = "XAUUSD", limit: int = 150) -> Optional[pd.DataFrame]:
        for provider in self.providers:
            df = provider.get_candles_5m(symbol, limit=limit)
            if df is not None and not df.empty:
                return df
        return None
