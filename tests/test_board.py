"""Integration tests for compute_board with the Phase-2 evidence sources.

Builds a full indicator snapshot from synthetic trending frames via
build_indicator_snapshot, then verifies the board reads the new MACD / VWAP /
BB / volume evidence and produces a coherent directional result. Also covers
the prompt compacting that feeds the LLM.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd

from advanced.snapshot import build_indicator_snapshot, _compact_for_prompt
from advanced.board import compute_board


def _trending(n=120, base=100.0, drift=0.0012, vol=0.004, seed=7, freq="1h"):
    """Synthetic steady-uptrend frame that forms bullish structure."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-01", periods=n, freq=freq)
    change = rng.normal(drift, vol, n)
    close = base * np.exp(np.cumsum(change))
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0, vol, n))
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.integers(800, 1600, n).astype(float)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low,
                         "Close": close, "Volume": volume}, index=idx)


def _board_from_trending():
    """Build a snapshot + board from a deterministic trending market."""
    h4 = _trending(n=80, drift=0.0016, vol=0.005, seed=1, freq="4h")
    h1 = _trending(n=140, drift=0.0012, vol=0.0035, seed=2, freq="1h")
    frames = {"4h": {"df": h4, "source": "test"},
              "1h": {"df": h1, "source": "test"}}
    snap = build_indicator_snapshot(frames, live_price=float(h1["Close"].iloc[-1]))
    return snap, compute_board(snap)


# ── Snapshot surface ─────────────────────────────────────────────────────────

def test_snapshot_has_phase2_keys():
    snap, _ = _board_from_trending()
    assert snap["macd"]["1h"] is not None
    assert snap["bollinger"]["1h"] is not None
    assert snap["volume"]["1h"] is not None
    assert snap["vwap"]["1h"] is not None
    assert snap["rsi_divergence"]["1h"] is not None
    # Volume dict carries the change_pct the evidence source needs.
    assert "change_pct" in snap["volume"]["1h"]
    # Bollinger dict carries the squeeze flag the evidence source needs.
    assert "squeeze" in snap["bollinger"]["1h"]


def test_snapshot_preserves_price_when_only_frames():
    snap, _ = _board_from_trending()
    h1_last = _trending(n=140, drift=0.0012, vol=0.0035, seed=2, freq="1h")["Close"].iloc[-1]
    assert snap["live_price"] == round(float(h1_last), 2)


# ── Board integration ────────────────────────────────────────────────────────

def test_board_uses_new_evidence_sources():
    """The trend must surface MACD + VWAP momentum evidence on the board."""
    _, board = _board_from_trending()
    names = {e["name"] for e in board["evidence"]}
    assert "MACD momentum (1H)" in names
    assert "VWAP (1H)" in names
    # Legacy structural evidence still present.
    assert "4H SMC structure" in names


def test_board_returns_coherent_directional_read():
    _, board = _board_from_trending()
    assert board["direction"] in ("buy", "sell")
    assert 0 < board["trade_quality"] <= 100
    assert board["quality_label"] in ("Very High", "High", "Moderate", "Low")
    assert board["verdict"] in ("TRADE", "WAIT")
    # Every evidence entry is a well-formed dict.
    for e in board["evidence"]:
        assert set(e) >= {"name", "side", "weight", "detail"}


def test_board_neutral_when_no_price():
    board = compute_board({"live_price": None})
    assert board["direction"] is None
    assert board["direction_state"] == "NEUTRAL"
    assert board["verdict"] == "WAIT"


def test_board_never_raises_on_bare_snapshot():
    board = compute_board({"live_price": 100.0})
    assert board["direction"] is None
    assert board["trade_quality"] == 0


# ── Prompt compacting ────────────────────────────────────────────────────────

def test_compact_prompt_mentions_new_indicators():
    snap, _ = _board_from_trending()
    text = _compact_for_prompt(snap)
    assert "MACD(1H)" in text
    assert "BB(1H)" in text
    assert "Volume(1H)" in text
    assert "VWAP(1H)" in text


def test_compact_prompt_survives_sparse_snapshot():
    """_compact_for_prompt must never raise on a bare snapshot."""
    text = _compact_for_prompt({"live_price": 100.0, "sources": {},
                                "structure": {"4h": None, "1h": None},
                                "atr": {"4h": None, "1h": None},
                                "rsi": {"1h": None},
                                "ema": {"1h": {"ema8": None, "ema21": None,
                                               "ema50": None}},
                                "fvg": {"4h": [], "1h": []},
                                "order_blocks": {"4h": {"bullish": [], "bearish": []},
                                                 "1h": {"bullish": [], "bearish": []}},
                                "session_range": None, "key_levels": [],
                                "liquidity": {"nearest_above": None,
                                              "nearest_below": None},
                                "macd": {"1h": None}, "bollinger": {"1h": None},
                                "volume": {"1h": None}, "vwap": {"1h": None},
                                "rsi_divergence": {"1h": None},
                                "current_session": "NEW_YORK",
                                "ist_time": "2026-01-01T12:00:00+05:30"})
    assert isinstance(text, str)
