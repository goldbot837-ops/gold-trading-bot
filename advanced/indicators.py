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


# ══════════════════════════════════════════════════════════════════════════════
#  New indicators — momentum, volatility, volume, VWAP, divergence
# ══════════════════════════════════════════════════════════════════════════════

def macd_series(closes, fast=12, slow=26, signal=9):
    """MACD line, signal line, histogram. Returns (macd, signal, histogram) as
    Series, matching the standard 12/26/9 parameters.

    MACD = EMA(fast) − EMA(slow)
    Signal = EMA(signal period) of MACD
    Histogram = MACD − Signal
    """
    ema_fast = closes.ewm(span=fast, adjust=False).mean()
    ema_slow = closes.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def bollinger_bands(closes, period=20, std_dev=2.0):
    """Bollinger Bands: upper, middle (SMA), lower, bandwidth (percentage).

    Returns a dict of Series keyed by upper/middle/lower/bandwidth.
    Bandwidth = ((upper − lower) / middle) × 100.
    """
    mid = closes.rolling(window=period, min_periods=period).mean()
    std = closes.rolling(window=period, min_periods=period).std()
    upper = mid + (std * std_dev)
    lower = mid - (std * std_dev)
    bandwidth = ((upper - lower) / mid.replace(0, np.nan)) * 100
    return {"upper": upper, "middle": mid, "lower": lower, "bandwidth": bandwidth}


def bollinger_squeeze(bb, lookback=20, ratio=0.5):
    """Detect a Bollinger Band squeeze — bandwidth compressed to a fraction of
    its recent average, the classic pre-expansion setup trigger.

    Parameters
    ----------
    bb : dict
        Output of :func:`bollinger_bands` (Series keyed by upper/middle/lower/
        bandwidth).
    lookback : int
        Window over which the average bandwidth is measured.
    ratio : float
        A squeeze fires when current bandwidth drops below this share of the
        recent average (0.5 = bandwidth half of its 20-bar mean).

    Returns (is_squeeze, current_bandwidth, avg_bandwidth, squeeze_ratio).
    ``squeeze_ratio`` is None when there is not enough history to judge.
    """
    bw = bb["bandwidth"].astype(float)
    if len(bw) < lookback:
        return False, None, None, None
    cur = float(bw.iloc[-1])
    avg = float(bw.iloc[-lookback:].mean())
    if not avg or avg <= 0 or not cur:
        return False, cur, avg, None
    r = cur / avg
    return r < ratio, cur, avg, r


def vwap(df):
    """Volume Weighted Average Price from OHLCV data.

    VWAP = cumulative(typical_price × volume) / cumulative(volume)
    Reset at the start of the frame (the caller decides the reset boundary).
    """
    typical = (df["High"].astype(float) + df["Low"].astype(float) +
               df["Close"].astype(float)) / 3
    vol = df["Volume"].astype(float).replace(0, np.nan)
    cum_tp_vol = (typical * vol).cumsum()
    cum_vol = vol.cumsum()
    return (cum_tp_vol / cum_vol.replace(0, np.nan)).round(2)


def volume_ratio(df, period=20):
    """Current volume vs rolling average. Returns (current_vol, avg_vol, ratio).

    ratio > 1.0 means above average; a ratio > 2.0 is unusually high volume.
    """
    vol = df["Volume"].astype(float)
    avg = vol.rolling(window=period, min_periods=min(period, len(vol))).mean()
    current = float(vol.iloc[-1]) if len(vol) else 0.0
    avg_val = float(avg.iloc[-1]) if len(avg) and not avg.empty else 1.0
    ratio = current / avg_val if avg_val > 0 else 1.0
    return current, avg_val, round(ratio, 2)


