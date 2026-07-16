"""
Anchored Volume Profile — market-context engine for
AnchoredVolumeProfileMeanReversionStrategy (strategy_library.py).

Deliberately NOT a signal generator: this module only answers "where did
the market accept value, and where is price relative to that" — every
entry decision (location + structure + confirmation) lives in the
strategy class itself, per the user's spec.
"""
import pandas as pd
from datetime import timedelta


def find_impulse_anchor(df: pd.DataFrame, atr: float, swing_window: int = 3,
                         min_impulse_atr_mult: float = 3.0, lookback: int = 200):
    """
    Finds the swing pivot that begins the most recent still-intact
    impulsive move, to anchor the volume profile from.

    A pivot qualifies if price has since moved at least
    min_impulse_atr_mult * atr away from it in one direction AND hasn't
    closed back through it since (otherwise the "impulse" from that pivot
    has already been invalidated). Pivots are scanned most-recent-first
    so the anchor is always the pivot that starts the CURRENT leg, not
    some older one further back.

    Returns the anchor's timestamp (usable as df.loc[anchor:] on the
    original, un-truncated df), or None if no qualifying pivot is found.
    """
    if df is None or len(df) < swing_window * 2 + 10:
        return None

    window_df = df.tail(lookback) if len(df) > lookback else df
    highs = window_df["High"].values
    lows = window_df["Low"].values
    closes = window_df["Close"].values
    n = len(window_df)
    last_close = float(closes[-1])

    pivots = []
    for j in range(n - swing_window - 1, swing_window, -1):
        seg_h = highs[j - swing_window:j + swing_window + 1]
        if highs[j] == max(seg_h):
            pivots.append((j, float(highs[j]), "high"))
        seg_l = lows[j - swing_window:j + swing_window + 1]
        if lows[j] == min(seg_l):
            pivots.append((j, float(lows[j]), "low"))
    pivots.sort(key=lambda p: p[0], reverse=True)

    min_move = min_impulse_atr_mult * atr
    for j, price, kind in pivots:
        if kind == "low" and (last_close - price) >= min_move:
            if all(closes[k] >= price for k in range(j, n)):
                return window_df.index[j]
        if kind == "high" and (price - last_close) >= min_move:
            if all(closes[k] <= price for k in range(j, n)):
                return window_df.index[j]
    return None


def find_chart_anchor(df: pd.DataFrame, atr: float, swing_window: int = 3,
                       min_impulse_atr_mult: float = 3.0, lookback: int = 200,
                       max_age_hours: float = 36, fallback_bars: int = 100):
    """
    Display-only wrapper around find_impulse_anchor() — the strategy
    itself always calls find_impulse_anchor() directly and keeps its
    strict "real impulsive move" definition unchanged.

    An anchored volume profile is, by definition, supposed to stay
    pinned to a structural event rather than roll every candle — that's
    correct and intentional for trading logic. But on the chart, a
    quiet/choppy market can leave the same anchor in place for a very
    long time, which reads as "frozen" rather than "correctly anchored."
    If find_impulse_anchor() can't find a qualifying pivot at all, or
    the one it finds is older than max_age_hours, this falls back to
    anchoring from `fallback_bars` back instead, purely so the chart
    always shows a reasonably current profile.
    """
    anchor = find_impulse_anchor(df, atr, swing_window=swing_window,
                                  min_impulse_atr_mult=min_impulse_atr_mult, lookback=lookback)
    if anchor is not None and df.index[-1] - anchor <= timedelta(hours=max_age_hours):
        return anchor
    if len(df) > fallback_bars:
        return df.index[-fallback_bars]
    return df.index[0] if len(df) else None


def build_volume_profile(df: pd.DataFrame, anchor, num_bins: int = 40, value_area_pct: float = 0.70):
    """
    Builds a real volume profile anchored from `anchor` to the last bar
    in df. Each bar's volume is distributed across every price bin its
    High-Low range overlaps, weighted by the overlap width — not dumped
    entirely into one bin — for an accurate POC/value-area location.

    - POC: the single highest-volume bin (fair value / point of control).
    - Value area: expanded outward from the POC bin, each step adding
      whichever adjacent bin (above or below) carries more volume, until
      value_area_pct (standard convention: 70%) of total volume is
      enclosed — the standard market-profile value-area algorithm.
    - HVNs / LVNs: local peaks / troughs in the volume histogram.

    Returns None if there isn't enough data since the anchor to build a
    meaningful profile.
    """
    segment = df.loc[anchor:]
    if len(segment) < 5:
        return None

    lo = float(segment["Low"].min())
    hi = float(segment["High"].max())
    if hi <= lo:
        return None

    bin_size = (hi - lo) / num_bins
    bin_edges = [lo + i * bin_size for i in range(num_bins + 1)]
    bin_volumes = [0.0] * num_bins

    for _, row in segment.iterrows():
        b_lo, b_hi = float(row["Low"]), float(row["High"])
        vol = float(row.get("Volume", 0) or 0)
        if vol <= 0 or b_hi <= b_lo:
            continue
        bar_range = b_hi - b_lo
        first_bin = max(0, min(num_bins - 1, int((b_lo - lo) / bin_size)))
        last_bin = max(0, min(num_bins - 1, int((b_hi - lo) / bin_size)))
        for b in range(first_bin, last_bin + 1):
            overlap = max(0.0, min(b_hi, bin_edges[b + 1]) - max(b_lo, bin_edges[b]))
            bin_volumes[b] += vol * (overlap / bar_range)

    total_volume = sum(bin_volumes)
    if total_volume <= 0:
        return None

    poc_bin = max(range(num_bins), key=lambda b: bin_volumes[b])
    poc_price = (bin_edges[poc_bin] + bin_edges[poc_bin + 1]) / 2

    lo_b = hi_b = poc_bin
    cum_vol = bin_volumes[poc_bin]
    while cum_vol < total_volume * value_area_pct and (lo_b > 0 or hi_b < num_bins - 1):
        vol_below = bin_volumes[lo_b - 1] if lo_b > 0 else -1
        vol_above = bin_volumes[hi_b + 1] if hi_b < num_bins - 1 else -1
        if vol_above >= vol_below:
            hi_b += 1
            cum_vol += bin_volumes[hi_b]
        else:
            lo_b -= 1
            cum_vol += bin_volumes[lo_b]
    value_area_low = bin_edges[lo_b]
    value_area_high = bin_edges[hi_b + 1]

    mean_vol = total_volume / num_bins
    hvns, lvns = [], []
    for b in range(1, num_bins - 1):
        if b == poc_bin:
            continue
        v = bin_volumes[b]
        price = (bin_edges[b] + bin_edges[b + 1]) / 2
        if v > bin_volumes[b - 1] and v > bin_volumes[b + 1] and v > mean_vol:
            hvns.append(round(price, 2))
        if v < bin_volumes[b - 1] and v < bin_volumes[b + 1] and v < mean_vol * 0.5:
            lvns.append(round(price, 2))

    return {
        "anchor_time": str(anchor),
        "poc": round(poc_price, 2),
        "value_area_high": round(value_area_high, 2),
        "value_area_low": round(value_area_low, 2),
        "hvns": hvns,
        "lvns": lvns,
    }
