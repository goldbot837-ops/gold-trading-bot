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


def test_board_blocked_when_no_price():
    """No price data → _blocked_board() is BLOCKED + UNAVAILABLE, never a WAIT
    verdict. The board must never return WAIT/NEUTRAL: blocked signals stay
    directional elsewhere (the Brain provides direction), and downstream
    execution eligibility + lifecycle mark the block.

    ARCHITECTURE: This is an INTERNAL state, not a user-facing signal.
    The pipeline boundary (lifecycle.enrich_signal) converts blocked=True →
    status=BLOCKED, and the directional verdict is preserved.
    """
    board = compute_board({"live_price": None})
    assert board["direction"] is None
    assert board["direction_state"] == "UNAVAILABLE"
    assert board["verdict"] == "TRADE"  # never WAIT/NEUTRAL
    assert board.get("blocked") is True  # lifecycle will set status=BLOCKED


def test_board_never_raises_on_bare_snapshot():
    board = compute_board({"live_price": 100.0})
    assert board["direction"] is None
    assert board["trade_quality"] == 0


# ── Phase-6: symbol kwarg + per-instrument RSI thresholds ────────────────────

def _rsi_snap(rsi_value):
    """Sparse snapshot where the only potential evidence is the RSI read."""
    return {
        "live_price": 100.0,
        "structure": {"4h": {}, "1h": {}},
        "ema": {"1h": {}},
        "rsi": {"1h": rsi_value},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
        "key_levels": [],
        "macd": {"1h": None},
        "bollinger": {"1h": None},
        "volume": {"1h": None},
        "vwap": {"1h": None},
        "rsi_divergence": {"1h": None},
        "atr": {"4h": None, "1h": None},
        "liquidity": {"nearest_above": None, "nearest_below": None},
        "sources": {},
    }


def test_board_accepts_symbol_kwarg():
    """compute_board(symbol=...) is accepted and still yields a valid board."""
    board = compute_board(_rsi_snap(50), symbol="EUR/USD")
    assert board["direction_state"] == "NEUTRAL"   # RSI 50 fires nothing
    assert board["verdict"] == "TRADE"
    assert board["evidence"] == []


def test_board_per_instrument_rsi_threshold():
    """RSI 31 is oversold evidence for EUR/USD but neutral for XAU/USD — the
    per-instrument threshold is visible through the board."""
    board_eur = compute_board(_rsi_snap(31), symbol="EUR/USD")
    board_xau = compute_board(_rsi_snap(31), symbol="XAU/USD")
    eur_names = {e["name"] for e in board_eur["evidence"]}
    assert "RSI oversold (1H)" in eur_names
    assert board_xau["evidence"] == []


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


