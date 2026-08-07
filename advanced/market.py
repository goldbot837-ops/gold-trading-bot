"""
Market data service for the advanced package — XAU/USD, multiple timeframes.

Per product spec: Twelve Data is designated for EXACT live market data used in
signal reasoning (true XAU/USD spot pair). yfinance (GC=F futures) is the
fallback only. The live tick for the current price snapshot comes from
gold-api.com, consistent with the rest of the bot.

All fetchers:
  * reuse the shared bot_memory cache so the two Railway services share one
    quota budget (same pattern as strategies/poc_5m_candle_strategy.py),
  * run every frame through data_quality.validate_ohlc so corrupt bars are
    dropped AND flagged, and
  * map failures to MarketDataError so the pipeline never degrades silently.
"""
from datetime import datetime, timezone

import os
import requests
import pandas as pd

from .errors import MarketDataError, ConfigError
from data_quality import validate_ohlc
from database import load_memory, save_memory

SYMBOL = "XAU/USD"

# Live spot quote (current price) — no API key required.
GOLD_API_QUOTE = "https://api.gold-api.com/price/XAU"

# Twelve Data free tier is 8 calls/min / 800 credits/day — aggressive caching.
CACHE_SECONDS = 150          # same cadence as the existing 5m cache
RETRY_COOLDOWN_SECONDS = 60  # remember a failed Twelve Data attempt

# Interval -> (yfinance period, yfinance interval)
_YF_CFG = {
    "5m": ("10d", "5m"),
    "1h": ("60d", "1h"),
    "4h": ("120d", "4h"),
    "1d": ("1y", "1d"),
}


def _utcnow():
    return datetime.now(timezone.utc)


def _iso():
    return _utcnow().isoformat()


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _cache_key(interval):
    return f"adv_td_cache_{interval}"


def _to_records(df):
    out = []
    for idx, row in df.iterrows():
        rec = {"timestamp": pd.Timestamp(idx).isoformat()}
        for col in df.columns:
            val = row[col]
            try:
                rec[col] = float(val)
            except Exception:
                rec[col] = None
        out.append(rec)
    return out


def _from_records(records):
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.set_index("timestamp").sort_index()
    return df


def _cache_hit(interval, outputsize):
    try:
        cached = load_memory(_cache_key(interval), {}) or {}
    except Exception:
        return None
    at = _parse_iso(cached.get("cached_at"))
    if at and (_utcnow() - at).total_seconds() < CACHE_SECONDS:
        recs = cached.get("records", [])
        if len(recs) >= min(outputsize, 3):
            df = _from_records(recs)
            if not df.empty:
                return df
    return None


def _td_fetch(interval, outputsize):
    """Fetch exact XAU/USD spot from Twelve Data. Raises MarketDataError on any
    failure — never silently degrades."""
    api_key = os.environ.get("TWELVE_DATA_API_KEY", "")
    if not api_key:
        raise ConfigError("TWELVE_DATA_API_KEY is not set — "
                          "Advanced market data cannot be fetched.",
                          details={"interval": interval})
    try:
        resp = requests.get(
            "https://api.twelvedata.com/time_series",
            params={"symbol": SYMBOL, "interval": interval, "outputsize": outputsize,
                    "apikey": api_key, "format": "JSON"},
            timeout=15,
        )
        data = resp.json()
    except requests.RequestException as e:
        raise MarketDataError(f"Twelve Data {interval} request failed: {e}",
                              details={"interval": interval})
    if not isinstance(data, dict) or "values" not in data:
        msg = data.get("message", "no values") if isinstance(data, dict) else str(data)
        raise MarketDataError(f"Twelve Data {interval} rejected: {msg}",
                              details={"interval": interval})
    try:
        df = pd.DataFrame(data["values"])
        df = df.rename(columns={"datetime": "timestamp"})
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df = df.set_index("timestamp").sort_index()
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col])
        df["volume"] = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0)
        df.columns = [c.capitalize() for c in df.columns]
        df = df.dropna(subset=["Open", "High", "Low", "Close"])
        clean, _ = validate_ohlc(df, f"adv {interval} (Twelve Data)")
        if len(clean) < 3:
            raise MarketDataError(f"Twelve Data {interval} returned too few valid bars.",
                                  details={"interval": interval, "n": len(clean)})
        return clean, "twelvedata"
    except MarketDataError:
        raise
    except Exception as e:
        raise MarketDataError(f"Twelve Data {interval} parse failed: {e}",
                              details={"interval": interval})


def _yf_fetch(interval, period, yf_interval):
    """yfinance GC=F fallback. Raises MarketDataError on failure."""
    try:
        import yfinance as yf
        df = yf.download("GC=F", period=period, interval=yf_interval,
                         auto_adjust=True, progress=False)
        if df is None or df.empty:
            raise ValueError("empty frame")
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.dropna(subset=["Open", "High", "Low", "Close"])
        clean, _ = validate_ohlc(df, f"adv {interval} (yfinance)")
        if len(clean) < 3:
            raise ValueError(f"{len(clean)} bars")
        return clean, "yfinance"
    except MarketDataError:
        raise
    except Exception as e:
        raise MarketDataError(f"yfinance {interval} fallback failed: {e}",
                              details={"interval": interval, "yf_interval": yf_interval})