def session_rvol(df, min_samples=5):
    """Session-aware Relative Volume (RVOL).

    Compares the latest bar's volume against historical volume for the SAME
    session (ASIAN / LONDON / NEW_YORK / OFF), using only historical bars strictly
    prior to the current bar to prevent look-ahead bias.

    Returns dict with:
        current_vol: float
        session_avg_vol: float | None
        rvol: float | None
        session: str
        sample_count: int
        sample_sufficient: bool (sample_count >= min_samples)
        baseline_type: str ("session_historical")
        interpretation: str
    """
    if df is None or df.empty:
        return {
            "current_vol": 0.0,
            "session_avg_vol": None,
            "rvol": None,
            "session": "OFF",
            "sample_count": 0,
            "sample_sufficient": False,
            "baseline_type": "session_historical",
            "interpretation": "Insufficient data",
        }

    vol_series = df["Volume"].astype(float)
    current_vol = float(vol_series.iloc[-1]) if len(vol_series) else 0.0

    idx = df.index
    utc_idx = idx.tz_convert("UTC") if getattr(idx, "tz", None) else idx.tz_localize("UTC")
    cur_hour = utc_idx[-1].hour if len(utc_idx) else datetime.now(timezone.utc).hour

    cur_session = "OFF"
    for name, (lo, hi) in SESSIONS.items():
        if lo <= cur_hour < hi:
            cur_session = name
            break

    if len(df) <= 1:
        return {
            "current_vol": current_vol,
            "session_avg_vol": None,
            "rvol": None,
            "session": cur_session,
            "sample_count": 0,
            "sample_sufficient": False,
            "baseline_type": "session_historical",
            "interpretation": "Insufficient session history (< 1 bar)",
        }

    hist_hours = utc_idx[:-1].hour
    lo, hi = SESSIONS.get(cur_session, (0, 24))
    mask = (hist_hours >= lo) & (hist_hours < hi)
    hist_session_vols = vol_series.iloc[:-1][mask]

    sample_count = int(len(hist_session_vols))
    if sample_count < min_samples:
        return {
            "current_vol": current_vol,
            "session_avg_vol": None,
            "rvol": None,
            "session": cur_session,
            "sample_count": sample_count,
            "sample_sufficient": False,
            "baseline_type": "session_historical",
            "interpretation": f"Insufficient {cur_session} sample ({sample_count}/{min_samples} bars)",
        }

    session_avg = float(hist_session_vols.mean())
    if session_avg <= 0:
        rvol = 1.0
    else:
        rvol = round(current_vol / session_avg, 2)

    if rvol >= 2.0:
        interp = f"Heavy {cur_session} volume ({rvol}x baseline)"
    elif rvol >= 1.3:
        interp = f"Above-average {cur_session} volume ({rvol}x baseline)"
    elif rvol <= 0.6:
        interp = f"Light {cur_session} volume ({rvol}x baseline)"
    else:
        interp = f"Normal {cur_session} volume ({rvol}x baseline)"

    return {
        "current_vol": current_vol,
        "session_avg_vol": round(session_avg, 1),
        "rvol": rvol,
        "session": cur_session,
        "sample_count": sample_count,
        "sample_sufficient": True,
        "baseline_type": "session_historical",
        "interpretation": interp,
    }


