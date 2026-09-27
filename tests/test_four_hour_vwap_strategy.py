"""
tests/test_four_hour_vwap_strategy.py

Unit tests for the 4H Value Zone + 30M Inversion + S&D Tap + 5M Structure Shift & Tape Absorption -> Target VWAP strategy.
"""
import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timedelta, timezone

from strategies.four_hour_value_zone_strategy import (
    compute_vwap,
    detect_4h_value_zone,
    detect_30m_inversion,
    detect_5m_structure_shift,
    detect_tape_absorption_exhaustion,
    evaluate_4h_30m_5m_vwap_strategy,
)
from advanced.ict import analyze_ict_precision


def _create_sample_df(n_bars=30, base_price=4400.0, trend="up", bar_minutes=5):
    records = []
    now = datetime.now(timezone.utc)
    p = base_price
    for i in range(n_bars):
        step = 1.5 if trend == "up" else (-1.5 if trend == "down" else 0.2)
        o = p
        c = p + step
        h = max(o, c) + 1.0
        l = min(o, c) - 1.0
        v = 100.0 + (i * 2.0)
        p = c
        records.append({
            "timestamp": now - timedelta(minutes=(n_bars - i) * bar_minutes),
            "Open": o, "High": h, "Low": l, "Close": c, "Volume": v
        })
    return pd.DataFrame(records).set_index("timestamp")


def test_compute_vwap():
    df = _create_sample_df(20, base_price=4400.0)
    v = compute_vwap(df)
    assert v > 4390.0 and v < 4450.0


def test_4h_value_zone_discount_detection():
    # 4H in macro uptrend but currently pulled back into discount (<50% of swing range)
    records = []
    now = datetime.now(timezone.utc)
    # create 30 4H bars starting from 4300 up to 4500, then pulled back to 4380 (discount)
    prices = np.linspace(4300, 4500, 20).tolist() + np.linspace(4500, 4370, 10).tolist()
    for i, p in enumerate(prices):
        records.append({
            "timestamp": now - timedelta(hours=(30 - i) * 4),
            "Open": p - 2.0, "High": p + 4.0, "Low": p - 4.0, "Close": p, "Volume": 500.0
        })
    df_4h = pd.DataFrame(records).set_index("timestamp")
    res = detect_4h_value_zone(df_4h)
    assert res["trend"] in ("BULLISH", "BEARISH")
    assert "zone_type" in res
    assert res["equilibrium"] > 4300.0


def test_30m_inversion():
    # 4H is BULLISH -> 30M must be in downtrend (counter-trend pullback)
    df_down = _create_sample_df(15, base_price=4420.0, trend="down", bar_minutes=30)
    inv = detect_30m_inversion(df_down, trend_4h="BULLISH")
    assert inv["is_inverted"] is True
    assert inv["inversion_state"] == "30M_DOWNTREND_PULLBACK"

    # If 30M is continuing up, inversion is False
    df_up = _create_sample_df(15, base_price=4400.0, trend="up", bar_minutes=30)
    inv_false = detect_30m_inversion(df_up, trend_4h="BULLISH")
    assert inv_false["is_inverted"] is False


def test_5m_structure_shift():
    # 5M pulls down and then last bar breaks up strongly above recent high
    records = []
    now = datetime.now(timezone.utc)
    for i in range(12):
        p = 4400.0 - (i * 0.5)
        records.append({
            "timestamp": now - timedelta(minutes=(15 - i) * 5),
            "Open": p, "High": p + 0.8, "Low": p - 0.8, "Close": p - 0.2, "Volume": 150.0
        })
    # Last bar breaks structure
    records.append({
        "timestamp": now,
        "Open": 4394.0, "High": 4402.0, "Low": 4393.5, "Close": 4401.5, "Volume": 450.0
    })
    df_5m = pd.DataFrame(records).set_index("timestamp")
    shift = detect_5m_structure_shift(df_5m, trend_4h="BULLISH")
    assert shift["shift_detected"] is True
    assert shift["type"] == "BULLISH_MSS_BREAK"


def test_tape_absorption():
    records = []
    now = datetime.now(timezone.utc)
    for i in range(10):
        records.append({
            "timestamp": now - timedelta(minutes=(11 - i) * 5),
            "Open": 4400.0, "High": 4402.0, "Low": 4398.0, "Close": 4399.0, "Volume": 100.0
        })
    # Absorption bar: huge volume, long lower wick (hammer / pinbar)
    records.append({
        "timestamp": now,
        "Open": 4395.0, "High": 4398.0, "Low": 4388.0, "Close": 4397.0, "Volume": 350.0
    })
    df_5m = pd.DataFrame(records).set_index("timestamp")
    tape = detect_tape_absorption_exhaustion(df_5m, trend_4h="BULLISH")
    assert tape["is_confirmed"] is True
    assert tape["order_flow"] in ("ABSORPTION", "EXHAUSTION")


def test_evaluate_4h_30m_5m_vwap_strategy():
    # Build complete confluence
    df_4h = _create_sample_df(25, base_price=4350.0, trend="up", bar_minutes=240)
    df_30m = _create_sample_df(15, base_price=4420.0, trend="down", bar_minutes=30)
    df_5m = _create_sample_df(15, base_price=4400.0, trend="up", bar_minutes=5)

    res = evaluate_4h_30m_5m_vwap_strategy(df_4h, df_30m, df_5m, vwap_price=4430.0, spot=4405.0)
    assert "bias" in res
    assert "target_vwap" in res
    assert res["target_vwap"] > 0
    assert "confluence_score" in res
    assert "concepts_used" in res
    assert len(res["concepts_used"]) >= 1


def test_analyze_ict_precision_includes_4h_vwap():
    df_1h = _create_sample_df(30, base_price=4400.0, trend="up", bar_minutes=60)
    ict = analyze_ict_precision(df_1h)
    assert "four_hour_vwap_strategy" in ict
    assert isinstance(ict["four_hour_vwap_strategy"], dict)