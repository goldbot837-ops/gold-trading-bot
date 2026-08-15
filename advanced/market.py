"""
Market data service for the advanced package — multi-instrument, multi-timeframe.

Per product spec: Twelve Data is designated for EXACT live market data used in
signal reasoning (true spot pairs). yfinance is the fallback only. The live
tick for the current price snapshot comes from gold-api.com for XAU/USD and
from a yfinance fast-quote for the other instruments, consistent with the rest
of the bot.

Instrument coverage matches what a chart screenshot can legitimately show:
XAU/USD, XAG/USD, BTC/USD, ETH/USD, NIFTY, US30, US500, NAS100, EUR/USD,
GBP/USD, USD/JPY, USD/INR. An unknown instrument raises MarketDataError with
the supported list — the engine never silently mixes instruments or invents a
price.

All fetchers:
  * reuse the shared bot_memory cache so the two Railway services share one
    quota budget (same pattern as strategies/poc_5m_candle_strategy.py),
  * run every frame through data_quality.validate_ohlc so corrupt bars are
    dropped AND flagged, and
  * map failures to MarketDataError so the pipeline never degrades silently.
"""
from datetime import datetime, timezone

import logging
import os
import time

import requests
import pandas as pd

from .errors import MarketDataError, ConfigError
from data_quality import validate_ohlc
from database import load_memory, save_memory

log = logging.getLogger("advanced.market")

# Live spot quote (current price) — no API key required.
GOLD_API_QUOTE = "https://api.gold-api.com/price/XAU"

# --------------------------------------------------------------------------
# Instrument registry — the single source of truth for symbol mapping and
# decimal precision. `decimals` drives price rounding everywhere (2 for XAU
# and forex, 0 for four-figure crypto/indices). `quote_url` provides a live
# tick without a key where one exists; otherwise the live quote falls back to
# a yfinance fast-quote (still labelled by source on the board).
# --------------------------------------------------------------------------
INSTRUMENT_CONFIGS = {
    "XAU/USD": {"td": "XAU/USD", "yf": "GC=F", "label": "Gold Spot",
                "decimals": 2, "quote_url": GOLD_API_QUOTE},
    "XAG/USD": {"td": "XAG/USD", "yf": "SI=F", "label": "Silver Spot",
                "decimals": 2, "quote_url": None},
    "BTC/USD": {"td": "BTC/USD", "yf": "BTC-USD", "label": "Bitcoin",
                "decimals": 0, "quote_url": None},
    "ETH/USD": {"td": "ETH/USD", "yf": "ETH-USD", "label": "Ethereum",
                "decimals": 0, "quote_url": None},
    "NIFTY": {"td": "NIFTY", "yf": "^NSEI", "label": "Nifty 50",
              "decimals": 0, "quote_url": None},
    "US30": {"td": "DJI", "yf": "^DJI", "label": "Dow Jones",
             "decimals": 0, "quote_url": None},
    "US500": {"td": "SPX", "yf": "^GSPC", "label": "S&P 500",
              "decimals": 0, "quote_url": None},
    "NAS100": {"td": "NDX", "yf": "^IXIC", "label": "Nasdaq 100",
               "decimals": 0, "quote_url": None},
    "EUR/USD": {"td": "EUR/USD", "yf": "EURUSD=X", "label": "Euro / USD",
                "decimals": 2, "quote_url": None},
    "GBP/USD": {"td": "GBP/USD", "yf": "GBPUSD=X", "label": "Pound / USD",
                "decimals": 2, "quote_url": None},
    "USD/JPY": {"td": "USD/JPY", "yf": "JPY=X", "label": "Dollar / Yen",
                "decimals": 2, "quote_url": None},
    "USD/INR": {"td": "USD/INR", "yf": "INR=X", "label": "Dollar / Rupee",
                "decimals": 2, "quote_url": None},
    "SENSEX":  {"td": "SENSEX", "yf": "^BSESN", "label": "BSE Sensex",
                "decimals": 0, "quote_url": None},
}

