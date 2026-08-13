"""
Tests for Phase 3 Precision SMC & ICT Intelligence.
"""
import pytest
import pandas as pd
import numpy as np

from advanced.ict import (
    calculate_dealing_range_and_ote,
    detect_liquidity_sweeps,
    detect_displacement,
    evaluate_session_models,
    analyze_ict_precision
)
from advanced.board import compute_board


def _ohlcv_frame(n=30, base=2400.0):
    idx = pd.date_range("2026-01-01", periods=n, freq="1h", tz="UTC")
    closes = np.linspace(base - 20, base + 20, n)
    highs = closes + 2.0
    lows = closes - 2.0
    opens = closes - 0.5
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": [1000.0]*n}, index=idx)


def test_bullish_ote_and_discount():
    # Low = 2300, High = 2400 -> Eq = 2350
    # Price at 2330 -> in Discount (<2350)
    # 62-79% OTE of range [2300, 2400] for buy: [2400 - 0.79*100, 2400 - 0.62*100] = [2321, 2338]
    # Price 2330 is inside OTE!
    df = _ohlcv_frame(n=20, base=2350.0)
    df.loc[df.index[0], "Low"] = 2300.0
    df.loc[df.index[10], "High"] = 2400.0
    df.loc[df.index[-1], "Close"] = 2330.0

    res = calculate_dealing_range_and_ote(df, regime="bullish")
    assert res["status"] == "ok"
    assert res["equilibrium"] == 2350.0
    assert res["current_zone"] == "discount"
    assert res["in_ote"] is True
    assert res["ote_low"] == 2321.0
    assert res["ote_high"] == 2338.0


def test_bearish_ote_and_premium():
    # Low = 2300, High = 2400 -> Eq = 2350
    # Price at 2370 -> in Premium (>2350)
    # 62-79% OTE for sell: [2300 + 0.62*100, 2300 + 0.79*100] = [2362, 2379]
    # Price 2370 is inside OTE!
    df = _ohlcv_frame(n=20, base=2350.0)
    df.loc[df.index[0], "Low"] = 2300.0
    df.loc[df.index[10], "High"] = 2400.0
    df.loc[df.index[-1], "Close"] = 2370.0

    res = calculate_dealing_range_and_ote(df, regime="bearish")
    assert res["status"] == "ok"
    assert res["equilibrium"] == 2350.0
    assert res["current_zone"] == "premium"
    assert res["in_ote"] is True
    assert res["ote_low"] == 2362.0
    assert res["ote_high"] == 2379.0


def test_asian_low_sweep():
    # Asian range: High 2420, Low 2400
    # Last candle: pierced 2395, closed at 2402 (above Asian low) -> Bullish sweep
    df = _ohlcv_frame(n=10, base=2405.0)
    df.loc[df.index[-1], "Open"] = 2404.0
    df.loc[df.index[-1], "Low"] = 2395.0
    df.loc[df.index[-1], "High"] = 2408.0
    df.loc[df.index[-1], "Close"] = 2402.0

    res = detect_liquidity_sweeps(df, session_range={"high": 2420.0, "low": 2400.0})
    assert res["detected"] is True
    sweep = next(s for s in res["sweeps"] if s["type"] == "asian_low_sweep")
    assert sweep["side"] == "bullish"


def test_asian_high_sweep():
    # Asian range: High 2420, Low 2400
    # Last candle: pierced 2425, closed at 2418 (below Asian high) -> Bearish sweep
    df = _ohlcv_frame(n=10, base=2415.0)
    df.loc[df.index[-1], "Open"] = 2416.0
    df.loc[df.index[-1], "High"] = 2425.0
    df.loc[df.index[-1], "Low"] = 2412.0
    df.loc[df.index[-1], "Close"] = 2418.0

    res = detect_liquidity_sweeps(df, session_range={"high": 2420.0, "low": 2400.0})
    assert res["detected"] is True
    sweep = next(s for s in res["sweeps"] if s["type"] == "asian_high_sweep")
    assert sweep["side"] == "bearish"


def test_displacement_detection():
    # ATR = 5.0, candle body = 10.0 (2.0x ATR) -> displacement confirmed
    df = _ohlcv_frame(n=10, base=2400.0)
    df.loc[df.index[-1], "Open"] = 2400.0
    df.loc[df.index[-1], "Close"] = 2410.0
    df.loc[df.index[-1], "High"] = 2411.0
    df.loc[df.index[-1], "Low"] = 2399.0

    res = detect_displacement(df, atr=5.0)
    assert res["detected"] is True
    assert res["direction"] == "bullish"


def test_london_judas_swing():
    # At 08:00 UTC (London Open) with Asian sweep and displacement
    sweeps = {"sweeps": [{"type": "asian_low_sweep", "side": "bullish", "detail": "Asian Low swept"}]}
    disp = {"detected": True, "direction": "bullish"}
    res = evaluate_session_models(None, sweeps_info=sweeps, displacement_info=disp, current_utc_hour=8)
    assert res["london_judas"]["window_active"] is True
    assert res["london_judas"]["detected"] is True
    assert res["london_judas"]["bias"] == "bullish"


def test_ny_silver_bullet():
    # At 14:30 UTC (10:30 AM NY) with displacement
    disp = {"detected": True, "direction": "bearish"}
    res = evaluate_session_models(None, displacement_info=disp, current_utc_hour=14)
    assert res["ny_silver_bullet"]["window_active"] is True
    assert res["ny_silver_bullet"]["detected"] is True
    assert res["ny_silver_bullet"]["bias"] == "bearish"


def test_ict_evidence_in_board():
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "ict": {
            "ote": {"status": "ok", "current_zone": "discount", "in_ote": True, "ote_low": 2380.0, "ote_high": 2405.0},
            "sweeps": {"sweeps": [{"type": "asian_low_sweep", "side": "bullish", "detail": "Asian Low swept"}]},
            "session_models": {
                "london_judas": {"detected": True, "bias": "bullish", "detail": "London Judas Swing"},
                "ny_silver_bullet": {"detected": False}
            },
            "summary": "In Discount OTE · Asian Low Swept"
        }
    }
    board = compute_board(snap)
    ev_names = [e["name"] for e in board["evidence"]]
    assert "ICT Optimal Trade Entry (OTE)" in ev_names
    assert "ICT Liquidity Sweep" in ev_names
    assert "London Judas Swing Model" in ev_names
