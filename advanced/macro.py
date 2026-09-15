"""
Macro & Intermarket Intelligence Module for Advanced Gold Bot.

Provides real-time DXY (US Dollar Index), US 10-Year Treasury Yield (nominal),
and Gold/Silver SMT (Smart Money Technique) divergence analysis.

All calculations:
- Are strictly deterministic and anti-look-ahead protected.
- Distinguish nominal yield from real yield.
- Never invent data or fabricate values if feeds are unavailable.
- Safely cache responses with a 5-minute TTL to respect provider rate limits.
"""
from datetime import datetime, timezone
import logging
import time
import pandas as pd
import numpy as np

log = logging.getLogger("advanced.macro")

# In-memory short-term cache for macro data
_MACRO_CACHE = {}
_CACHE_TTL_SEC = 300  # 5 minutes


def _fetch_ticker_history(ticker, period="5d", interval="1h"):
    """Fetch short OHLCV series for a macro ticker using yfinance safely."""
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
        df = t.history(period=period, interval=interval)
        if df is not None and not df.empty:
            return df
    except Exception as e:
        log.debug("Macro fetch failed for %s: %s", ticker, e)
    return None


def detect_smt_divergence(gold_df, silver_df, lookback=20):
    """Detect Smart Money Technique (SMT) divergence between Gold and Silver.

    Bullish SMT: Gold makes a Higher Low (HL) while Silver makes a Lower Low (LL)
    at key swing lows (institutions accumulating Gold while Silver gets swept).
    Bearish SMT: Gold makes a Lower High (LH) while Silver makes a Higher High (HH)
    at key swing highs (smart money distributing Gold).

    Returns dict with:
        type: "bullish" | "bearish" | "none"
        detail: str
        status: "ok" | "insufficient_data"
    """
    if gold_df is None or silver_df is None or len(gold_df) < lookback or len(silver_df) < lookback:
        return {
            "type": "none",
            "detail": "Insufficient historical data for SMT comparison",
            "status": "insufficient_data"
        }

    try:
        # Align closes
        g_closes = gold_df["Close"].iloc[-lookback:].values
        s_closes = silver_df["Close"].iloc[-lookback:].values

        # Find swing points using simple 3-bar local extrema
        def _swings(arr):
            highs, lows = [], []
            for i in range(1, len(arr) - 1):
                if arr[i] > arr[i-1] and arr[i] > arr[i+1]:
                    highs.append((i, arr[i]))
                if arr[i] < arr[i-1] and arr[i] < arr[i+1]:
                    lows.append((i, arr[i]))
            return highs, lows

        g_highs, g_lows = _swings(g_closes)
        s_highs, s_lows = _swings(s_closes)

        # Check Bullish SMT: last 2 swing lows
        if len(g_lows) >= 2 and len(s_lows) >= 2:
            g_prev_l, g_last_l = g_lows[-2][1], g_lows[-1][1]
            s_prev_l, s_last_l = s_lows[-2][1], s_lows[-1][1]
            # Gold HL + Silver LL
            if g_last_l > g_prev_l and s_last_l < s_prev_l:
                return {
                    "type": "bullish",
                    "detail": "Bullish SMT: Gold made a higher low while Silver made a lower low",
                    "status": "ok"
                }
            # Gold LL + Silver HL (Alternative bullish divergence)
            if g_last_l < g_prev_l and s_last_l > s_prev_l:
                return {
                    "type": "bullish",
                    "detail": "Bullish SMT: Silver held higher low while Gold swept lower low",
                    "status": "ok"
                }

        # Check Bearish SMT: last 2 swing highs
        if len(g_highs) >= 2 and len(s_highs) >= 2:
            g_prev_h, g_last_h = g_highs[-2][1], g_highs[-1][1]
            s_prev_h, s_last_h = s_highs[-2][1], s_highs[-1][1]
            # Gold LH + Silver HH
            if g_last_h < g_prev_h and s_last_h > s_prev_h:
                return {
                    "type": "bearish",
                    "detail": "Bearish SMT: Gold made a lower high while Silver made a higher high",
                    "status": "ok"
                }
            # Gold HH + Silver LH
            if g_last_h > g_prev_h and s_last_h < s_prev_h:
                return {
                    "type": "bearish",
                    "detail": "Bearish SMT: Gold made higher high while Silver lagged with lower high",
                    "status": "ok"
                }

        return {
            "type": "none",
            "detail": "No SMT divergence between Gold and Silver",
            "status": "ok"
        }
    except Exception as e:
        log.debug("SMT calculation error: %s", e)
        return {"type": "none", "detail": f"SMT error: {e}", "status": "insufficient_data"}


def analyze_dxy(df):
    """Analyze US Dollar Index (DXY) trend, momentum, and Gold bias."""
    if df is None or len(df) < 5:
        return {
            "status": "unavailable",
            "price": None,
            "change_pct": None,
            "trend": "neutral",
            "bias_for_gold": "neutral",
            "source": "unavailable",
            "interpretation": "DXY data unavailable"
        }

    closes = df["Close"].astype(float)
    price = round(float(closes.iloc[-1]), 2)
    prev = float(closes.iloc[-2]) if len(closes) >= 2 else price
    change_pct = round((price - prev) / prev * 100, 2) if prev else 0.0

    # Fast 8 vs 21 EMA trend
    ema8 = float(closes.ewm(span=8, adjust=False).mean().iloc[-1])
    ema21 = float(closes.ewm(span=21, adjust=False).mean().iloc[-1])

    if ema8 > ema21 and change_pct > -0.1:
        trend = "bullish"
        gold_bias = "bearish"  # Dollar strength is headwind for Gold
        interp = f"DXY {price} ({change_pct:+.2f}%) in bullish trend (headwind for Gold)"
    elif ema8 < ema21 and change_pct < 0.1:
        trend = "bearish"
        gold_bias = "bullish"  # Dollar weakness is tailwind for Gold
        interp = f"DXY {price} ({change_pct:+.2f}%) in bearish trend (tailwind for Gold)"
    else:
        trend = "neutral"
        gold_bias = "neutral"
        interp = f"DXY {price} ({change_pct:+.2f}%) consolidating"

    return {
        "status": "ok",
        "price": price,
        "change_pct": change_pct,
        "trend": trend,
        "bias_for_gold": gold_bias,
        "source": "DX-Y.NYB",
        "interpretation": interp
    }