# User-facing name aliases (from vision detection, UI dropdown, or route args)
# -> canonical instrument key. Never mapped silently to XAU: an unknown name
# raises so the pipeline surfaces it instead of mixing instruments.
_ALIASES = {
    "XAU/USD": "XAU/USD", "XAUUSD": "XAU/USD", "GOLD": "XAU/USD",
    "GOLD/USD": "XAU/USD", "GC=F": "XAU/USD",
    "XAG/USD": "XAG/USD", "XAGUSD": "XAG/USD", "SILVER": "XAG/USD",
    "BTC/USD": "BTC/USD", "BTCUSD": "BTC/USD", "BTC": "BTC/USD",
    "BITCOIN": "BTC/USD", "XBT/USD": "BTC/USD",
    "BTC/USDT": "BTC/USD", "BTCUSDT": "BTC/USD", "BTC/USD.P": "BTC/USD",
    "ETH/USD": "ETH/USD", "ETHUSD": "ETH/USD", "ETH": "ETH/USD",
    "ETHEREUM": "ETH/USD",
    "ETH/USDT": "ETH/USD", "ETHUSDT": "ETH/USD",
    "NIFTY": "NIFTY", "NIFTY50": "NIFTY", "NIFTY 50": "NIFTY", "^NSEI": "NIFTY",
    "SENSEX": "SENSEX", "BSE SENSEX": "SENSEX", "BSE": "SENSEX", "^BSESN": "SENSEX",
    "US30": "US30", "DOW": "US30", "DJI": "US30", "^DJI": "US30",
    "US500": "US500", "SPX": "US500", "SP500": "US500", "S&P500": "US500",
    "S&P 500": "US500", "^GSPC": "US500",
    "NAS100": "NAS100", "NASDAQ": "NAS100", "NDX": "NAS100", "^IXIC": "NAS100",
    "EUR/USD": "EUR/USD", "EURUSD": "EUR/USD",
    "GBP/USD": "GBP/USD", "GBPUSD": "GBP/USD",
    "USD/JPY": "USD/JPY", "USDJPY": "USD/JPY", "JPY=X": "USD/JPY",
    "USD/INR": "USD/INR", "USDINR": "USD/INR", "INR=X": "USD/INR",
}


def resolve_instrument(name=None):
    """Return the canonical instrument config dict for a user-facing name.

    ``None``/empty resolves to the default XAU/USD (the existing button flow).
    An unknown name raises MarketDataError listing the supported instruments —
    never a silent fallback, so a BTC screenshot can't be analyzed as gold.
    """
    if not name:
        return INSTRUMENT_CONFIGS["XAU/USD"]
    key = _ALIASES.get(str(name).strip().upper())
    if key is None:
        raise MarketDataError(
            f"Unknown instrument {name!r}. Supported: "
            f"{', '.join(sorted(INSTRUMENT_CONFIGS))}. Please pick one of these "
            f"or use the default XAU/USD.")
    return INSTRUMENT_CONFIGS[key]


def supported_instruments():
    """List of canonical instrument keys, for the UI dropdown and health."""
    return sorted(INSTRUMENT_CONFIGS)

# Twelve Data free tier is 8 calls/min / 800 credits/day — aggressive caching.
# All knobs come from config.py (single source, env-overridable for a deploy).
from .config import (
    CACHE_SECONDS,
    RETRY_COOLDOWN_SECONDS,
    RETRY_BASE_SECONDS,
    RETRY_CAP_SECONDS,
    STALE_AFTER_SECONDS,
    TD_MAX_RETRIES,
    YF_MAX_RETRIES,
)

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


def _cache_key(interval, symbol):
    return f"adv_td_cache_{symbol.replace('/', '_')}_{interval}"


def _fail_key(interval, symbol):
    """Separate key for TD failure metadata so it never overwrites cached OHLC."""
    return f"adv_td_fail_{symbol.replace('/', '_')}_{interval}"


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
    # Normalize to tz-aware UTC: cache entries can mix tz-aware (yfinance
    # index) and naive (Twelve Data) ISO strings, and to_datetime() without
    # utc=True raises "Mixed timezones" on that. UTC keeps every bar comparable.
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="mixed")
    df = df.set_index("timestamp").sort_index()
    return df


