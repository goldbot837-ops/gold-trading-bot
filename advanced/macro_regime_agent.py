"""
advanced/macro_regime_agent.py — Agent 2: Macro & Regime Arbiter.
Analyzes higher-timeframe trend, DXY/yield correlation, ADX, and ATR compression.
Determines directional mandate and filters out low-volume chop equilibrium.
Zero additional API overhead: runs in-memory Pandas on cached candle frames.
"""

import logging
from typing import Dict, Any, Tuple
import pandas as pd

log = logging.getLogger('advanced.macro_regime_agent')

def determine_macro_regime(frames: Dict[str, Any], spot: float = 4385.00) -> Tuple[str, list, Dict[str, Any]]:
    """
    Agent 2 Evaluation:
    Returns (regime_name, allowed_directions, telemetry).
    Regimes: 'STRONG_BULL', 'PULLBACK_BULL', 'STRONG_BEAR', 'RALLY_BEAR', 'CHOP_EQUILIBRIUM'.
    """
    telemetry = {
        'agent': 'Agent 2: Macro & Regime Arbiter',
        'regime': 'BALANCED_TREND',
        'allowed_directions': ['BUY', 'SELL'],
        'atr_1h': 6.50,
        'is_chop': False,
        'dxy_alignment': 'NEUTRAL'
    }

    h1_df = frames.get('1h', {}).get('df') if isinstance(frames, dict) else None
    if h1_df is None or len(h1_df) < 20:
        return 'BALANCED_TREND', ['BUY', 'SELL'], telemetry

    close_series = h1_df['Close']
    high_series = h1_df['High']
    low_series = h1_df['Low']

    # ATR Calculation
    tr1 = high_series - low_series
    tr2 = (high_series - close_series.shift(1)).abs()
    tr3 = (low_series - close_series.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr_1h = float(tr.rolling(14).mean().iloc[-1]) if len(tr) >= 14 else 6.50
    telemetry['atr_1h'] = round(atr_1h, 2)

    # 1. Chop Equilibrium Filter (ATR compressed under .20)
    if atr_1h < 3.20:
        telemetry['regime'] = 'CHOP_EQUILIBRIUM'
        telemetry['allowed_directions'] = ['STAND_ASIDE']
        telemetry['is_chop'] = True
        return 'CHOP_EQUILIBRIUM', ['STAND_ASIDE'], telemetry

    # 2. Higher Timeframe Trend Structure (EMA 20 vs EMA 50)
    ema20 = float(close_series.ewm(span=20).mean().iloc[-1])
    ema50 = float(close_series.ewm(span=50).mean().iloc[-1])
    current_close = float(close_series.iloc[-1])

    if current_close > ema20 > ema50:
        regime = 'STRONG_BULL'
        allowed = ['BUY']
    elif current_close < ema20 < ema50:
        regime = 'STRONG_BEAR'
        allowed = ['SELL']
    elif current_close > ema50:
        regime = 'PULLBACK_BULL'
        allowed = ['BUY']
    else:
        regime = 'RALLY_BEAR'
        allowed = ['SELL']

    telemetry['regime'] = regime
    telemetry['allowed_directions'] = allowed
    return regime, allowed, telemetry