def analyze_us10y(df):
    """Analyze US 10-Year Treasury Yield (nominal) momentum and Gold bias."""
    if df is None or len(df) < 5:
        return {
            "status": "unavailable",
            "nominal_yield": None,
            "change_bp": None,
            "trend": "flat",
            "bias_for_gold": "neutral",
            "real_yield_status": "unavailable (nominal 10Y only)",
            "source": "unavailable",
            "interpretation": "US10Y yield data unavailable"
        }

    closes = df["Close"].astype(float)
    cur_yield = round(float(closes.iloc[-1]), 3)
    prev_yield = float(closes.iloc[-2]) if len(closes) >= 2 else cur_yield
    change_bp = round((cur_yield - prev_yield) * 100, 1)  # 0.01% = 1 bp

    # Fast 8 vs 21 EMA trend
    ema8 = float(closes.ewm(span=8, adjust=False).mean().iloc[-1])
    ema21 = float(closes.ewm(span=21, adjust=False).mean().iloc[-1])

    if ema8 > ema21 and change_bp > -1.0:
        trend = "rising"
        gold_bias = "bearish"  # Rising yields increase opportunity cost of holding non-yielding Gold
        interp = f"US10Y {cur_yield}% ({change_bp:+.1f} bps) rising (headwind for Gold)"
    elif ema8 < ema21 and change_bp < 1.0:
        trend = "falling"
        gold_bias = "bullish"  # Falling yields decrease opportunity cost of Gold
        interp = f"US10Y {cur_yield}% ({change_bp:+.1f} bps) falling (tailwind for Gold)"
    else:
        trend = "flat"
        gold_bias = "neutral"
        interp = f"US10Y {cur_yield}% ({change_bp:+.1f} bps) steady"

    return {
        "status": "ok",
        "nominal_yield": cur_yield,
        "change_bp": change_bp,
        "trend": trend,
        "bias_for_gold": gold_bias,
        "real_yield_status": "unavailable (nominal 10Y only)",
        "source": "^TNX",
        "interpretation": interp
    }


def fetch_macro_context(gold_df=None):
    """Fetch and assemble the complete Macro & Intermarket context.

    Returns dict with:
        dxy: dict
        us10y: dict
        smt: dict
        macro_bias: "bullish" | "bearish" | "neutral"
        summary: str
        timestamp: str
    """
    now = time.time()
    if _MACRO_CACHE.get("data") and (now - _MACRO_CACHE.get("time", 0)) < _CACHE_TTL_SEC:
        cached = dict(_MACRO_CACHE["data"])
        # Update SMT if fresh gold_df is passed
        if gold_df is not None and not gold_df.empty:
            si_df = _MACRO_CACHE.get("si_df")
            if si_df is not None:
                cached["smt"] = detect_smt_divergence(gold_df, si_df)
        return cached

    # Fetch macro ticker frames
    dxy_df = _fetch_ticker_history("DX-Y.NYB", period="5d", interval="1h")
    tnx_df = _fetch_ticker_history("^TNX", period="5d", interval="1h")
    si_df = _fetch_ticker_history("SI=F", period="5d", interval="1h")

    dxy_res = analyze_dxy(dxy_df)
    tnx_res = analyze_us10y(tnx_df)
    smt_res = detect_smt_divergence(gold_df, si_df) if gold_df is not None and si_df is not None else {
        "type": "none", "detail": "Silver data unavailable for SMT", "status": "unavailable"
    }

    # Aggregate Macro Bias
    bull_votes = (1 if dxy_res["bias_for_gold"] == "bullish" else 0) + \
                 (1 if tnx_res["bias_for_gold"] == "bullish" else 0) + \
                 (1 if smt_res["type"] == "bullish" else 0)
    bear_votes = (1 if dxy_res["bias_for_gold"] == "bearish" else 0) + \
                 (1 if tnx_res["bias_for_gold"] == "bearish" else 0) + \
                 (1 if smt_res["type"] == "bearish" else 0)

    if bull_votes >= 2 and bull_votes > bear_votes:
        macro_bias = "bullish"
    elif bear_votes >= 2 and bear_votes > bull_votes:
        macro_bias = "bearish"
    else:
        macro_bias = "neutral"

    # Construct human-readable summary
    parts = []
    if dxy_res["status"] == "ok":
        parts.append(f"DXY {dxy_res['price']} ({dxy_res['change_pct']:+.2f}%, {dxy_res['trend']})")
    if tnx_res["status"] == "ok":
        parts.append(f"US10Y {tnx_res['nominal_yield']}% ({tnx_res['trend']})")
    if smt_res.get("type") and smt_res["type"] != "none":
        parts.append(f"SMT: {smt_res['detail']}")

    summary = " · ".join(parts) if parts else "Macro data unavailable or neutral"

    res = {
        "dxy": dxy_res,
        "us10y": tnx_res,
        "smt": smt_res,
        "macro_bias": macro_bias,
        "summary": summary,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }

    _MACRO_CACHE["data"] = res
    _MACRO_CACHE["si_df"] = si_df
    _MACRO_CACHE["time"] = now

    return res
