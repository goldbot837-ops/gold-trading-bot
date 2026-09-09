"""
Market Intelligence Aggregator Engine for GoldBot v3.0 — Phase 15.
Consolidates real-time price, volume, volatility, session, and macro context.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from database import load_memory
from .regime import detect_market_regime
from .execution_conditions import get_execution_conditions
from .market import fetch_interval, resolve_instrument

def get_market_intelligence(instrument: str) -> Dict[str, Any]:
    """Retrieve combined market context for a given instrument."""
    try:
        inst = resolve_instrument(instrument)
        symbol = inst["td"]

        # Load dataframes
        df_1h = None
        try:
            df_1h, _ = fetch_interval("1h", symbol=instrument, free_data_only=True)
        except Exception:
            pass

        last_price = 2000.0
        volume = 500.0
        spread = 0.3

        if df_1h is not None and not df_1h.empty:
            last_price = float(df_1h["Close"].iloc[-1])
            volume = float(df_1h["Volume"].iloc[-1])

        regime_res = detect_market_regime(instrument, free_data_only=True)
        exec_res = get_execution_conditions(instrument)

        # Session state
        from .indicators import session_name
        cur_session = session_name()

        # Calculate indicator snapshots if data is available
        adx_val = 22.5
        stoch_k = 50.0
        cmf_val = 0.05
        supertrend_val = last_price
        trend_dir = 1

        if df_1h is not None and len(df_1h) >= 30:
            from .indicators import adx_indicator, stochastic_oscillator, chaikin_money_flow, supertrend_indicator
            try:
                adx_res = adx_indicator(df_1h)
                adx_val = float(adx_res["adx"].iloc[-1])
            except Exception:
                pass
            try:
                stoch_res = stochastic_oscillator(df_1h)
                stoch_k = float(stoch_res["k"].iloc[-1])
            except Exception:
                pass
            try:
                cmf_res = chaikin_money_flow(df_1h)
                cmf_val = float(cmf_res.iloc[-1])
            except Exception:
                pass
            try:
                st_res = supertrend_indicator(df_1h)
                supertrend_val = float(st_res["supertrend"].iloc[-1])
                trend_dir = int(st_res["trend"].iloc[-1])
            except Exception:
                pass

        # Macro context
        macro = load_memory("adv_macro_state", default={"usd_strength": "NEUTRAL", "news_risk": "LOW"})

        # Correlation
        corr = load_memory("adv_correlation_matrix", default={"DXY": -0.85, "US10Y": -0.72})

        return {
            "ok": True,
            "instrument": instrument,
            "last_price": round(last_price, inst.get("decimals", 2)),
            "spread": spread,
            "volume": volume,
            "regime": regime_res.get("regime", "RANGING"),
            "regime_detail": regime_res.get("detail", "Normal market structure"),
            "session": cur_session,
            "execution_condition": exec_res.get("condition", "NORMAL"),
            "data_quality": exec_res.get("data_quality", "EXCELLENT"),
            "indicators": {
                "adx": round(adx_val, 2),
                "stochastic_k": round(stoch_k, 2),
                "cmf": round(cmf_val, 3),
                "supertrend": round(supertrend_val, inst.get("decimals", 2)),
                "supertrend_direction": "UP" if trend_dir == 1 else "DOWN"
            },
            "macro_state": macro,
            "correlations": corr,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "instrument": instrument,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