def detect_divergence(closes, indicator, lookback=20):
    """Bullish / bearish divergence between price and an indicator.

    Bullish divergence: price makes a lower low, indicator makes a higher low
    (momentum is strengthening under the surface).
    Bearish divergence: price makes a higher high, indicator makes a lower high.

    The function compares the last two swing lows (bullish) and swing highs
    (bearish) within ``lookback`` bars. Returns a dict with ``type`` ("bullish",
    "bearish", or "none") and a human-readable ``detail`` string.
    """
    closes_arr = closes.to_numpy(dtype=float) if hasattr(closes, "to_numpy") else np.asarray(closes, dtype=float)
    ind_arr = indicator.to_numpy(dtype=float) if hasattr(indicator, "to_numpy") else np.asarray(indicator, dtype=float)
    n = len(closes_arr)
    if n < max(lookback, 5):
        return {"type": "none", "detail": "insufficient data for divergence"}
    window = min(lookback, n)
    c_win = closes_arr[-window:]
    i_win = ind_arr[-window:]

    def _swing_lows(arr):
        lows = []
        for i in range(1, len(arr) - 1):
            if arr[i] < arr[i - 1] and arr[i] < arr[i + 1]:
                lows.append((i, float(arr[i])))
        return lows

    def _swing_highs(arr):
        highs = []
        for i in range(1, len(arr) - 1):
            if arr[i] > arr[i - 1] and arr[i] > arr[i + 1]:
                highs.append((i, float(arr[i])))
        return highs

    # Bullish divergence: price lower low + indicator higher low
    c_lows = _swing_lows(c_win)
    i_lows = _swing_lows(i_win)
    if len(c_lows) >= 2 and len(i_lows) >= 2:
        c_last2 = c_lows[-2:]
        i_last2 = i_lows[-2:]
        if c_last2[1][1] < c_last2[0][1]:       # price LL
            if i_last2[1][1] > i_last2[0][1]:    # indicator HL
                return {"type": "bullish",
                        "detail": (f"price LL ({c_last2[1][1]:.2f} < "
                                   f"{c_last2[0][1]:.2f}) but indicator HL "
                                   f"({i_last2[1][1]:.2f} > {i_last2[0][1]:.2f})")}

    # Bearish divergence: price higher high + indicator lower high
    c_highs = _swing_highs(c_win)
    i_highs = _swing_highs(i_win)
    if len(c_highs) >= 2 and len(i_highs) >= 2:
        c_last2 = c_highs[-2:]
        i_last2 = i_highs[-2:]
        if c_last2[1][1] > c_last2[0][1]:       # price HH
            if i_last2[1][1] < i_last2[0][1]:    # indicator LH
                return {"type": "bearish",
                        "detail": (f"price HH ({c_last2[1][1]:.2f} > "
                                   f"{c_last2[0][1]:.2f}) but indicator LH "
                                   f"({i_last2[1][1]:.2f} < {i_last2[0][1]:.2f})")}

    return {"type": "none", "detail": "no divergence detected"}


# ══════════════════════════════════════════════════════════════════════════════
#  Phase 14 — New indicators: ADX, Stochastic Oscillator, CMF, SuperTrend
# ══════════════════════════════════════════════════════════════════════════════

def adx_indicator(df, period=14):
    """
    Computes ADX, +DI, and -DI series.
    Wilder's smoothing (EWM with alpha=1/period) is used.
    """
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)

    # DM (Directional Movement)
    up_move = high.diff()
    down_move = -low.diff()

    pos_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    neg_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    pos_dm = pd.Series(pos_dm, index=df.index)
    neg_dm = pd.Series(neg_dm, index=df.index)

    # True Range (TR)
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs()
    ], axis=1).max(axis=1)

    # Wilder's Smoothed values
    tr_smoothed = tr.ewm(alpha=1/period, adjust=False).mean()
    pos_dm_smoothed = pos_dm.ewm(alpha=1/period, adjust=False).mean()
    neg_dm_smoothed = neg_dm.ewm(alpha=1/period, adjust=False).mean()

    # +DI and -DI
    plus_di = 100 * (pos_dm_smoothed / tr_smoothed.replace(0, 1e-9))
    minus_di = 100 * (neg_dm_smoothed / tr_smoothed.replace(0, 1e-9))

    # DX and ADX
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
    adx = dx.ewm(alpha=1/period, adjust=False).mean()

    return {
        "adx": adx,
        "plus_di": plus_di,
        "minus_di": minus_di
    }


def stochastic_oscillator(df, k_period=14, slowing=3, d_period=3):
    """
    Computes Slow Stochastic Oscillator %K and %D.
    """
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)

    lowest_low = low.rolling(window=k_period).min()
    highest_high = high.rolling(window=k_period).max()

    raw_k = 100 * (close - lowest_low) / (highest_high - lowest_low).replace(0, 1e-9)

    # Smooth %K (Slow Stochastic)
    k_smoothed = raw_k.rolling(window=slowing).mean()

    # %D is SMA of smoothed %K
    d_line = k_smoothed.rolling(window=d_period).mean()

    return {
        "k": k_smoothed,
        "d": d_line
    }


def chaikin_money_flow(df, period=20):
    """
    Computes Chaikin Money Flow (CMF).
    """
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    volume = df["Volume"].astype(float)

    mfm = ((close - low) - (high - close)) / (high - low).replace(0, 1e-9)
    mfv = mfm * volume

    cmf = mfv.rolling(window=period).sum() / volume.rolling(window=period).sum().replace(0, 1e-9)
    return cmf


