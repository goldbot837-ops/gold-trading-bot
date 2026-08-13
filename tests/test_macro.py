"""
Tests for Phase 2 Macro & Intermarket Intelligence.
"""
import pytest
import pandas as pd
import numpy as np

from advanced.macro import analyze_dxy, analyze_us10y, detect_smt_divergence, fetch_macro_context
from advanced.board import compute_board


def _series(vals):
    idx = pd.date_range("2026-01-01", periods=len(vals), freq="1h")
    return pd.DataFrame({"Close": vals, "Volume": [1000.0]*len(vals)}, index=idx)


def test_dxy_bullish_trend():
    # Rising DXY -> bearish for Gold
    df = _series([102.0, 102.2, 102.5, 102.8, 103.1, 103.5])
    res = analyze_dxy(df)
    assert res["status"] == "ok"
    assert res["trend"] == "bullish"
    assert res["bias_for_gold"] == "bearish"
    assert res["price"] == 103.5


def test_dxy_bearish_trend():
    # Falling DXY -> bullish for Gold
    df = _series([104.0, 103.8, 103.5, 103.2, 102.9, 102.5])
    res = analyze_dxy(df)
    assert res["status"] == "ok"
    assert res["trend"] == "bearish"
    assert res["bias_for_gold"] == "bullish"
    assert res["price"] == 102.5


def test_dxy_insufficient_data():
    df = _series([103.0, 103.1])
    res = analyze_dxy(df)
    assert res["status"] == "unavailable"
    assert res["trend"] == "neutral"


def test_us10y_rising_yield():
    df = _series([4.10, 4.15, 4.20, 4.25, 4.30, 4.35])
    res = analyze_us10y(df)
    assert res["status"] == "ok"
    assert res["trend"] == "rising"
    assert res["bias_for_gold"] == "bearish"
    assert "nominal 10Y only" in res["real_yield_status"]


def test_us10y_falling_yield():
    df = _series([4.35, 4.30, 4.25, 4.20, 4.15, 4.10])
    res = analyze_us10y(df)
    assert res["status"] == "ok"
    assert res["trend"] == "falling"
    assert res["bias_for_gold"] == "bullish"


def test_smt_bullish_divergence():
    # Gold makes higher low (HL) while Silver makes lower low (LL)
    # 20 bars
    # Gold: swing low 1 at index 5 (2300), swing low 2 at index 15 (2310) -> HL
    g_vals = np.array([2320, 2315, 2310, 2305, 2302, 2300, 2305, 2315, 2325, 2320, 2318, 2315, 2312, 2311, 2310, 2315, 2320, 2325, 2330, 2335], dtype=float)
    # Silver: swing low 1 at index 5 (28.0), swing low 2 at index 15 (27.5) -> LL
    s_vals = np.array([28.5, 28.3, 28.2, 28.1, 28.05, 28.0, 28.1, 28.3, 28.4, 28.3, 28.2, 28.0, 27.8, 27.6, 27.5, 27.7, 27.9, 28.0, 28.2, 28.4], dtype=float)

    g_df = pd.DataFrame({"Close": g_vals})
    s_df = pd.DataFrame({"Close": s_vals})

    res = detect_smt_divergence(g_df, s_df, lookback=20)
    assert res["type"] == "bullish"
    assert "Bullish SMT" in res["detail"]


def test_smt_bearish_divergence():
    # Gold makes lower high (LH) while Silver makes higher high (HH)
    # Gold: swing high 1 at index 5 (2400), swing high 2 at index 15 (2390) -> LH
    g_vals = np.array([2370, 2380, 2390, 2395, 2398, 2400, 2395, 2385, 2375, 2380, 2385, 2388, 2389, 2390, 2385, 2380, 2375, 2370, 2365, 2360], dtype=float)
    # Silver: swing high 1 at index 5 (29.0), swing high 2 at index 15 (29.5) -> HH
    s_vals = np.array([28.0, 28.5, 28.8, 28.9, 28.95, 29.0, 28.8, 28.6, 28.5, 28.7, 29.0, 29.2, 29.4, 29.5, 29.3, 29.1, 29.0, 28.8, 28.6, 28.4], dtype=float)

    g_df = pd.DataFrame({"Close": g_vals})
    s_df = pd.DataFrame({"Close": s_vals})

    res = detect_smt_divergence(g_df, s_df, lookback=20)
    assert res["type"] == "bearish"
    assert "Bearish SMT" in res["detail"]


def test_macro_evidence_in_board():
    """Verify macro evidence integrates into deterministic board voting."""
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "macro": {
            "dxy": {"status": "ok", "price": 102.5, "change_pct": -0.35, "trend": "bearish", "bias_for_gold": "bullish"},
            "us10y": {"status": "ok", "nominal_yield": 4.15, "trend": "falling", "bias_for_gold": "bullish"},
            "smt": {"status": "ok", "type": "bullish", "detail": "Bullish SMT: Gold made HL while Silver made LL"},
            "macro_bias": "bullish",
            "summary": "DXY 102.5 (-0.35%, bearish) · US10Y 4.15% (falling) · SMT: Bullish SMT"
        }
    }
    board = compute_board(snap)
    ev_names = [e["name"] for e in board["evidence"]]
    assert "DXY Dollar Trend" in ev_names
    assert "SMT Divergence (XAU/XAG)" in ev_names

    # Check evidence detail
    dxy_ev = next(e for e in board["evidence"] if e["name"] == "DXY Dollar Trend")
    assert dxy_ev["side"] == "buy"


def test_macro_evidence_alone_cannot_reach_agreement_floor():
    """When structure is absent and only macro evidence exists (7 pts), referee scoring rejects the trade."""
    from advanced.scoring import score_signal
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": None, "1h": None},
        "macro": {
            "dxy": {"status": "ok", "price": 102.5, "change_pct": -0.35, "trend": "bearish", "bias_for_gold": "bullish"},
            "smt": {"status": "ok", "type": "bullish", "detail": "Bullish SMT"},
            "macro_bias": "bullish",
            "summary": "Bullish macro"
        }
    }
    board = compute_board(snap)
    # Total evidence weight is only 7 points out of 114 (coverage ~6%)
    assert sum(e["weight"] for e in board["evidence"]) == 7
    # Structural levels cannot be computed without structure/ATR
    assert board["entry_zone"] is None
    # Scorer referee checks reject the signal due to missing structure and levels
    scorer_res = score_signal({"bias": "long", "verdict": "TRADE", "entry_zone": None, "stop_loss": None, "target_1": None}, snap)
    assert scorer_res["ok"] is False