def fetch_interval(interval="1h", outputsize=80):
    """Return (df, source) for the requested XAU/USD interval.

    Order: shared cache -> Twelve Data (exact spot) -> yfinance (futures).
    Raises MarketDataError when all sources fail — never returns silently.
    """
    interval = interval.lower()
    if interval not in _YF_CFG:
        raise MarketDataError(f"Unsupported interval: {interval!r}",
                              details={"interval": interval})

    cached = _cache_hit(interval, outputsize)
    if cached is not None:
        return cached, "cache"

    try:
        last = load_memory(_cache_key(interval), {}) or {}
    except Exception:
        last = {}
    last_attempt = _parse_iso(last.get("last_td_attempt"))
    can_try_td = not (last_attempt and (_utcnow() - last_attempt).total_seconds() < RETRY_COOLDOWN_SECONDS)

    df = source = None
    td_failed = False
    td_reason = None
    if can_try_td:
        try:
            df, source = _td_fetch(interval, outputsize)
        except (MarketDataError, ConfigError) as e:
            df, source = None, None
            td_failed = True
            td_reason = getattr(e, "message", str(e))
            try:
                save_memory(_cache_key(interval), {
                    "last_td_attempt": _iso(), "last_td_error": td_reason,
                })
            except Exception:
                pass

    if df is None:
        yf_period, yf_interval = _YF_CFG[interval]
        try:
            df, source = _yf_fetch(interval, yf_period, yf_interval)
        except MarketDataError as e:
            if td_failed:
                raise MarketDataError(
                    f"All providers failed for XAU/USD {interval} — Twelve Data "
                    f"({td_reason}) AND yfinance both errored, so no signal can be "
                    f"reasoned on this timeframe. Original: {e}",
                    details={"interval": interval, "twelve_data": td_reason})
            raise

    if df is None or getattr(df, "empty", True):
        raise MarketDataError(f"XAU/USD {interval} returned no usable data.",
                              details={"interval": interval, "source": source})

    try:
        save_memory(_cache_key(interval), {
            "cached_at": _iso(), "records": _to_records(df),
            "source": source,
            "last_td_attempt": _iso() if source == "twelvedata" else last.get("last_td_attempt"),
        })
    except Exception:
        pass
    return df, source


def get_live_price():
    """Current XAU/USD spot. Raises MarketDataError if unavailable — the caller
    must fall back to the last 1h close instead of fabricating a price."""
    try:
        r = requests.get(GOLD_API_QUOTE, timeout=10)
        d = r.json()
        price = float(d["price"])
    except Exception as e:
        raise MarketDataError(f"Live XAU quote unavailable: {e}")
    return {"price": price, "source": "gold-api.com", "time": _iso()}


def get_market_context(include_5m=True):
    """Fetch the multi-timeframe stack the Advanced engine reasons over.

    4h and 1h are non-negotiable (structure + bias); 1d and 5m are best-effort
    and, if unavailable, are reported in `warnings` rather than failing the
    whole analysis. Returns (frames, warnings)."""
    frames = {}
    warnings = []
    for iv in ("4h", "1h", "1d"):
        try:
            df, src = fetch_interval(iv, outputsize=160 if iv != "1h" else 200)
            frames[iv] = {"df": df, "source": src}
        except MarketDataError as e:
            if iv in ("4h", "1h"):
                raise  # non-negotiable
            warnings.append(str(e))
            frames[iv] = None
    if include_5m:
        try:
            df, src = fetch_interval("5m", outputsize=200)
            frames["5m"] = {"df": df, "source": src}
        except MarketDataError as e:
            warnings.append(str(e))
            frames["5m"] = None
    return frames, warnings


def _td_warnings(frames):
    """Surface a degraded Twelve Data provider as warnings, so a signal built
    on the yfinance fallback is never silently presented as exact TD data."""
    out = []
    for iv, f in frames.items():
        if not f:
            continue
        df = f.get("df")
        if df is None or getattr(df, "empty", True):
            continue
        if f.get("source") == "twelvedata":
            continue
        try:
            rec = load_memory(_cache_key(iv), {}) or {}
        except Exception:
            continue
        if rec.get("last_td_error"):
            out.append(
                f"{iv.upper()}: Twelve Data unavailable ({rec['last_td_error']}) — "
                f"analysis uses yfinance fallback.")
    return out


def market_context(include_5m=True):
    """Multi-timeframe context + live quote.

    Returns (frames, quote, warnings). quote is a dict or None; when the live
    tick fails it is None and the failure lands in warnings (the engine falls
    back to the last 1h close rather than inventing a price)."""
    frames, warnings = get_market_context(include_5m=include_5m)
    warnings.extend(_td_warnings(frames))
    quote = None
    try:
        quote = get_live_price()
    except MarketDataError as e:
        warnings.append(str(e))
    return frames, quote, warnings