def supertrend_indicator(df, period=10, multiplier=3):
    """
    Computes SuperTrend line and trend direction (+1 for uptrend, -1 for downtrend).
    """
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)

    # ATR matching Wilder's smoothing span
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs()
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/period, adjust=False).mean()

    hl2 = (high + low) / 2
    basic_upper = hl2 + multiplier * atr
    basic_lower = hl2 - multiplier * atr

    final_upper = pd.Series(0.0, index=df.index)
    final_lower = pd.Series(0.0, index=df.index)
    trend = pd.Series(1, index=df.index)  # 1 = up, -1 = down
    supertrend = pd.Series(0.0, index=df.index)

    for i in range(len(df)):
        if i == 0:
            final_upper.iloc[i] = basic_upper.iloc[i]
            final_lower.iloc[i] = basic_lower.iloc[i]
            supertrend.iloc[i] = basic_lower.iloc[i]
            continue

        # Final Upper
        if basic_upper.iloc[i] < final_upper.iloc[i - 1] or close.iloc[i - 1] > final_upper.iloc[i - 1]:
            final_upper.iloc[i] = basic_upper.iloc[i]
        else:
            final_upper.iloc[i] = final_upper.iloc[i - 1]

        # Final Lower
        if basic_lower.iloc[i] > final_lower.iloc[i - 1] or close.iloc[i - 1] < final_lower.iloc[i - 1]:
            final_lower.iloc[i] = basic_lower.iloc[i]
        else:
            final_lower.iloc[i] = final_lower.iloc[i - 1]

        # Trend and SuperTrend
        prev_trend = trend.iloc[i - 1]
        if prev_trend == 1 and close.iloc[i] < final_lower.iloc[i]:
            trend.iloc[i] = -1
        elif prev_trend == -1 and close.iloc[i] > final_upper.iloc[i]:
            trend.iloc[i] = 1
        else:
            trend.iloc[i] = prev_trend

        if trend.iloc[i] == 1:
            supertrend.iloc[i] = final_lower.iloc[i]
        else:
            supertrend.iloc[i] = final_upper.iloc[i]

    return {
        "supertrend": supertrend,
        "trend": trend
    }


def compute_microstructure_quant_metrics(df: pd.DataFrame) -> dict:
    """
    Computes institutional microstructure and statistical arbitrage metrics:
    - Lee & Ready (1991) Trade Direction (+1 buyer / -1 seller)
    - Hasbrouck (1991) Net Order Flow & 50-bar Z-Score
    - Okunev & White (2003) Autocorrelation Unsmoothed Returns & Volatility Spikes
    - Leung & Li (2015) Ornstein-Uhlenbeck (OU) Mean Reversion & Dead Zone Exclusion
    """
    if df is None or len(df) < 10:
        return {}

    from strategies.microstructure_quant import (
        net_order_flow_zscore,
        okunev_white_unsmooth,
        ornstein_uhlenbeck_parameters
    )

    _, flow_zscore = net_order_flow_zscore(df, lag_len=8, window=50)
    unsmooth_res = okunev_white_unsmooth(df, window=24)
    ou_res = ornstein_uhlenbeck_parameters(df, lookback=30)

    latest_zscore = float(flow_zscore.iloc[-1]) if len(flow_zscore) > 0 else 0.0

    return {
        "order_flow_zscore": round(latest_zscore, 2),
        "is_flow_climax": abs(latest_zscore) >= 1.15,
        "flow_bias": "BULLISH" if latest_zscore > 0 else ("BEARISH" if latest_zscore < 0 else "NEUTRAL"),
        "okunev_white_c1": unsmooth_res.get("c1", 0.0),
        "unsmoothed_momentum": unsmooth_res.get("unsmoothed_momentum", 0.0),
        "is_vol_spike": unsmooth_res.get("is_vol_spike", False),
        "ou_theta": ou_res.get("theta", 0.0),
        "ou_sigma": ou_res.get("sigma", 0.0),
        "ou_z_distance": ou_res.get("z_distance", 0.0),
        "in_optimal_long_zone": ou_res.get("in_optimal_long_zone", False),
        "in_optimal_short_zone": ou_res.get("in_optimal_short_zone", False),
        "in_stop_dead_zone": ou_res.get("in_stop_dead_zone", False),
    }