def _cache_hit(interval, outputsize, symbol):
    """Return (df, source) for a fresh cache hit, else (None, None)."""
    try:
        cached = load_memory(_cache_key(interval, symbol), {}) or {}
    except Exception:
        return None, None
    at = _parse_iso(cached.get("cached_at"))
    if at and (_utcnow() - at).total_seconds() < CACHE_SECONDS:
        recs = cached.get("records", [])
        if len(recs) >= min(outputsize, 3):
            df = _from_records(recs)
            if not df.empty:
                return df, cached.get("source") or "cache"
    return None, None


def _backoff_wait(attempt):
    """Exponential backoff for a retry, capped so a string of failures can't
    stall the worker for minutes: 2s, 4s, 8s, ... capped at RETRY_CAP_SECONDS."""
    return min(RETRY_BASE_SECONDS * (2 ** attempt), RETRY_CAP_SECONDS)


def _retry_on_transient(max_retries, what, fn):
    """Run ``fn()``, retrying on requests.RequestException with backoff.

    Only transport-level failures (connection error / timeout) retry — an
    HTTP response we DID receive (even an error body) is a real answer and is
    returned so the caller diagnoses it once instead of hammering. Raises the
    last exception after ``max_retries`` attempts.
    """
    last = None
    for attempt in range(max_retries):
        try:
            return fn()
        except requests.RequestException as e:
            last = e
            if attempt < max_retries - 1:
                wait = _backoff_wait(attempt)
                log.warning("%s attempt %d failed (%s) — retrying in %.1fs",
                            what, attempt + 1, e, wait)
                time.sleep(wait)
    raise last


def _sanitize_secrets(text: str) -> str:
    if not text:
        return text
    for key_env in ["TWELVE_DATA_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"]:
        val = os.environ.get(key_env, "")
        if val and val in text:
            text = text.replace(val, f"[{key_env}_REDACTED]")
    return text


def _td_fetch(interval, outputsize, inst):
    """Fetch exact spot/level OHLC from Twelve Data. Raises MarketDataError on
    any failure — never silently degrades."""
    api_key = os.environ.get("TWELVE_DATA_API_KEY", "").strip().strip("'\"")
    if not api_key:
        raise ConfigError("TWELVE_DATA_API_KEY is not set — "
                          "Advanced market data cannot be fetched.",
                          details={"interval": interval, "symbol": inst["label"]})
    try:
        resp = _retry_on_transient(
            TD_MAX_RETRIES, f"Twelve Data {interval}",
            lambda: requests.get(
                "https://api.twelvedata.com/time_series",
                params={"symbol": inst["td"], "interval": "1day" if interval == "1d" else interval,
                        "outputsize": outputsize,
                        "apikey": api_key, "format": "JSON"},
                timeout=8))
        data = resp.json()
    except requests.RequestException as e:
        raise MarketDataError(_sanitize_secrets(f"Twelve Data {interval} request failed after "
                              f"{TD_MAX_RETRIES} attempts: {e}"),
                              details={"interval": interval, "symbol": inst["label"]})
    if not isinstance(data, dict) or "values" not in data:
        msg = data.get("message", "no values") if isinstance(data, dict) else str(data)
        safe_msg = _sanitize_secrets(str(msg))

        if isinstance(data, dict):
            code_str = str(data.get("code") or "")
            msg_lower = str(data.get("message") or "").lower()
            if code_str == "429" or "api speed limit" in msg_lower or "rate limit" in msg_lower:
                from .errors import RateLimitError
                raise RateLimitError(
                    f"Twelve Data API rate limit exceeded: {safe_msg}",
                    provider="twelve_data",
                    details={"interval": interval, "symbol": inst["label"]}
                )

        # 401 from Twelve Data means the API key is invalid or expired — a
        # permanent config error that should never be retried silently.
        if isinstance(data, dict) and (
            str(data.get("code")) == "401"
            or "apikey parameter is incorrect" in str(data.get("message", "")).lower()
        ):
            raise ConfigError(
                f"Twelve Data API key is invalid or expired: {safe_msg}",
                details={"interval": interval, "symbol": inst["label"],
                          "status_code": getattr(resp, "status_code", None)})
        raise MarketDataError(f"Twelve Data {interval} rejected: {safe_msg}",
                              details={"interval": interval, "symbol": inst["label"]})
    try:
        df = pd.DataFrame(data["values"])
        df = df.rename(columns={"datetime": "timestamp"})
        # Twelve Data returns naive timestamps; treat them as UTC so the index
        # stays tz-aware and consistent with cached/yfinance frames.
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="mixed")
        df = df.set_index("timestamp").sort_index()
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col])
        if "volume" in df.columns:
            df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
        else:
            df["volume"] = 0.0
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
        raise MarketDataError(_sanitize_secrets(f"Twelve Data {interval} parse failed: {e}"),
                              details={"interval": interval})


