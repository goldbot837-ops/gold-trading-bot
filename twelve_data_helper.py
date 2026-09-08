"""
twelve_data_helper.py — Centralized Twelve Data API wrapper for GoldBot.

All market data access goes through this module. YFinance and Binance
are completely removed. This reads TWELVE_DATA_API_KEY from the Railway
environment and provides cached, rate-limit-aware fetches for:
  - Live spot quotes (XAU/USD and other instruments)
  - OHLCV candles (1m, 5m, 15m, 1h, 4h, 1d)
  - Multi-instrument data (DXY, TNX, VIX, etc.)

Rate-limit strategy:
  - Free tier: 8 calls/min, 800 credits/day
  - Aggressive in-memory + bot_memory caching (150s default TTL)
  - Cooldown after failures to avoid wasting credits
"""
import os
import time
import logging
import requests
import pandas as pd
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, Tuple

log = logging.getLogger("twelve_data_helper")

# ── Cache configuration ─────────────────────────────────────────────
CACHE_TTL_SECONDS = 150        # 2.5 min default candle cache
QUOTE_CACHE_TTL = 30.0         # 30s for live quotes (respect free-tier 8 calls/min)
RETRY_COOLDOWN = 60            # 60s cooldown after a failure
MAX_RETRIES = 3                # max retries per request

# ── In-memory caches ────────────────────────────────────────────────
_candle_cache: Dict[str, Dict[str, Any]] = {}
_quote_cache: Dict[str, Dict[str, Any]] = {}
_failure_cooldowns: Dict[str, float] = {}

# ── Instrument symbol mapping for Twelve Data ───────────────────────
# Maps canonical names to Twelve Data symbols
SYMBOL_MAP = {
    "XAU/USD": "XAU/USD",
    "XAG/USD": "XAG/USD",
    "BTC/USD": "BTC/USD",
    "ETH/USD": "ETH/USD",
    "EUR/USD": "EUR/USD",
    "GBP/USD": "GBP/USD",
    "USD/JPY": "USD/JPY",
    "USD/INR": "USD/INR",
    "NIFTY":   "NIFTY",
    "SENSEX":  "SENSEX",
    "US30":    "DJI",
    "US500":   "SPX",
    "NAS100":  "NDX",
    "DXY":     "DXY",
    "US10Y":   "US10Y",
    "VIX":     "VIX",
    "WTI":     "WTI",
    "SILVER":  "XAG/USD",
    "COPPER":  "COPPER",
    "PLATINUM":"PLAT/USD",
}

# Mapping for Yahoo Finance equivalents that TD doesn't cover directly
# (DXY, US10Y, VIX, etc. are available via TD as separate symbols)
YF_TO_TD = {
    "DX-Y.NYB": "DXY",
    "^TNX":     "US10Y",
    "^VIX":     "VIX",
    "GC=F":     "XAU/USD",
    "SI=F":     "XAG/USD",
    "CL=F":     "WTI",
    "BZ=F":     "BRENT",
    "HG=F":     "COPPER",
    "PL=F":     "PLAT/USD",
    "PA=F":     "PALL/USD",
    "^GSPC":    "SPX",
    "^IXIC":    "NDX",
    "^DJI":     "DJI",
    "^FVX":     "US5Y",
    "^TYX":     "US30Y",
    "^N225":    "NIKKEI",
    "^HSI":     "HANGSENG",
    "GLD":      "XAU/USD",
}


def _get_api_key() -> str:
    """Get Twelve Data API key from environment."""
    return os.environ.get("TWELVE_DATA_API_KEY", "").strip().strip("'\"")


def _is_on_cooldown(key: str) -> bool:
    """Check if a request is on failure cooldown."""
    cd = _failure_cooldowns.get(key, 0)
    return time.time() < cd


def _set_cooldown(key: str) -> None:
    """Set failure cooldown for a key."""
    _failure_cooldowns[key] = time.time() + RETRY_COOLDOWN


def _clear_cooldown(key: str) -> None:
    """Clear cooldown on success."""
    _failure_cooldowns.pop(key, None)


def _backoff_wait(attempt: int) -> float:
    """Exponential backoff, capped at 10s."""
    return min(2.0 * (2 ** attempt), 10.0)


def _sanitize(text: str) -> str:
    """Redact API keys from error messages."""
    if not text:
        return text
    key = _get_api_key()
    if key and key in text:
        text = text.replace(key, "[TWELVE_DATA_API_KEY_REDACTED]")
    return text


# ── Live Spot Quote ─────────────────────────────────────────────────

