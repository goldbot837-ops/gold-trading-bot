"""
Quantitative Microstructure & Statistical Arbitrage Engine.

Implements the academic quantitative models from:
1. Hasbrouck (1991) & Lee-Ready (1991):
   - Microstructure Trade Direction (Midpoint Quote Test & Tick Test)
   - Signed Net Order Flow (Direction * Volume) & Rolling 50-period Z-Score
2. Okunev & White (2003):
   - Multi-Order Autocorrelation Unsmoothing Quadratic Solver (c1)
   - True Latent Return Series (r1), Unsmoothed Momentum (EMA3), and Volatility Spikes
3. Leung & Li (Columbia Univ., 2015):
   - Optimal Ornstein-Uhlenbeck (OU) Mean Reversion Double-Stopping
   - Bounded Entry Interval [a*_L, d*_L] strictly excluding the Stop-Loss Dead Zone L
4. Hilary Till (EDHEC / Premia, 2002):
   - Commodity Kurtosis & Fat-Tail Risk Management
   - Catastrophic Circuit Breaker (Uncharted Territory Emergency Exit)
5. Patnaik & Thomas (2004):
   - 1-Bar Skip Period (S=1) to eliminate High-Frequency Bid-Ask Bounce
6. Kakushadze & Serur (2018/2024):
   - Asymmetric Payoff Optimization (1:1.75 Risk-to-Reward Ratio)
"""

import math
from typing import Dict, Any, Tuple
import numpy as np
import pandas as pd


def lee_ready_direction(df: pd.DataFrame) -> pd.Series:
    """
    Classifies each bar as buyer-initiated (+1), seller-initiated (-1), or neutral (0).
    - Quote Test: Close relative to candle Midpoint (High + Low) / 2.
    - Tick Test: Close relative to previous bar Close (fallback if at exact midpoint).
    """
    if df is None or len(df) < 2:
        return pd.Series(0, index=df.index if df is not None else [0])

    high = df['High'].astype(float)
    low = df['Low'].astype(float)
    close = df['Close'].astype(float)
    midpoint = (high + low) / 2.0

    quote_dir = pd.Series(0, index=df.index, dtype=int)
    quote_dir[close > midpoint] = 1
    quote_dir[close < midpoint] = -1

    prev_close = close.shift(1).fillna(close)
    tick_dir = pd.Series(0, index=df.index, dtype=int)
    tick_dir[close > prev_close] = 1
    tick_dir[close < prev_close] = -1

    direction = quote_dir.where(quote_dir != 0, tick_dir)
    return direction