def _yf_fetch(interval, period, yf_interval, inst):
    """yfinance fallback with a bounded retry. Raises MarketDataError.

    yfinance failures don't always surface as requests.RequestException, so the
    retry catches broadly; the final failure is reported with the attempt
    count so a repeated outage is never mistaken for a one-off blip."""
    last = None
    for attempt in range(YF_MAX_RETRIES):
        try:
            import yfinance as yf
            df = yf.download(inst["yf"], period=period, interval=yf_interval,
                             auto_adjust=True, progress=False)
            if df is None or df.empty:
                raise ValueError("empty frame")
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            # yfinance returns a tz-aware index (exchange timezone); normalize
            # to UTC so _to_records() caches consistent timestamps and restores
            # never raise "Mixed timezones".
            df.index = pd.to_datetime(df.index, utc=True)
            df = df.dropna(subset=["Open", "High", "Low", "Close"])
            clean, _ = validate_ohlc(df, f"adv {interval} (yfinance)")
            if len(clean) < 3:
                raise ValueError(f"{len(clean)} bars")
            return clean, "yfinance"
        except MarketDataError:
            raise
        except Exception as e:
            last = e
            if attempt < YF_MAX_RETRIES - 1:
                wait = _backoff_wait(attempt)
                log.warning("yfinance %s attempt %d failed (%s) — retrying in %.1fs",
                            interval, attempt + 1, e, wait)
                time.sleep(wait)
    raise MarketDataError(
        f"yfinance {interval} fallback failed after {YF_MAX_RETRIES} attempts: {last}",
        details={"interval": interval, "yf_interval": yf_interval})


def check_staleness(df, interval):
    """Return (stale, detail) for a frame's last bar vs the interval horizon.

    ``interval`` keys the STALE_AFTER_SECONDS table (e.g. a 1h bar older than
    4h). A stale frame is still returned to the caller — the market may simply
    be closed (weekend) — but it MUST be surfaced as a warning so a signal is
    never silently reasoned on long-dead bars. Missing/empty frames are stale
    by definition. ``detail`` is None when fresh, else a human warning string.
    """
    if df is None or getattr(df, "empty", True):
        return True, f"{interval} has no data — cannot judge staleness"
    last_ts = pd.Timestamp(df.index[-1])
    age_s = (pd.Timestamp.now(tz="UTC") - last_ts).total_seconds()
    horizon = STALE_AFTER_SECONDS.get(interval)
    if horizon is None:
        # Unknown interval — infer 4x the bar length from common notation
        # (e.g. "15m" -> 3600s) and fall back to an hour.
        try:
            n = int("".join(c for c in interval if c.isdigit()) or "1")
            unit = "".join(c for c in interval if c.isalpha()).lower()
            horizon = n * {"m": 60, "h": 3600, "d": 86400}.get(unit, 3600) * 4
        except Exception:
            horizon = 3600 * 4
    if age_s <= horizon:
        return False, None
    return True, (
        f"{interval} last bar {age_s / 3600:.1f}h old (limit {horizon / 3600:.1f}h) — "
        f"market may be closed or data stale")