def get_live_quote(symbol: str = "XAU/USD") -> Optional[Dict[str, Any]]:
    """
    Fetch live spot quote from Twelve Data.
    Returns {"price": float, "bid": float, "ask": float, "source": str, ...} or None.
    Cached for QUOTE_CACHE_TTL seconds.
    """
    api_key = _get_api_key()
    if not api_key:
        log.warning("[TwelveData] No API key — cannot fetch quote for %s", symbol)
        return None

    td_symbol = SYMBOL_MAP.get(symbol, symbol)
    cache_key = f"quote_{td_symbol}"

    # Check cache
    now = time.time()
    cached = _quote_cache.get(cache_key)
    if cached and (now - cached["ts"]) < QUOTE_CACHE_TTL:
        return cached["data"]

    # Check cooldown
    if _is_on_cooldown(cache_key):
        return cached["data"] if cached else None

    try:
        resp = requests.get(
            "https://api.twelvedata.com/quote",
            params={"symbol": td_symbol, "apikey": api_key},
            timeout=8
        )
        if resp.status_code == 429:
            _set_cooldown(cache_key)
            log.warning("[TwelveData] Rate limit 429 for quote %s", td_symbol)
            return cached["data"] if cached else None

        data = resp.json()

        if "close" not in data:
            msg = data.get("message", "no close in response")
            if "apikey" in str(msg).lower() or "401" in str(data.get("code", "")):
                _set_cooldown(cache_key)
                log.error("[TwelveData] API key invalid: %s", _sanitize(str(msg)))
            return cached["data"] if cached else None

        close_px = float(data["close"])
        result = {
            "price": close_px,
            "open": float(data.get("open", close_px)),
            "high": float(data.get("high", close_px)),
            "low": float(data.get("low", close_px)),
            "bid": float(data.get("bid", close_px - 0.15)),
            "ask": float(data.get("ask", close_px + 0.15)),
            "source": "twelve_data",
            "symbol": symbol,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        _quote_cache[cache_key] = {"ts": now, "data": result}
        _clear_cooldown(cache_key)
        return result

    except requests.RequestException as e:
        _set_cooldown(cache_key)
        log.warning("[TwelveData] Quote fetch failed for %s: %s", td_symbol, _sanitize(str(e)))
        return cached["data"] if cached else None
    except Exception as e:
        log.warning("[TwelveData] Quote parse error for %s: %s", td_symbol, _sanitize(str(e)))
        return cached["data"] if cached else None


# ── OHLCV Candle Fetch ──────────────────────────────────────────────

def fetch_candles(
    symbol: str = "XAU/USD",
    interval: str = "1h",
    outputsize: int = 100,
    cache_ttl: int = CACHE_TTL_SECONDS,
) -> Optional[pd.DataFrame]:
    """
    Fetch OHLCV candles from Twelve Data.
    Returns a DataFrame with Open, High, Low, Close, Volume columns, indexed by timestamp.
    Cached for cache_ttl seconds. Returns None on failure.
    """
    api_key = _get_api_key()
    if not api_key:
        log.warning("[TwelveData] No API key — cannot fetch candles for %s %s", symbol, interval)
        return None

    td_symbol = SYMBOL_MAP.get(symbol, symbol)
    td_interval = "1day" if interval == "1d" else interval
    cache_key = f"candles_{td_symbol}_{interval}_{outputsize}"

    # Check cache
    now = time.time()
    cached = _candle_cache.get(cache_key)
    if cached and (now - cached["ts"]) < cache_ttl:
        return cached["data"]

    # Check cooldown
    if _is_on_cooldown(cache_key):
        return cached["data"] if cached else None

    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(
                "https://api.twelvedata.com/time_series",
                params={
                    "symbol": td_symbol,
                    "interval": td_interval,
                    "outputsize": outputsize,
                    "apikey": api_key,
                    "format": "JSON",
                },
                timeout=10
            )

            if resp.status_code == 429:
                _set_cooldown(cache_key)
                log.warning("[TwelveData] Rate limit 429 for candles %s %s", td_symbol, interval)
                return cached["data"] if cached else None

            data = resp.json()

            if "values" not in data:
                msg = data.get("message", "no values")
                code = str(data.get("code", ""))
                if code == "401" or "apikey" in str(msg).lower():
                    _set_cooldown(cache_key)
                    log.error("[TwelveData] API key invalid: %s", _sanitize(str(msg)))
                    return cached["data"] if cached else None
                if code == "429" or "rate limit" in str(msg).lower():
                    _set_cooldown(cache_key)
                    return cached["data"] if cached else None
                last_error = msg
                if attempt < MAX_RETRIES - 1:
                    time.sleep(_backoff_wait(attempt))
                    continue
                return cached["data"] if cached else None

            # Parse into DataFrame
            df = pd.DataFrame(data["values"])
            df = df.rename(columns={"datetime": "timestamp"})
            df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="mixed")
            df = df.set_index("timestamp").sort_index()

            for col in ["open", "high", "low", "close"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col])

            if "volume" in df.columns:
                df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
            else:
                df["volume"] = 0.0

            # Capitalize column names for consistency
            df.columns = [c.capitalize() for c in df.columns]
            df = df.dropna(subset=["Open", "High", "Low", "Close"])

            if len(df) < 3:
                last_error = f"Too few bars: {len(df)}"
                if attempt < MAX_RETRIES - 1:
                    time.sleep(_backoff_wait(attempt))
                    continue
                return cached["data"] if cached else None

            _candle_cache[cache_key] = {"ts": now, "data": df}
            _clear_cooldown(cache_key)
            return df

        except requests.RequestException as e:
            last_error = str(e)
            if attempt < MAX_RETRIES - 1:
                time.sleep(_backoff_wait(attempt))
                continue
            _set_cooldown(cache_key)
            log.warning("[TwelveData] Candle fetch failed for %s %s: %s", td_symbol, interval, _sanitize(str(e)))
            return cached["data"] if cached else None
        except Exception as e:
            last_error = str(e)
            log.warning("[TwelveData] Candle parse error for %s %s: %s", td_symbol, interval, _sanitize(str(e)))
            return cached["data"] if cached else None

    return cached["data"] if cached else None