def test_compact_prompt_survives_insufficient_structure():
    """Regression: when swing detection returns {regime: 'insufficient'} the
    up_legs/down_legs keys are absent. _compact_for_prompt must use .get()
    instead of direct indexing so the snapshot text builder doesn't crash
    with KeyError and block every pipeline run that hits an under-swing
    instrument (real markets do this on calm / sideways sessions)."""
    text = _compact_for_prompt({"live_price": 100.0, "sources": {},
                                "structure": {
                                    "4h": {"regime": "insufficient",
                                           "detail": "need >=2 swing points"},
                                    "1h": {"regime": "insufficient",
                                           "detail": "need >=2 swing points"}},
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
    # The structure lines should still mention "insufficient" so the LLM
    # knows the technical read is thin, and not crash on up_legs lookup.
    assert "insufficient" in text.lower()


def test_board_for_prompt_handles_dict_confluence():
    """Regression: confluence was reshaped from a list-of-evidence to a
    single dict in f6112a4 but board_for_prompt was still indexed as if it
    were a list, raising TypeError on every pipeline run that reached the
    LLM stage. Must render the dict's flags + wait state."""
    from advanced.board import board_for_prompt
    board = {
        "instrument": "XAU/USD",
        "live_price": 3400.0,
        "direction": "buy", "direction_state": "BUY",
        "trade_quality": 75, "quality_label": "STRONG",
        "verdict": "TRADE", "wait_reason": "",
        "timeframe": "1h",
        "current_session": "NEW_YORK",
        "entry_zone": {"low": 3395, "high": 3405},
        "stop_loss": 3390,
        "invalidation": 3388,
        "target_1": 3415, "target_2": 3420, "target_3": 3425,
        "reward_risk": "1:2.5",
        "conflicting_strategies": [],
        "penalties": [],
        "why_signal": "Strong 4H structure; EMA stack aligned.",
        "evidence": [{"name": "4H SMC structure", "side": "buy",
                      "weight": 24, "detail": "4 bullish"}],
        "confluence": {"penalty": 0, "wait": False,
                       "flags": ["event_risk"],
                       "reasons": ["CPI at 16:00 UTC — high-impact event"]},
    }
    text = board_for_prompt(board)
    assert isinstance(text, str)
    assert "confluence: event_risk" in text
    assert "TypeError" not in text


def test_directional_confidence_separation():
    """Verify Directional Confidence is distinct from Trade Quality.
    Trending market always produces a direction, so NONE is excluded."""
    snap, board = _board_from_trending()
    assert "directional_confidence" in board
    assert board["directional_confidence"] in ("LOW", "MODERATE", "HIGH", "VERY HIGH")
    assert "directional_agreement_pct" in board
    assert isinstance(board["directional_agreement_pct"], (int, float))


def test_data_sources_futures_annotation():
    """Verify COMEX futures bar sources are annotated with note and types."""
    snap = {
        "live_price": 3350.0,
        "sources": {"4h": "yfinance (GC=F, COMEX futures)",
                    "1h": "yfinance (GC=F, COMEX futures)"},
    }
    quote = {"source": "gold-api.com", "price": 3350.0}
    board = compute_board(snap, quote=quote)
    ds = board["data_sources"]
    assert ds["mixed"] is True
    assert "COMEX futures" in ds["note"]
    assert ds["price_type"] == "spot"
    assert ds["bars_type"] == "futures"


def test_conflicting_market_scoring_consistency():
    """Test conflicting-market scenario (Point 5):
    - 4H structure bearish, 1H structure bullish
    - Momentum conflicting, RSI neutral, volume weak
    - Outcome: TRADE with directional resolution via tie-breaker.

    ARCHITECTURE NOTE (Aug 2026):
    The old code returned direction=None when agreement was below the floor.
    Now _vote() always resolves to buy/sell via tie-breaker (4H structure,
    1H momentum, EMA alignment). This is correct: every user-facing signal
    must be directional. Quality and confidence are lowered honestly but the
    board NEVER returns NEUTRAL for valid data.
    """
    from advanced.scoring import score_signal
    # Scenario A: balanced conflict (Sell 24 vs Buy 26 -> 52% agreement < 55% floor)
    snap_balanced = {
        "live_price": 3350.0,
        "sources": {"4h": "yfinance", "1h": "yfinance"},
        "structure": {
            "4h": {"regime": "bearish", "bias": "short", "swing_high": 3400, "swing_low": 3300},
            "1h": {"regime": "bullish", "bias": "long", "swing_high": 3370, "swing_low": 3320},
        },
        "rsi": {"1h": 50.0},  # neutral
        "ema": {"1h": {"ema8": 3352, "ema21": 3350, "ema50": 3348}},  # bullish stack (+15 buy)
        "macd": {"1h": None},  # no macd
        "bollinger": {"1h": {"pct_b": 0.5, "squeeze": False}},  # neutral
        "volume": {"1h": {"volume_ratio": 0.9, "change_pct": 0.1}},  # weak volume
        "vwap": {"1h": {"vwap": 3350.0}},  # neutral
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
        "key_levels": [],
        "liquidity": {"nearest_above": 3380, "nearest_below": 3320},
        "current_session": "LONDON",
        "ist_time": "2026-08-12T14:30:00+05:30",
    }
    board_balanced = compute_board(snap_balanced)
    # Tie-breaker resolves the balanced conflict to the heavier side.
    # Direction is always buy/sell; quality is low but honest.
    assert board_balanced["direction"] in ("buy", "sell"), (
        f"Conflicting market must resolve to buy/sell, got {board_balanced['direction']!r}"
    )
    assert board_balanced["verdict"] == "TRADE"
    assert board_balanced["directional_confidence"] != "NONE"
    assert 0 < board_balanced["trade_quality"] < 100
    # OLD ASSERTION (obsolete): assert direction is None / NEUTRAL / NONE.
    # NOW: tie-breaker always resolves, so directional_confidence is LOW (not NONE).

    # Scenario B: Direction called (e.g. sell) with 4H vs 1H conflict -> structure penalty applied
    snap_with_macd = dict(snap_balanced)
    snap_with_macd["macd"] = {"1h": {"macd": -0.5, "signal": 0.2, "histogram": -0.7}}  # +8 sell
    board_conflict = compute_board(snap_with_macd)
    assert any("4H and 1H structure conflict" in p for p in board_conflict["penalties"])
    # Hard rule verification: scorer detects structure conflict
    scorer_res = score_signal({"bias": "long", "verdict": "TRADE",
                               "entry_zone": {"low": 3349, "high": 3351},
                               "stop_loss": 3340, "target_1": 3370}, snap_with_macd)
    assert scorer_res["ok"] is False
    assert any("CONFLICTS" in c["detail"] for c in scorer_res["checks"])


# ═════════════════════════════════════════════════════════════════════════════
#  Phase 1 Intelligence: Spot vs Futures Universe & Session-Aware RVOL Tests
# ═════════════════════════════════════════════════════════════════════════════

def test_spot_bars_spot_price_universe_consistent():
    """When both price tick and bars come from spot feeds, universe is consistent."""
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data (XAU/USD)", "1h": "Twelve Data (XAU/USD)"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "volume": {"1h": {
            "session_rvol": {
                "rvol": 1.4, "session": "LONDON", "sample_count": 10,
                "sample_sufficient": True, "baseline_type": "session_historical",
                "interpretation": "Above-average LONDON volume (1.4x baseline)"
            }
        }}
    }
    quote = {"price": 2400.0, "source": "Twelve Data", "time": "2026-08-13T10:00:00Z"}
    board = compute_board(snap, quote=quote)
    ds = board["data_sources"]
    assert ds["price_type"] == "spot"
    assert ds["bars_type"] == "spot"
    assert ds["universe_consistent"] is True
    assert ds["basis_status"] == "aligned"
    assert ds["freshness"] == "fresh"