def fetch_interval(interval="1h", outputsize=80, *, symbol, free_data_only=False):
    """Return (df, source) for the requested interval of an instrument.

    Order: shared cache -> Twelve Data (exact) -> yfinance (fallback).
    Raises MarketDataError when all sources fail — never returns silently.
    """
    inst = resolve_instrument(symbol)
    label = inst["label"]
    interval = interval.lower()
    if interval not in _YF_CFG:
        raise MarketDataError(f"Unsupported interval: {interval!r}",
                              details={"interval": interval})

    cached, cached_source = _cache_hit(interval, outputsize, inst["td"])
    if cached is not None:
        try:
            from .data_governance import record_api_call
            from flask import request
            source_route = request.path if (request and hasattr(request, "path")) else ""
            user_triggered = source_route in ("/pro/analyze", "/pro/vision")
            background_triggered = source_route in ("/pro/signal-candidates", "/pro/best-signal", "/pro/market-opportunities", "/pro/chart-data")
            record_api_call(
                provider="cache",
                request_type="advanced_analysis" if user_triggered else "background_poll",
                instrument=inst["td"],
                interval=interval,
                user_triggered=user_triggered,
                background_triggered=background_triggered,
                reason="cache hit",
                source_route=source_route
            )
        except Exception:
            pass
        return cached, cached_source

    key = _cache_key(interval, inst["td"])
    # Cooldown/failure metadata lives on its own key (adv_td_fail_*) so a TD
    # failure never overwrites the cached OHLC records on the data key, and a
    # successful yfinance fallback never wipes the failure timestamp (B4/B5).
    fail_key = _fail_key(interval, inst["td"])
    try:
        last = load_memory(fail_key, {}) or {}
    except Exception:
        last = {}
    last_attempt = _parse_iso(last.get("last_td_attempt"))
    can_try_td = not (last_attempt and (_utcnow() - last_attempt).total_seconds() < RETRY_COOLDOWN_SECONDS)

    df = source = None
    if free_data_only:
        log.debug("fetch_interval [FREE-DATA-ONLY] %s %s — skipping Twelve Data", interval, label)
        yf_period, yf_interval = _YF_CFG[interval]
        df, source = _yf_fetch(interval, yf_period, yf_interval, inst)
        if source == "yfinance" and inst["yf"].endswith("=F"):
            source = f"yfinance ({inst['yf']}, COMEX futures)"
    else:
        # Explicit Advanced Analysis: Twelve Data is REQUIRED.
        if not can_try_td:
            last_err = last.get("last_td_error") or "recently failed"
            if "apikey" in str(last_err).lower() or "api key" in str(last_err).lower():
                raise ConfigError(
                    f"Twelve Data is on cooldown after a credential failure: {last_err}. "
                    f"Advanced Analysis requires Twelve Data and cannot fall back to yfinance.",
                    details={"interval": interval, "last_error": last_err}
                )
            raise MarketDataError(
                f"Twelve Data is on cooldown after a recent error: {last_err}. "
                f"Advanced Analysis requires Twelve Data and cannot fall back to yfinance.",
                details={"interval": interval, "last_error": last_err}
            )
        try:
            df, source = _td_fetch(interval, outputsize, inst)
            try:
                save_memory(fail_key, {
                    "last_td_attempt": _iso(), "last_td_error": None,
                })
            except Exception:
                pass
        except Exception as e:
            td_reason = getattr(e, "message", str(e))
            try:
                save_memory(fail_key, {
                    "last_td_attempt": _iso(), "last_td_error": td_reason,
                })
            except Exception:
                pass
            raise

    if df is None or getattr(df, "empty", True):
        raise MarketDataError(f"{label} {interval} returned no usable data.",
                              details={"interval": interval, "source": source})

    # Record API call
    try:
        from .data_governance import record_api_call
        from flask import request
        source_route = request.path if (request and hasattr(request, "path")) else ""
        user_triggered = source_route in ("/pro/analyze", "/pro/vision")
        background_triggered = source_route in ("/pro/signal-candidates", "/pro/best-signal", "/pro/market-opportunities", "/pro/chart-data")
        record_api_call(
            provider="twelve_data" if "twelvedata" in str(source) else "yfinance",
            request_type="advanced_analysis" if user_triggered else "background_poll",
            instrument=inst["td"],
            interval=interval,
            user_triggered=user_triggered,
            background_triggered=background_triggered,
            reason=f"fetched fresh data via {source}",
            source_route=source_route
        )
    except Exception:
        pass

    try:
        save_memory(key, {
            "cached_at": _iso(), "records": _to_records(df),
            "source": source,
        })
    except Exception:
        pass
    return df, source