# ── Convenience wrappers matching existing API patterns ──────────────

def get_daily(symbol: str = "XAU/USD", period: str = "1y") -> Optional[pd.DataFrame]:
    """Fetch daily candles. Returns DataFrame or None."""
    outputsize = {"1y": 252, "6mo": 126, "3mo": 63, "1mo": 22}.get(period, 252)
    return fetch_candles(symbol, "1d", outputsize=outputsize, cache_ttl=300)


def get_hourly(symbol: str = "XAU/USD", period: str = "60d") -> Optional[pd.DataFrame]:
    """Fetch 1h candles. Returns DataFrame or None."""
    outputsize = {"60d": 200, "30d": 200, "7d": 168}.get(period, 200)
    return fetch_candles(symbol, "1h", outputsize=outputsize)


def get_4h(symbol: str = "XAU/USD", period: str = "60d") -> Optional[pd.DataFrame]:
    """Fetch 4h candles. Returns DataFrame or None."""
    outputsize = {"60d": 160, "30d": 120}.get(period, 160)
    return fetch_candles(symbol, "4h", outputsize=outputsize)


def get_15m(symbol: str = "XAU/USD", period: str = "30d") -> Optional[pd.DataFrame]:
    """Fetch 15m candles. Returns DataFrame or None."""
    outputsize = {"30d": 200, "10d": 200, "5d": 200}.get(period, 200)
    return fetch_candles(symbol, "15m", outputsize=outputsize)


def get_5m(symbol: str = "XAU/USD", period: str = "5d") -> Optional[pd.DataFrame]:
    """Fetch 5m candles. Returns DataFrame or None."""
    outputsize = {"5d": 200, "2d": 200, "1d": 200}.get(period, 200)
    return fetch_candles(symbol, "5m", outputsize=outputsize)


def get_1m(symbol: str = "XAU/USD", period: str = "1d") -> Optional[pd.DataFrame]:
    """Fetch 1m candles. Returns DataFrame or None."""
    return fetch_candles(symbol, "1m", outputsize=200)


# ── Generic ticker fetch (replaces yf.download for non-XAU instruments) ──

def fetch_ticker(
    ticker: str,
    period: str = "5d",
    interval: str = "1h",
) -> Optional[pd.DataFrame]:
    """
    Fetch data for any ticker supported by Twelve Data.
    Maps Yahoo Finance tickers to TD symbols automatically.
    Returns DataFrame or None.
    """
    td_symbol = YF_TO_TD.get(ticker, SYMBOL_MAP.get(ticker, ticker))
    return fetch_candles(td_symbol, interval, outputsize=200)


# ── Multi-ticker snapshot (replaces yf.download with group_by="ticker") ──

def fetch_multi_snapshot(
    tickers: Dict[str, str],
    period: str = "5d",
    interval: str = "1h",
) -> Dict[str, Dict[str, Any]]:
    """
    Fetch price snapshots for multiple tickers.
    tickers: {"label": "TD_SYMBOL"} e.g. {"dxy": "DXY", "vix": "VIX"}
    Returns {label: {"price": float, "change_1h_pct": float}} for each.
    """
    result = {}
    for label, td_sym in tickers.items():
        df = fetch_candles(td_sym, interval, outputsize=10)
        if df is not None and len(df) >= 2:
            close = df["Close"].values
            price = round(float(close[-1]), 3)
            chg = round(float((close[-1] - close[-2]) / close[-2] * 100), 3)
            result[label] = {"price": price, "change_1h_pct": chg}
        else:
            result[label] = {"price": None, "change_1h_pct": None}
    return result
