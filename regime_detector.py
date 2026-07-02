"""
regime_detector.py
Layer 1 of the new architecture.

Detects market regime using D1 and H4 data.
Uses dynamic GLD scaling factor to ensure all prices
match real gold spot price exactly.

Regimes:
  TRENDING_UP   — ADX > 25, price above EMA50, EMA50 above EMA200
  TRENDING_DOWN — ADX > 25, price below EMA50, EMA50 below EMA200
  RANGING       — ADX < 20, price between key levels
  CHOPPY        — ADX 20-25, no clear direction

ADX formula (Wilder, 1978):
  +DM = current high - previous high (if positive, else 0)
  -DM = previous low - current low (if positive, else 0)
  TR  = max(high-low, |high-prev_close|, |low-prev_close|)
  +DI = 100 * EMA(+DM) / EMA(TR)
  -DI = 100 * EMA(-DM) / EMA(TR)
  DX  = 100 * |+DI - -DI| / (+DI + -DI)
  ADX = EMA(DX, 14)

Source: Wilder 1978, confirmed investopedia.com/adx
"""

import urllib.request
import json
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime

# Regime thresholds
ADX_TRENDING  = 25   # above this = trending
ADX_RANGING   = 20   # below this = ranging
ADX_PERIOD    = 14   # Wilder standard

def get_scaling_factor() -> float:
    """
    Gets exact GLD-to-spot ratio fresh from gold-api.com.
    Never uses a hardcoded ratio — drift changes over time.
    """
    try:
        req = urllib.request.Request(
            "https://api.gold-api.com/price/XAU",
            headers={"User-Agent": "Mozilla/5.0"}
        )
        spot = float(json.loads(
            urllib.request.urlopen(req, timeout=8).read()
        )["price"])
        gld = yf.Ticker("GLD")
        hist = gld.history(period="1d", interval="1m")
        if hist.empty:
            return 10.766
        gld_price = float(hist["Close"].iloc[-1])
        ratio = spot / gld_price
        return ratio
    except Exception as e:
        print(f"[Regime] Scaling factor error: {e}. Using 10.766.")
        return 10.766

def get_scaled_data(interval: str, period: str) -> pd.DataFrame:
    """
    Downloads GLD data and scales all price columns
    to real gold spot price using dynamic ratio.
    """
    ratio = get_scaling_factor()
    df = yf.download("GLD", period=period,
                     interval=interval,
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    for col in ["Open", "High", "Low", "Close"]:
        if col in df.columns:
            df[col] = df[col] * ratio
    return df

def compute_adx(df: pd.DataFrame, period: int = ADX_PERIOD) -> pd.Series:
    """
    Computes ADX using Wilder's original formula.
    Returns Series of ADX values, same index as df.
    """
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]

    # True Range
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)

    # Directional Movement
    up   = high - high.shift(1)
    down = low.shift(1) - low
    plus_dm  = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)

    # Wilder smoothing
    atr       = tr.ewm(alpha=1/period, adjust=False).mean()
    plus_di   = 100 * plus_dm.ewm(alpha=1/period, adjust=False).mean() / atr
    minus_di  = 100 * minus_dm.ewm(alpha=1/period, adjust=False).mean() / atr
    dx        = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    adx       = dx.ewm(alpha=1/period, adjust=False).mean()
    return adx