def test_futures_bars_spot_price_mixed_universe():
    """When price tick is spot and bars are COMEX futures, mixed universe is surfaced."""
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "yfinance COMEX futures (GC=F, 1h)", "1h": "yfinance COMEX futures (GC=F, 1h)"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
    }
    quote = {"price": 2400.0, "source": "gold-api.com", "time": "2026-08-13T10:00:00Z"}
    board = compute_board(snap, quote=quote)
    ds = board["data_sources"]
    assert ds["price_type"] == "spot"
    assert ds["bars_type"] == "futures"
    assert ds["universe_consistent"] is False
    assert ds["basis_status"] == "mixed_basis"
    assert ds["mixed"] is True
    assert "COMEX futures" in ds["note"]


def test_spatial_comparison_uses_bar_universe_under_mixed_basis():
    """Spatial evidence (FVG, OB, VWAP) evaluates against bar_close in bar space,
    avoiding false trigger/failure from spot price vs futures levels."""
    snap = {
        "live_price": 4407.0,  # Spot price
        "bar_close": 4468.0,   # Futures bar close
        "sources": {"4h": "yfinance COMEX futures (GC=F, 1h)", "1h": "yfinance COMEX futures (GC=F, 1h)"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "fvg": {
            "1h": [{"side": "bullish", "top": 4440.0, "bottom": 4430.0}],
            "4h": []
        },
        "vwap": {"1h": 4450.0},
        "order_blocks": {"4h": {"bullish": [], "bearish": []}, "1h": {"bullish": [], "bearish": []}},
        "key_levels": [],
    }
    quote = {"price": 4407.0, "source": "gold-api.com"}
    board = compute_board(snap, quote=quote)
    ev_names = [e["name"] for e in board["evidence"]]
    # Bar close 4468 is above bullish FVG (4430-4440) and above VWAP 4450 -> spatial evidence passes
    assert "FVG retracement (1H)" in ev_names
    assert "VWAP (1H)" in ev_names


def test_session_rvol_confirmation_in_evidence():
    """High session RVOL (>1.3x) with positive price move gives volume confirmation vote."""
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "volume": {
            "1h": {
                "change_pct": 0.45,
                "session_rvol": {
                    "rvol": 1.65, "session": "ASIAN", "sample_count": 15,
                    "sample_sufficient": True, "baseline_type": "session_historical",
                    "interpretation": "Above-average ASIAN volume (1.65x baseline)"
                }
            }
        }
    }
    board = compute_board(snap)
    vol_ev = [e for e in board["evidence"] if "Volume confirm" in e["name"]]
    assert len(vol_ev) == 1
    assert vol_ev[0]["side"] == "buy"
    assert "1.65x ASIAN session baseline" in vol_ev[0]["detail"]


