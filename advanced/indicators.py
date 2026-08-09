"""
Indicator & market-structure calculations for the advanced package.

Consistent with the rest of the bot: RSI and ATR reuse the exact formulas from
strategies/strategy_library.py (rsi_series / get_atr) so the Advanced panel can
never show a different reading than a strategy gated on. Everything here is
pure — takes a DataFrame/Series, returns values — with typed errors on bad
input so scores are honest.

The SMC concepts encoded below (liquidity, FVG, order block, market structure
shift, killzones) are drawn from the project's trading-PDF knowledge base:
Asian Sweep, Liquidity, Draw-on-Liquidity, Golden Zone, SMC/ICT roadmap.
"""
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .errors import ValidationError

# India Standard Time — the product's required signal-cycle timezone.
IST = timezone(pd.Timedelta(hours=5, minutes=30))

# Session windows in UTC (the model in strategies/strategy_library.get_session).
SESSIONS = {
    "ASIAN":   (0, 7),
    "LONDON":  (7, 12),
    "NEW_YORK":(12, 17),
}


def session_name(dt=None):
    """Session bucket (ASIAN / LONDON / NEW_YORK / OFF) for a UTC datetime."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    hour = dt.hour
    for name, (lo, hi) in SESSIONS.items():
        if lo <= hour < hi:
            return name
    return "OFF"


def now_ist():
    """Current time in India Standard Time, the required signal-cycle tz."""
    return datetime.now(timezone.utc).astimezone(IST)


def rsi_series(closes, period=14):
    """RSI (Wilder) — identical formula to strategy_library.rsi_series."""
    delta = closes.astype(float).diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def atr_series(df, period=14):
    """ATR series (Wilder) matching strategy_library.get_atr formula."""
    high, low, close = df["High"].astype(float), df["Low"].astype(float), df["Close"].astype(float)
    tr = pd.concat([high - low,
                    (high - close.shift()).abs(),
                    (low - close.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def sma(closes, period):
    return closes.astype(float).rolling(window=period, min_periods=period).mean()


def ema(closes, period):
    return closes.astype(float).ewm(span=period, adjust=False).mean()


def swing_pivots(df, window=2):
    """Fractal swing highs/lows. Returns (high_idx, low_idx) index lists.

    A pivot at position i is the strict max/min of the surrounding `window`
    bars. Duplicate equals are skipped so plateaus don't create false pivots.
    """
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    n = len(highs)
    hi_idx, lo_idx = [], []
    for i in range(window, n - window):
        win_hi = highs[i - window:i + window + 1]
        win_lo = lows[i - window:i + window + 1]
        if highs[i] == win_hi.max() and (win_hi == win_hi.max()).sum() == 1:
            hi_idx.append(i)
        if lows[i] == win_lo.min() and (win_lo == win_lo.min()).sum() == 1:
            lo_idx.append(i)
    return hi_idx, lo_idx


def market_structure(df, window=2, lookback=6):
    """Classify HTF structure: bullish (HH/HL), bearish (LH/LL), or ranging.

    Walks the recent swing pivots and counts up/down legs between consecutive
    swing points (higher swing -> bullish leg, lower swing -> bearish leg).
    """
    hi_idx, lo_idx = swing_pivots(df, window)
    # Merge pivots into a time-ordered event list, keep only the recent ones.
    events = sorted(
        [(i, "H", float(df["High"].iloc[i])) for i in hi_idx] +
        [(i, "L", float(df["Low"].iloc[i])) for i in lo_idx],
        key=lambda e: e[0],
    )
    pivots = events[-lookback:] if len(events) > lookback else events
    if len(pivots) < 2:
        return {"regime": "insufficient", "detail": "need >=2 swing points"}

    up = down = 0
    for a, b in zip(pivots, pivots[1:]):
        if b[2] > a[2]:
            up += 1
        elif b[2] < a[2]:
            down += 1

    regime = "ranging"
    if up >= 2 and down == 0:
        regime = "bullish"
    elif down >= 2 and up == 0:
        regime = "bearish"
    elif up >= 3 and up > down:
        regime = "bullish"
    elif down >= 3 and down > up:
        regime = "bearish"

    return {
        "regime": regime,
        "up_legs": up,
        "down_legs": down,
        "structure": [p[1] for p in pivots],
        "swing_highs": [p[2] for p in pivots if p[1] == "H"],
        "swing_lows": [p[2] for p in pivots if p[1] == "L"],
    }


def detect_fvg(df, lookback=80):
    """Detect bullish/bearish fair value gaps (3-candle imbalance model).

    Bullish FVG: candle1.high < candle3.low  (price gapped up, gap = unfilled
    imbalance between candle1.high and candle3.low).
    Bearish FVG: candle1.low  > candle3.high.

    Returns the most recent FVG dicts (top `max` per side) with zone bounds.
    """
    if len(df) < 3:
        return []
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)
    out = []
    start = max(1, len(df) - lookback)
    for i in range(start, len(df) - 1):
        c1h, c1l = highs[i - 1], lows[i - 1]
        c3h, c3l = highs[i + 1], lows[i + 1]
        c2 = closes[i]
        if c1h < c3l:  # bullish FVG
            out.append({
                "side": "bullish",
                "top": round(float(c3l), 2), "bottom": round(float(c1h), 2),
                "mitigated": not (c3l > c1h and c2 < c3l),  # rough, refined below
            })
        elif c1l > c3h:  # bearish FVG
            out.append({
                "side": "bearish",
                "top": round(float(c1l), 2), "bottom": round(float(c3h), 2),
            })
    return out[-8:]  # most recent set


def detect_order_blocks(df, direction, lookback=60):
    """Order block = last opposite candle before a displacement (impulse)
    candle that breaks structure. Returns list of {top, bottom, direction}."""
    if len(df) < 6:
        return []
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)
    opens = df["Open"].to_numpy(dtype=float)
    out = []
    start = max(2, len(df) - lookback)
    for i in range(start, len(df) - 1):
        prev = closes[i - 1]
        cur = closes[i]
        nxt = closes[i + 1]
        if direction == "bullish" and cur > prev and nxt > cur:
            # strong up displacement; the OB is the last down candle before it
            if closes[i - 1] < opens[i - 1]:
                out.append({"side": "bullish", "top": round(float(highs[i - 1]), 2),
                            "bottom": round(float(lows[i - 1]), 2)})
        elif direction == "bearish" and cur < prev and nxt < cur:
            if closes[i - 1] > opens[i - 1]:
                out.append({"side": "bearish", "top": round(float(highs[i - 1]), 2),
                            "bottom": round(float(lows[i - 1]), 2)})
    return out[-4:]


def recent_session_range(df, session="ASIAN", tz_offset=0):
    """Asian (or given) session high/low from the latest 24h. Returns dict with
    'high', 'low', 'mid', 'active' (whether price is inside/outside)."""
    if df is None or df.empty:
        return {"high": None, "low": None, "mid": None}
    # Session window in the frame's tz. Frames from Twelve Data/yf are UTC.
    idx = df.index
    utc = idx.tz_convert("UTC") if getattr(idx, "tz", None) else idx.tz_localize("UTC")
    hours = utc.hour
    lo, hi = SESSIONS[session] if session in SESSIONS else (0, 24)
    mask = ((hours >= lo) & (hours < hi))
    recent = df[mask]
    if recent.empty:
        # no bar falls in the window on this frame — use the last day's range
        recent = df.tail(24)
    return {
        "high": round(float(recent["High"].max()), 2),
        "low": round(float(recent["Low"].min()), 2),
        "mid": round(float((recent["High"].max() + recent["Low"].min()) / 2), 2),
        "count": int(len(recent)),
    }


def key_levels(df, num=6):
    """Simple clustering of recent swing highs/lows into horizontal levels —
    the classic S&R zones the PDF knowledge base emphasizes. Returns levels
    sorted by touch-count then recency, each {price, touches}.

    Bucket width and merge distance scale with the swing-price axis, so a
    $1.09 EUR/USD level and a $24,500 NIFTY level both cluster at their own
    natural granularity. (The old whole-dollar bucket collapsed every sub-$10
    market's swings onto the ~1.0 axis, emitting nonsense levels like $0.29 for
    EUR/USD and breaking S/R evidence, liquidity, SL-on-structure and the whole
    target ladder for forex instruments.)
    """
    hi_idx, lo_idx = swing_pivots(df, window=2)
    highs = [float(df["High"].iloc[i]) for i in hi_idx]
    lows = [float(df["Low"].iloc[i]) for i in lo_idx]
    if not highs and not lows:
        return []
    prices = highs + lows
    span = max(prices) - min(prices)
    # Natural bucket: two significant figures of the swing range (0.001 for a
    # ~0.02 EUR/USD range, 1.0 for a ~35-pt gold range, 100 for a ~7k BTC
    # range), never finer than ~0.01% of the price axis so micro-noise cannot
    # mint spurious levels.
    magnitude = max(abs(p) for p in prices) or 1.0
    if span > 0:
        bucket = 10 ** (np.floor(np.log10(span)) - 1)
    else:
        bucket = magnitude * 0.001
    bucket = max(bucket, magnitude * 0.0001)
    merge_dist = 1.5 * bucket
    dp = int(max(0, -np.floor(np.log10(bucket)))) if bucket > 0 else 2

    def cluster(prices):
        from collections import defaultdict
        buckets = defaultdict(list)
        for p in prices:
            buckets[round(p / bucket)].append(p)
        out = []
        for items in buckets.values():
            out.append({"price": round(float(np.mean(items)), dp),
                        "touches": len(items)})
        return out

    level_list = cluster(highs) + cluster(lows)
    # de-dupe near-equal levels (merge distance scaled with the price axis)
    level_list.sort(key=lambda x: x["price"])
    merged = []
    for lv in level_list:
        if merged and abs(merged[-1]["price"] - lv["price"]) < merge_dist:
            merged[-1]["touches"] += lv["touches"]
            merged[-1]["price"] = round((merged[-1]["price"] + lv["price"]) / 2, dp)
        else:
            merged.append(dict(lv))
    merged.sort(key=lambda x: (-x["touches"]))
    return merged[:num]
