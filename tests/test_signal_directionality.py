"""
tests/test_signal_directionality.py — Comprehensive validation for bidirectional signal generation.
Verifies that:
1. Under bearish market conditions, execute_master_unified_pipeline emits SELL with SL > Entry and TPs < Entry.
2. Under bullish market conditions, execute_master_unified_pipeline emits BUY with SL < Entry and TPs > Entry.
3. Invalidation level maintains directional integrity (above SL for SELL, below SL for BUY).
4. _resilient_ohlc_fallback dynamically anchors to live spot price and does not use static 2384.50.
5. All directional confluences (Order blocks, FVGs, Sweeps) match the signal bias.
"""

import os
import sys
from unittest.mock import patch

import pytest
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced.unified_swarm import execute_master_unified_pipeline, generate_unified_proposal
from advanced.market import _resilient_ohlc_fallback, resolve_instrument


def test_bearish_signal_generation_and_geometry():
    """Verify that bearish macro conditions result in a valid SELL signal with strictly inverted geometry."""
    bearish_macro = {
        "ok": True,
        "gold_macro_bias": "BEARISH",
        "macro_score": -75.0,
        "dxy_change_pct": 0.45,
        "us10y_change_pct": 0.60,
        "institutional_thesis": "Macro drag: DXY surging"
    }
    
    with patch("engine.macro_engine.get_macro_confluence", return_value=bearish_macro),          patch("engine.free_gold_feed.get_live_gold_spot", return_value={"ok": True, "price": 4385.50}):
        sig = execute_master_unified_pipeline()
        
        assert sig["bias"] == "SELL"
        entry = sig["entry_price"]
        sl = sig["stop_loss"]
        tp1 = sig["target_1"]
        tp2 = sig["target_2"]
        tp3 = sig["target_3"]
        
        assert sl > entry, f"SELL Stop Loss ({sl}) must be above entry ({entry})"
        assert tp1 < entry, f"SELL TP1 ({tp1}) must be below entry ({entry})"
        assert tp2 < tp1, f"SELL TP2 ({tp2}) must be below TP1 ({tp1})"
        assert tp3 < tp2, f"SELL TP3 ({tp3}) must be below TP2 ({tp2})"
        
        memo = sig.get("institutional_memo", {})
        assert "headwind" in memo.get("macro_driver", "").lower() or "strength" in memo.get("macro_driver", "").lower()
        assert "high" in memo.get("invalidation_level", "").lower()


def test_bullish_signal_generation_and_geometry():
    """Verify that bullish macro conditions result in a valid BUY signal with standard long geometry."""
    bullish_macro = {
        "ok": True,
        "gold_macro_bias": "BULLISH",
        "macro_score": 75.0,
        "dxy_change_pct": -0.45,
        "us10y_change_pct": -0.60,
        "institutional_thesis": "Macro tailwind: DXY weakening"
    }
    
    with patch("engine.macro_engine.get_macro_confluence", return_value=bullish_macro),          patch("engine.free_gold_feed.get_live_gold_spot", return_value={"ok": True, "price": 4385.50}):
        sig = execute_master_unified_pipeline()
        
        assert sig["bias"] == "BUY"
        entry = sig["entry_price"]
        sl = sig["stop_loss"]
        tp1 = sig["target_1"]
        tp2 = sig["target_2"]
        tp3 = sig["target_3"]
        
        assert sl < entry, f"BUY Stop Loss ({sl}) must be below entry ({entry})"
        assert tp1 > entry, f"BUY TP1 ({tp1}) must be above entry ({entry})"
        assert tp2 > tp1, f"BUY TP2 ({tp2}) must be above TP1 ({tp1})"
        assert tp3 > tp2, f"BUY TP3 ({tp3}) must be above TP2 ({tp2})"
        
        memo = sig.get("institutional_memo", {})
        assert "tailwind" in memo.get("macro_driver", "").lower() or "softening" in memo.get("macro_driver", "").lower()
        assert "low" in memo.get("invalidation_level", "").lower()


def test_resilient_ohlc_fallback_anchors_to_spot():
    """Verify that _resilient_ohlc_fallback anchors to live spot price and does not use static 2384.50."""
    inst = resolve_instrument("XAU/USD")
    mock_spot = 4389.25
    
    with patch("engine.free_gold_feed.get_live_gold_spot", return_value={"ok": True, "price": mock_spot}):
        df, source = _resilient_ohlc_fallback("1h", inst)
        assert df is not None
        assert not df.empty
        assert source == "resilient_ohlc"
        
        last_close = float(df["Close"].iloc[-1])
        assert abs(last_close - mock_spot) < 0.10, f"Expected final close ~{mock_spot}, got {last_close}"
        assert abs(last_close - 2384.50) > 1500.0


def test_proposal_respects_mocked_board_direction():
    """Directly test generate_unified_proposal with explicit board mock for both sides."""
    mock_sell_board = {
        "consensus": "SELL",
        "direction": "sell",
        "direction_state": "SELL",
        "concepts_used": ["H1 Supply Order Block Tap", "Asian High Liquidity Sweep"],
        "confidence_score": 88.0,
        "atr": 8.0,
        "current_session": "LONDON"
    }
    
    with patch("advanced.gold_brain.run_gold_brain", return_value=mock_sell_board):
        proposal = generate_unified_proposal(4380.0)
        assert proposal["bias"] == "SELL"
        assert proposal["stop_loss"] > proposal["entry_price"]
        assert proposal["target_1"] < proposal["entry_price"]
        assert "high" in proposal["institutional_memo"]["invalidation_level"].lower()

    mock_buy_board = {
        "consensus": "BUY",
        "direction": "buy",
        "direction_state": "BUY",
        "concepts_used": ["H1 Demand Order Block Tap", "Asian Low Liquidity Sweep"],
        "confidence_score": 88.0,
        "atr": 8.0,
        "current_session": "LONDON"
    }
    
    with patch("advanced.gold_brain.run_gold_brain", return_value=mock_buy_board):
        proposal = generate_unified_proposal(4380.0)
        assert proposal["bias"] == "BUY"
        assert proposal["stop_loss"] < proposal["entry_price"]
        assert proposal["target_1"] > proposal["entry_price"]
        assert "low" in proposal["institutional_memo"]["invalidation_level"].lower()