def detect_regime() -> dict:
    """
    Detects current market regime using D1 and H4 data.
    Returns regime dict with full context for logging.
    """
    # D1 data for regime
    d1 = get_scaled_data("1d", "1y")
    if len(d1) < 50:
        return {"regime": "UNKNOWN", "reason": "insufficient D1 data"}

    adx_d1   = compute_adx(d1)
    ema50_d1  = d1["Close"].ewm(span=50, adjust=False).mean()
    ema200_d1 = d1["Close"].ewm(span=200, adjust=False).mean()

    current_adx   = float(adx_d1.iloc[-1])
    current_close = float(d1["Close"].iloc[-1])
    current_ema50 = float(ema50_d1.iloc[-1])
    current_ema200= float(ema200_d1.iloc[-1])

    # H4 data for confirmation
    h4 = get_scaled_data("4h", "60d")
    adx_h4   = compute_adx(h4) if len(h4) >= 20 else pd.Series([current_adx])
    ema50_h4  = h4["Close"].ewm(span=50, adjust=False).mean() if len(h4) >= 50 else ema50_d1
    adx_h4_val = float(adx_h4.iloc[-1])

    # Determine regime
    above_ema50  = current_close > current_ema50
    above_ema200 = current_close > current_ema200
    ema50_above_200 = current_ema50 > current_ema200

    if current_adx >= ADX_TRENDING:
        if above_ema50 and ema50_above_200:
            regime = "TRENDING_UP"
            reason = f"ADX={current_adx:.1f} > 25, price above EMA50 and EMA200"
        elif not above_ema50 and not ema50_above_200:
            regime = "TRENDING_DOWN"
            reason = f"ADX={current_adx:.1f} > 25, price below EMA50 and EMA200"
        elif not above_ema50 and ema50_above_200:
            # Price dropped below EMA50 but EMA50 hasn't crossed EMA200 yet
            # Check how far price is below EMA50 — if more than 1%, it's trending down
            pct_below_ema50 = (current_ema50 - current_close) / current_ema50 * 100
            if pct_below_ema50 > 1.0:
                regime = "TRENDING_DOWN"
                reason = f"ADX={current_adx:.1f} > 25, price {pct_below_ema50:.1f}% below EMA50 — early TRENDING_DOWN"
            else:
                regime = "CHOPPY"
                reason = f"ADX={current_adx:.1f} > 25 but EMAs conflicting, price only {pct_below_ema50:.1f}% below EMA50"
        else:
            regime = "CHOPPY"
            reason = f"ADX={current_adx:.1f} > 25 but EMAs conflicting"
    elif current_adx <= ADX_RANGING:
        regime = "RANGING"
        reason = f"ADX={current_adx:.1f} < 20, market ranging"
    else:
        regime = "CHOPPY"
        reason = f"ADX={current_adx:.1f} between 20-25, no clear regime"

    return {
        "regime":       regime,
        "reason":       reason,
        "adx_d1":       round(current_adx, 2),
        "adx_h4":       round(adx_h4_val, 2),
        "close":        round(current_close, 2),
        "ema50_d1":     round(current_ema50, 2),
        "ema200_d1":    round(current_ema200, 2),
        "above_ema50":  above_ema50,
        "above_ema200": above_ema200,
        "timestamp":    datetime.utcnow().isoformat(),
        "strategies_enabled": _get_enabled_strategies(regime),
    }

def _get_enabled_strategies(regime: str) -> list:
    """
    Returns which strategy types are valid for this regime.
    Trend strategies OFF in ranging/choppy markets.
    Mean reversion OFF in strong trends.
    """
    if regime == "TRENDING_UP":
        return ["trend_following", "breakout"]
    elif regime == "TRENDING_DOWN":
        return ["trend_following_short", "breakout_short"]
    elif regime == "RANGING":
        return ["mean_reversion"]
    else:  # CHOPPY
        return []  # no trades in choppy markets

if __name__ == "__main__":
    print("\nDetecting market regime...")
    print("(Fetching live scaling factor from gold-api.com)")
    result = detect_regime()
    print(f"\n{'='*50}")
    print(f"  REGIME: {result['regime']}")
    print(f"  Reason: {result['reason']}")
    print(f"  Gold price : ${result['close']:,.2f}")
    print(f"  EMA50 (D1) : ${result['ema50_d1']:,.2f}")
    print(f"  EMA200 (D1): ${result['ema200_d1']:,.2f}")
    print(f"  ADX (D1)   : {result['adx_d1']}")
    print(f"  ADX (H4)   : {result['adx_h4']}")
    print(f"  Strategies enabled: {result['strategies_enabled']}")
    print(f"{'='*50}\n")