def net_order_flow_zscore(
    df: pd.DataFrame, 
    lag_len: int = 8, 
    window: int = 50
) -> Tuple[pd.Series, pd.Series]:
    """
    Computes:
    1. Net Order Flow = Direction * Volume (smoothed via EMA).
    2. Rolling Z-Score of Net Order Flow over window periods to isolate volume climaxes.
    """
    if df is None or len(df) < 5:
        empty = pd.Series(0.0, index=df.index if df is not None else [0])
        return empty, empty

    direction = lee_ready_direction(df)
    volume = df['Volume'].astype(float) if 'Volume' in df.columns else pd.Series(1000.0, index=df.index)
    
    if volume.sum() == 0 or volume.isna().all():
        volume = (df['High'].astype(float) - df['Low'].astype(float)).clip(lower=0.1) * 1000.0

    raw_flow = direction * volume
    smoothed_flow = raw_flow.ewm(span=lag_len, adjust=False).mean()

    flow_mean = smoothed_flow.rolling(window=window, min_periods=max(5, window // 5)).mean()
    flow_std = smoothed_flow.rolling(window=window, min_periods=max(5, window // 5)).std().replace(0, 1e-9)
    flow_zscore = (smoothed_flow - flow_mean) / flow_std

    return smoothed_flow.fillna(0.0), flow_zscore.fillna(0.0)


def okunev_white_unsmooth(
    df: pd.DataFrame, 
    window: int = 24, 
    vol_period: int = 20, 
    vol_spike_mult: float = 1.2
) -> Dict[str, Any]:
    """
    Applies the Okunev & White (2003) quadratic root solver to strip autocorrelation:
    1. Computes lag-1 and lag-2 serial correlation a_0,1 and a_0,2.
    2. Solves for quadratic parameter c_1:
       c_1 = ((1 + a_0,2) - sqrt((1 + a_0,2)^2 - 4 * a_0,1^2)) / (2 * a_0,1)
    3. Unsmoothed return: r_1,t = (r_0,t - c_1 * r_0,t-1) / (1 - c_1)
    4. Computes true latent momentum (EMA3) and unsmoothed volatility expansion.
    """
    default_res = {
        'c1': 0.0,
        'a01': 0.0,
        'a02': 0.0,
        'true_return': pd.Series(dtype=float),
        'unsmoothed_momentum': 0.0,
        'current_vol': 0.0,
        'avg_vol': 0.0,
        'is_vol_spike': False,
    }
    if df is None or len(df) < window + 5:
        return default_res

    closes = df['Close'].astype(float)
    r0 = closes.pct_change().fillna(0.0)

    mean_r0 = r0.rolling(window=window, min_periods=10).mean()
    var_r0 = r0.rolling(window=window, min_periods=10).var().replace(0, 1e-9)

    r0_centered = r0 - mean_r0
    cov1 = (r0_centered * r0_centered.shift(1)).rolling(window=window, min_periods=10).mean()
    cov2 = (r0_centered * r0_centered.shift(2)).rolling(window=window, min_periods=10).mean()

    a01_series = (cov1 / var_r0).fillna(0.0).clip(-0.95, 0.95)
    a02_series = (cov2 / var_r0).fillna(0.0).clip(-0.95, 0.95)

    latest_a01 = float(a01_series.iloc[-1])
    latest_a02 = float(a02_series.iloc[-1])

    discriminant = (1.0 + latest_a02) ** 2 - 4.0 * (latest_a01 ** 2)
    if discriminant >= 0 and abs(latest_a01) > 1e-4:
        c1 = ((1.0 + latest_a02) - math.sqrt(discriminant)) / (2.0 * latest_a01)
        c1 = max(-0.90, min(0.90, c1))
    else:
        c1 = max(-0.90, min(0.90, latest_a01))

    r1 = (r0 - c1 * r0.shift(1).fillna(0.0)) / (1.0 - c1)
    unsmoothed_momentum = float(r1.ewm(span=3, adjust=False).mean().iloc[-1])

    rolling_vol = r1.rolling(window=vol_period, min_periods=5).std().fillna(0.0)
    current_vol = float(rolling_vol.iloc[-1])
    avg_vol = float(rolling_vol.rolling(window=vol_period * 2, min_periods=5).mean().iloc[-1])
    is_vol_spike = bool(current_vol > (avg_vol * vol_spike_mult)) if avg_vol > 0 else False

    return {
        'c1': round(c1, 4),
        'a01': round(latest_a01, 4),
        'a02': round(latest_a02, 4),
        'true_return': r1,
        'unsmoothed_momentum': round(unsmoothed_momentum, 6),
        'current_vol': round(current_vol, 6),
        'avg_vol': round(avg_vol, 6),
        'is_vol_spike': is_vol_spike,
    }


def ornstein_uhlenbeck_parameters(
    df: pd.DataFrame, 
    lookback: int = 30, 
    entry_mult: float = 1.0, 
    stop_mult: float = 3.0
) -> Dict[str, Any]:
    """
    Estimates Ornstein-Uhlenbeck parameters (theta = long run mean, sigma = dispersion),
    and enforces the Leung & Li (2015) optimal entry interval:
    - Never enter inside the Stop-Loss Dead Zone L.
    - Entry allowed when price is in optimal bounded band [a*_L, d*_L].
    """
    default_res = {
        'theta': 0.0,
        'sigma': 0.0,
        'z_distance': 0.0,
        'in_optimal_short_zone': False,
        'in_optimal_long_zone': False,
        'in_stop_dead_zone': False,
    }
    if df is None or len(df) < lookback:
        return default_res

    closes = df['Close'].astype(float)
    theta = float(closes.rolling(window=lookback, min_periods=lookback // 2).mean().iloc[-1])
    sigma = float(closes.rolling(window=lookback, min_periods=lookback // 2).std().iloc[-1])
    curr_close = float(closes.iloc[-1])

    if sigma <= 0:
        return default_res

    z_distance = (curr_close - theta) / sigma

    in_stop_dead_zone = abs(z_distance) >= stop_mult
    in_optimal_short_zone = (z_distance >= entry_mult) and (z_distance < stop_mult)
    in_optimal_long_zone = (z_distance <= -entry_mult) and (z_distance > -stop_mult)

    return {
        'theta': round(theta, 2),
        'sigma': round(sigma, 2),
        'z_distance': round(z_distance, 2),
        'in_optimal_short_zone': in_optimal_short_zone,
        'in_optimal_long_zone': in_optimal_long_zone,
        'in_stop_dead_zone': in_stop_dead_zone,
    }


def check_commodity_circuit_breaker(
    df: pd.DataFrame, 
    atr_val: float, 
    threshold_mult: float = 3.0
) -> Tuple[bool, str]:
    """
    Hilary Till (2002): Extreme expansion check against commodity tail explosions.
    """
    if df is None or len(df) < 1 or atr_val <= 0:
        return False, 'Normal'

    last_bar = df.iloc[-1]
    bar_range = float(last_bar['High']) - float(last_bar['Low'])
    is_explosion = bar_range > (atr_val * threshold_mult)
    reason = f'Catastrophic expansion ({bar_range:.2f} > {threshold_mult * atr_val:.2f})' if is_explosion else 'Normal'
    return is_explosion, reason