def test_session_rvol_insufficient_sample_no_fabricated_evidence():
    """When sample is insufficient, volume evidence does not vote and session_rvol reports insufficient."""
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "volume": {
            "1h": {
                "change_pct": 0.45,
                "ratio": 1.0,
                "session_rvol": {
                    "rvol": None, "session": "ASIAN", "sample_count": 2,
                    "sample_sufficient": False, "baseline_type": "session_historical",
                    "interpretation": "Insufficient ASIAN sample (2/5 bars)"
                }
            }
        }
    }
    board = compute_board(snap)
    assert board["session_rvol"]["sample_sufficient"] is False
    vol_ev = [e for e in board["evidence"] if "Volume confirm" in e["name"]]
    assert len(vol_ev) == 0


def test_low_rvol_does_not_create_opposing_vote():
    """Low volume (0.4x) on an up-move should NOT cast a SELL vote."""
    snap = {
        "live_price": 2400.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "volume": {
            "1h": {
                "change_pct": 0.45,
                "session_rvol": {
                    "rvol": 0.4, "session": "LONDON", "sample_count": 12,
                    "sample_sufficient": True, "baseline_type": "session_historical",
                    "interpretation": "Light LONDON volume (0.4x baseline)"
                }
            }
        }
    }
    board = compute_board(snap)
    vol_ev = [e for e in board["evidence"] if "Volume confirm" in e["name"]]
    assert len(vol_ev) == 0  # No vote, definitely not an opposing SELL vote


# ═════════════════════════════════════════════════════════════════════════════
#  Regression: WAIT/NEUTRAL/NONE elimination (Aug 2026)
# ═════════════════════════════════════════════════════════════════════════════

def _minimal_snap(**overrides):
    """Minimal snapshot with enough structure for compute_board to run."""
    base = {
        "live_price": 3350.0,
        "sources": {"4h": "Twelve Data", "1h": "Twelve Data"},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "ema": {"1h": {}},
        "rsi": {"1h": 55},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
        "key_levels": [],
        "macd": {"1h": None},
        "bollinger": {"1h": None},
        "volume": {"1h": None},
        "vwap": {"1h": None},
        "rsi_divergence": {"1h": None},
    }
    base.update(overrides)
    return base