def get_live_price(symbol):
    """Current live quote for an instrument. Raises MarketDataError if
    unavailable — the caller must fall back to the last 1h close instead of
    fabricating a price."""
    inst = resolve_instrument(symbol)
    price_info = None
    if inst["quote_url"]:
        try:
            r = requests.get(inst["quote_url"], timeout=5)
            d = r.json()
            price = float(d["price"])
            price_info = {"price": price, "source": "gold-api.com", "time": _iso()}
        except Exception as e:
            raise MarketDataError(f"Live {inst['label']} quote unavailable: {e}")
    else:
        # No keyless spot URL -> yfinance fallback.
        try:
            import yfinance as yf
            import pandas as pd
            t = yf.Ticker(inst["yf"])
            # Fallback to history to get a real timestamp
            df_hist = t.history(period="1d", interval="1m")
            if not df_hist.empty:
                price = float(df_hist["Close"].iloc[-1])
                true_time = pd.Timestamp(df_hist.index[-1]).astimezone(timezone.utc).isoformat()
                price_info = {"price": price, "source": "yfinance", "time": true_time}
            else:
                raise MarketDataError(f"Live {inst['label']} quote unavailable: no yfinance history data")
        except Exception as e:
            raise MarketDataError(f"Live {inst['label']} quote unavailable: {e}")

    # Record API call
    try:
        from .data_governance import record_api_call
        from flask import request
        source_route = request.path if (request and hasattr(request, "path")) else ""
        user_triggered = source_route in ("/pro/analyze", "/pro/vision")
        background_triggered = source_route in ("/pro/signal-candidates", "/pro/best-signal", "/pro/market-opportunities", "/pro/chart-data")
        record_api_call(
            provider="gold_api" if "gold-api" in price_info["source"] else "yfinance",
            request_type="live_quote",
            instrument=inst["td"],
            interval=None,
            user_triggered=user_triggered,
            background_triggered=background_triggered,
            reason=f"fetched live price from {price_info['source']}",
            source_route=source_route
        )
    except Exception:
        pass

    return price_info


def get_market_context(symbol, free_data_only=False):
    """Fetch the multi-timeframe stack the Advanced engine reasons over.

    4h and 1h are non-negotiable (structure + bias); 1d is best-effort and, if
    unavailable, is reported in `warnings` rather than failing the whole
    analysis. Returns (frames, warnings)."""
    import concurrent.futures
    frames = {}
    warnings = []
    intervals = ("4h", "1h", "1d")

    def fetch_one(iv):
        if free_data_only:
            return fetch_interval(iv, outputsize=160 if iv != "1h" else 200,
                                  symbol=symbol, free_data_only=free_data_only)
        else:
            return fetch_interval(iv, outputsize=160 if iv != "1h" else 200,
                                  symbol=symbol)

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        futures = {executor.submit(fetch_one, iv): iv for iv in intervals}
        for future in concurrent.futures.as_completed(futures):
            iv = futures[future]
            try:
                df, src = future.result()
                results[iv] = (df, src, None)
            except Exception as e:
                results[iv] = (None, None, e)

    for iv in intervals:
        df, src, exc = results.get(iv, (None, None, None))
        if exc is not None:
            if iv in ("4h", "1h"):
                raise exc
            warnings.append(str(exc))
            frames[iv] = None
            continue

        if df is not None:
            stale, stale_detail = check_staleness(df, iv)
            if stale and stale_detail:
                warnings.append(stale_detail)
            fr = {"df": df, "source": src, "stale": stale}
            if "COMEX futures" in str(src):
                fr["source_detail"] = "futures"
            frames[iv] = fr

    return frames, warnings


def _td_warnings(frames, symbol):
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
            rec = load_memory(_fail_key(iv, symbol), {}) or {}
        except Exception:
            continue
        if rec.get("last_td_error"):
            out.append(
                f"{iv.upper()}: Twelve Data unavailable ({rec['last_td_error']}) — "
                f"analysis uses yfinance fallback.")
    return out


def market_context(symbol, free_data_only=False):
    """Multi-timeframe context + live quote.

    Returns (frames, quote, warnings). quote is a dict or None; when the live
    tick fails it is None and the failure lands in warnings (the engine falls
    back to the last 1h close rather than inventing a price)."""
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        frames_future = executor.submit(get_market_context, symbol, free_data_only)
        quote_future = executor.submit(get_live_price, symbol)
        
        frames, warnings = frames_future.result()
        try:
            quote = quote_future.result()
        except MarketDataError as e:
            quote = None
            warnings.append(str(e))
    
    warnings.extend(_td_warnings(frames, symbol=symbol))
    return frames, quote, warnings