def test_regression_board_never_returns_wait_verdict():
    """FIX-5: compute_board() must NEVER return verdict='WAIT' for valid data.
    The old code hardcoded WAIT in compute_board's return dict."""
    snap, board = _board_from_trending()
    assert board.get("verdict") != "WAIT", (
        "compute_board returned verdict=WAIT for a valid snapshot"
    )
    # Also test with a conflicting-market snapshot
    snap2 = _minimal_snap(
        structure={"4h": {"regime": "bearish"}, "1h": {"regime": "bullish"}},
        rsi={"1h": 55},
    )
    board2 = compute_board(snap2)
    assert board2.get("verdict") != "WAIT", (
        "compute_board returned verdict=WAIT for conflicting-market snapshot"
    )


def test_regression_board_directional_confidence_not_none():
    """FIX-6: Board directional_confidence must NEVER be NONE for valid data.
    The old code returned NONE when agreement was below quality floors."""
    snap, board = _board_from_trending()
    assert board["directional_confidence"] != "NONE", (
        "Board directional_confidence is NONE for a valid trending snapshot"
    )
    # Conflicting market — still should not be NONE (may be LOW)
    snap2 = _minimal_snap(
        structure={"4h": {"regime": "bearish"}, "1h": {"regime": "bullish"}},
    )
    board2 = compute_board(snap2)
    assert board2["directional_confidence"] != "NONE", (
        "Board directional_confidence is NONE for conflicting-market snapshot"
    )


def test_regression_board_why_signal_no_neutral_text():
    """FIX-7: Board why_signal must never contain 'NEUTRAL. WAIT.' text."""
    snap, board = _board_from_trending()
    why = board.get("why_signal", "")
    assert "NEUTRAL. WAIT." not in why, (
        f"Board why_signal contains 'NEUTRAL. WAIT.': {why[:100]}"
    )


def test_regression_board_direction_is_buy_or_sell():
    """Board direction must always be 'buy' or 'sell' for valid data."""
    snap, board = _board_from_trending()
    assert board["direction"] in ("buy", "sell"), (
        f"Board direction is {board['direction']!r}, expected 'buy' or 'sell'"
    )


def test_regression_tie_breaker_always_returns_direction():
    """FIX-8: _apply_tie_breaker() must always return ('buy'|'sell', weight).
    Never returns NEUTRAL or None."""
    from advanced.board import _apply_tie_breaker
    # Empty snap — falls through to default (buy)
    side, weight = _apply_tie_breaker({}, 10, 10)
    assert side in ("buy", "sell"), (
        f"_apply_tie_breaker returned side={side!r}"
    )
    # Bullish snap
    side2, _ = _apply_tie_breaker(
        {"structure": {"4h": {"regime": "bullish"}}}, 10, 10
    )
    assert side2 in ("buy", "sell")
    # Bearish snap
    side3, _ = _apply_tie_breaker(
        {"structure": {"4h": {"regime": "bearish"}}}, 10, 10
    )
    assert side3 in ("buy", "sell")


def test_regression_conflicting_market_has_direction():
    """Conflicting 4H-bearish + 1H-bullish market must still produce a direction."""
    snap = _minimal_snap(
        structure={"4h": {"regime": "bearish"}, "1h": {"regime": "bullish"}},
    )
    board = compute_board(snap)
    assert board["direction"] in ("buy", "sell"), (
        f"Conflicting market: direction={board['direction']!r}"
    )
    assert board["verdict"] in ("TRADE",), (
        f"Conflicting market: verdict={board['verdict']!r}"
    )
    assert board["directional_confidence"] != "NONE", (
        f"Conflicting market: directional_confidence=NONE"
    )


def test_regression_board_evidence_sides_always_set():
    """Every evidence item with weight > 0 must have a side (buy or sell)."""
    snap, board = _board_from_trending()
    for e in board.get("evidence", []):
        if e.get("weight", 0) > 0:
            assert e.get("side") in ("buy", "sell"), (
                f"Evidence '{e.get('name')}' has weight={e.get('weight')} "
                f"but side={e.get('side')!r}"
            )


# ── Merge board directional field propagation (Fix 1 regression) ─────────────

def test_merge_board_propagates_directional_confidence():
    """merge_board must copy directional_confidence from board to signal
    when the signal is missing it — this was the root cause of the
    directional_confidence=None production regression."""
    from advanced.merge import merge_board

    snap, board = _board_from_trending()
    # Verify board actually has directional_confidence set
    assert board.get("directional_confidence") is not None, (
        "Test setup: board has no directional_confidence"
    )
    assert board.get("direction") in ("buy", "sell"), (
        f"Test setup: board direction={board.get('direction')!r}"
    )

    # Signal from Brain LLM — has bias but NOT directional_confidence
    signal = {
        "verdict": "TRADE",
        "bias": "long",
        "entry_zone": {"low": 100.0, "high": 101.0},
        "stop_loss": 99.0,
        "target_1": 103.0,
        "target_2": 105.0,
        "target_3": 107.0,
        "status": "ACTIVE",
        "setup_confidence": {"score": 70, "label": "Good"},
    }

    result = merge_board(signal, board)

    # The key assertion: directional_confidence is now populated
    assert result.get("directional_confidence") is not None, (
        "directional_confidence should have been copied from board"
    )
    assert result["directional_confidence"] == board["directional_confidence"], (
        f"directional_confidence should match board: "
        f"signal={result['directional_confidence']!r}, "
        f"board={board['directional_confidence']!r}"
    )
    # direction_state and direction should also be propagated
    assert result.get("direction_state") is not None, (
        "direction_state should have been copied from board"
    )
    assert result.get("direction") in ("buy", "sell"), (
        f"direction should have been copied from board, got {result.get('direction')!r}"
    )


def test_merge_board_does_not_overwrite_existing_fields():
    """merge_board must NOT overwrite directional_confidence if the signal
    already has a value — only fill when missing/None.

    direction_state is the exception: when the Brain verdict is TRADE with an
    authoritative long/short bias, merge_board normalises direction_state to
    the canonical BUY / SELL (per the permanent no-WAIT directive the signal
    must carry a definitive LONG/SHORT state, never a stale value)."""
    from advanced.merge import merge_board

    snap, board = _board_from_trending()

    # Signal already has directional_confidence set
    signal = {
        "verdict": "TRADE",
        "bias": "long",
        "directional_confidence": "HIGH",
        "direction_state": "STRONG BUY",
        "direction": "buy",
        "entry_zone": {"low": 100.0, "high": 101.0},
        "stop_loss": 99.0,
        "target_1": 103.0,
        "status": "ACTIVE",
    }

    result = merge_board(signal, board)

    # directional_confidence preserved (only filled when missing/None)
    assert result["directional_confidence"] == "HIGH", (
        f"Should keep existing directional_confidence, got {result['directional_confidence']!r}"
    )
    # direction_state normalised to canonical BUY from Brain bias (authoritative)
    assert result["direction_state"] == "BUY", (
        f"Should normalise direction_state to BUY from Brain long bias, got {result['direction_state']!r}"
    )
    assert result["direction"] == "buy"


def test_merge_board_fills_none_directional_confidence():
    """merge_board fills directional_confidence when it exists but is None."""
    from advanced.merge import merge_board

    snap, board = _board_from_trending()

    signal = {
        "verdict": "TRADE",
        "bias": "short",
        "directional_confidence": None,
        "direction_state": None,
        "direction": None,
        "entry_zone": {"low": 100.0, "high": 101.0},
        "stop_loss": 102.0,
        "target_1": 98.0,
        "status": "ACTIVE",
    }

    result = merge_board(signal, board)

    assert result.get("directional_confidence") is not None, (
        "None directional_confidence should be filled from board"
    )
    assert result["directional_confidence"] == board["directional_confidence"]
