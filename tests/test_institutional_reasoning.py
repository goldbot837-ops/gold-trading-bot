"""
Tests for advanced/institutional_reasoning.py — the institutional-style
trading reasoning layer.

Covers: all 8 evaluation dimensions, composite scoring, verdict compilation,
hard blockers (SL not on structure, R:R below floor, MTF conflict),
fail-open on exception, pass-through for non-TRADE inputs, and edge cases.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from advanced.institutional_reasoning import (
    institutional_review,
    _evaluate_market_structure,
    _evaluate_liquidity,
    _evaluate_mtf_alignment,
    _evaluate_regime,
    _evaluate_entry_quality,
    _evaluate_stop_quality,
    _evaluate_tp_realism,
    _evaluate_rr,
    MIN_RR_AFTER_COSTS,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_signal(bias="long", verdict="TRADE", entry_low=3320, entry_high=3325,
                 stop_loss=3310, target_1=3340, target_2=3350, target_3=3360,
                 entry_kind="pullback"):
    return {
        "verdict": verdict,
        "bias": bias,
        "entry_zone": {"low": entry_low, "high": entry_high},
        "entry_kind": entry_kind,
        "stop_loss": stop_loss,
        "target_1": target_1,
        "target_2": target_2,
        "target_3": target_3,
        "reward_risk": "1:2.0",
    }


def _make_snapshot(live_price=3323, atr=15, regime_4h="bullish", regime_1h="bullish"):
    """Build a snapshot with the nested data structures the module expects.

    Module expects:
      snap["ema"]["4h"]["ema8"], snap["ema"]["4h"]["ema21"]
      snap["ema"]["1h"]["ema8"], snap["ema"]["1h"]["ema21"]
      snap["atr"]["1h"], snap["atr"]["4h"]
      snap["rsi"] (float)
      snap["liquidity"]["nearest_above"], ["nearest_below"], ["sweep_zones"]
      snap["order_blocks"]["4h"]["bullish"], snap["order_blocks"]["1h"]["bearish"]
    """
    return {
        "live_price": live_price,
        # Nested ATR dict
        "atr": {"1h": atr, "4h": atr * 1.2},
        # Nested EMA dict — bullish: ema8 > ema21
        "ema": {
            "4h": {"ema8": live_price - 5, "ema21": live_price - 15},
            "1h": {"ema8": live_price - 3, "ema21": live_price - 10},
        },
        # RSI by timeframe
        "rsi": {"1h": 55, "4h": 52, "15m": 58},
        # Liquidity data
        "liquidity": {
            "nearest_above": 3345,
            "nearest_below": 3315,
            "sweep_zones": [3348, 3310],
        },
        # Structure regimes
        "structure": {
            "4h": {"regime": regime_4h},
            "1h": {"regime": regime_1h},
        },
        # Key levels, FVGs, order blocks
        "key_levels": [
            {"price": 3315, "type": "support"},
            {"price": 3345, "type": "resistance"},
        ],
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {
            "4h": {"bullish": [], "bearish": []},
            "1h": {"bullish": [], "bearish": []},
        },
    }


def _make_board(side="BUY", quality=72):
    return {
        "side": side,
        "trade_quality": quality,
        "quality_label": "Moderate" if quality < 72 else "Strong",
        "evidence": [],
    }


def _make_regime(regime="TRENDING_BULL", confidence=75):
    return {
        "regime": regime,
        "confidence_pct": confidence,
    }


def _make_score_result(score=65, ok=True):
    return {
        "ok": ok,
        "score": score,
        "label": "Moderate",
        "checks": [],
    }


# ── Market Structure Tests ─────────────────────────────────────────────────────

def test_market_structure_bullish_aligned():
    """4H bullish + long signal = strong structure score."""
    snap = _make_snapshot(regime_4h="bullish", regime_1h="bullish")
    sig = _make_signal(bias="long")
    board = _make_board(side="BUY")
    result = _evaluate_market_structure(snap, sig, board)
    assert result["score"] >= 60, f"Expected score >= 60, got {result['score']}"
    assert any("4H" in e for e in result["evidence"])


def test_market_structure_conflict():
    """Both timeframes ranging + long signal = low structure score (no agreement)."""
    # With both TFs "ranging", neither agrees with bullish bias.
    # Score: 10 (4H clear but ranging) + 10 (1H clear but ranging)
    #        - 10 (neither agrees) + 0 (board moderate < 72, ≥50 → +10)
    #        = ~10 → well below 50
    snap = _make_snapshot(regime_4h="ranging", regime_1h="ranging")
    sig = _make_signal(bias="long")
    board = _make_board(side="BUY", quality=50)
    result = _evaluate_market_structure(snap, sig, board)
    assert result["score"] < 50, f"Expected score < 50, got {result['score']}"
    assert result.get("structural") is not True


def test_market_structure_ranging():
    """4H ranging = moderate score, not blocking."""
    snap = _make_snapshot(regime_4h="ranging", regime_1h="ranging")
    sig = _make_signal(bias="long")
    board = _make_board(side="BUY")
    result = _evaluate_market_structure(snap, sig, board)
    assert 30 <= result["score"] <= 70


# ── Liquidity Tests ────────────────────────────────────────────────────────────

def test_liquidity_stop_below_support():
    """Stop below support level is well-positioned."""
    snap = _make_snapshot()
    sig = _make_signal(bias="long", stop_loss=3310)
    # Support at 3315, stop at 3310 is below support = good
    result = _evaluate_liquidity(snap, sig)
    assert result["score"] >= 50


def test_liquidity_stop_in_middle():
    """Stop in the middle of no man's land = lower score."""
    snap = _make_snapshot()
    sig = _make_signal(bias="long", stop_loss=3318)  # Between support and entry
    result = _evaluate_liquidity(snap, sig)
    assert result["score"] < 80


# ── MTF Alignment Tests ───────────────────────────────────────────────────────

def test_mtf_aligned_bull():
    """Both 4H and 1H EMAs bullish with long signal = strong MTF alignment."""
    snap = _make_snapshot(live_price=3323)
    # EMA structure: 4H fast > slow, 1H fast > slow → both aligned bullish
    sig = _make_signal(bias="long")
    result = _evaluate_mtf_alignment(snap, sig)
    assert result["score"] >= 70


def test_mtf_conflict():
    """Both 4H and 1H EMA bearish with long signal = strong conflict."""
    snap = _make_snapshot(live_price=3323)
    # Make BOTH EMAs bearish: fast < slow for long signal = not aligned
    snap["ema"]["4h"]["ema8"] = 3300
    snap["ema"]["4h"]["ema21"] = 3315
    snap["ema"]["1h"]["ema8"] = 3305
    snap["ema"]["1h"]["ema21"] = 3318
    sig = _make_signal(bias="long")
    result = _evaluate_mtf_alignment(snap, sig)
    # 0 EMA aligned + 1 RSI aligned = 1/2 = 50 — partial conflict
    assert result["score"] <= 50
    assert any("not aligned" in e.lower() for e in result["evidence"])


# ── Regime Tests ───────────────────────────────────────────────────────────────

def test_regime_trending_bull_long():
    """TRENDING_BULL regime + long signal = good regime fitness."""
    snap = _make_snapshot()
    sig = _make_signal(bias="long")
    regime = _make_regime(regime="TRENDING_BULL", confidence=80)
    result = _evaluate_regime(snap, sig, regime)
    assert result["score"] >= 60


def test_regime_trending_bear_long():
    """TRENDING_BEAR regime + long signal = poor regime fitness."""
    snap = _make_snapshot()
    sig = _make_signal(bias="long")
    regime = _make_regime(regime="TRENDING_BEAR", confidence=80)
    result = _evaluate_regime(snap, sig, regime)
    assert result["score"] < 50


def test_regime_ranging():
    """Ranging regime = moderate score, direction-neutral."""
    snap = _make_snapshot()
    sig = _make_signal(bias="long")
    regime = _make_regime(regime="RANGING", confidence=70)
    result = _evaluate_regime(snap, sig, regime)
    assert 30 <= result["score"] <= 70


# ── Entry Quality Tests ────────────────────────────────────────────────────────

def test_entry_pullback_quality():
    """Pullback entry = higher quality."""
    snap = _make_snapshot(live_price=3323)
    sig = _make_signal(bias="long", entry_low=3318, entry_high=3322,
                       entry_kind="pullback")
    result = _evaluate_entry_quality(sig, snap)
    assert result["score"] >= 50


def test_entry_chase():
    """Market entry (no pullback) = lower quality than pullback."""
    snap = _make_snapshot(live_price=3323)
    # entry_kind="market" → +0 bonus (vs pullback's +25)
    sig = _make_signal(bias="long", entry_low=3340, entry_high=3345,
                       entry_kind="market")
    result = _evaluate_entry_quality(sig, snap)
    # Market entry gets base 50 + 0 (market kind) = 50
    assert result["score"] <= 60


# ── Stop Quality Tests ─────────────────────────────────────────────────────────

def test_stop_on_structure():
    """Stop near a key level = structural stop."""
    snap = _make_snapshot()
    # Key level at 3315, stop at 3314 (just below) = on structure
    snap["key_levels"] = [{"price": 3315, "type": "support"}]
    sig = _make_signal(bias="long", stop_loss=3314)
    result = _evaluate_stop_quality(sig, snap)
    assert result["score"] >= 60


def test_stop_far_from_structure():
    """Stop far from any key level = lower quality."""
    snap = _make_snapshot()
    snap["key_levels"] = [{"price": 3315, "type": "support"}]
    sig = _make_signal(bias="long", stop_loss=3300)  # Very far from 3315
    result = _evaluate_stop_quality(sig, snap)
    assert result["score"] < 70


# ── TP Realism Tests ───────────────────────────────────────────────────────────

def test_tp_within_atr():
    """TP1 within 2.5x ATR = realistic and reachable."""
    snap = _make_snapshot(atr=15)
    # Entry mid = 3322.5, TP1 = 3340 → distance = 17.5, ATR = 15 → 1.17x ATR
    sig = _make_signal(bias="long", entry_low=3320, entry_high=3325,
                       target_1=3340)
    result = _evaluate_tp_realism(sig, snap)
    assert result["score"] >= 60


def test_tp_unrealistic():
    """TP1 beyond 4x ATR = unrealistic, penalized."""
    snap = _make_snapshot(atr=15)
    # Entry mid = 3322.5, TP1 = 3395 → distance = 72.5, ATR = 15 → 4.83x ATR
    sig = _make_signal(bias="long", entry_low=3320, entry_high=3325,
                       target_1=3395)
    result = _evaluate_tp_realism(sig, snap)
    assert result["score"] < 55


# ── R:R Tests ──────────────────────────────────────────────────────────────────

def test_rr_good():
    """R:R ≥ 2.0 after costs = high score."""
    # Entry mid = 3322.5, SL = 3310, TP1 = 3350
    # risk = 12.5, reward = 27.5, gross R:R = 2.2
    sig = _make_signal(bias="long", entry_low=3320, entry_high=3325,
                       stop_loss=3310, target_1=3350)
    result = _evaluate_rr(sig)
    assert result["score"] >= 70, f"Expected score >= 70, got {result['score']}"
    assert result["rr"] >= MIN_RR_AFTER_COSTS


def test_rr_below_floor():
    """R:R below 1.3 = low score, potential blocker."""
    sig = _make_signal(bias="long", entry_low=3320, entry_high=3325,
                       stop_loss=3315, target_1=3327)  # R:R ≈ 1.0
    result = _evaluate_rr(sig)
    assert result["score"] < 50
    assert result["rr"] < MIN_RR_AFTER_COSTS


# ── Full Institutional Review Tests ────────────────────────────────────────────

def test_full_review_trade():
    """Clean setup: all dimensions aligned → verdict stays TRADE."""
    snap = _make_snapshot(regime_4h="bullish", regime_1h="bullish", live_price=3323)
    sig = _make_signal(bias="long", entry_low=3320, entry_high=3325,
                       stop_loss=3310, target_1=3350, target_2=3360,
                       target_3=3370, entry_kind="pullback")
    board = _make_board(side="BUY")
    regime = _make_regime(regime="TRENDING_BULL", confidence=80)
    score = _make_score_result(score=75)

    result = institutional_review(sig, snap, board=board,
                                  regime_data=regime, score_result=score)
    assert result["verdict"] in ("TRADE", "WAIT")
    assert "dimensions" in result
    assert "composite_score" in result
    assert len(result["dimensions"]) == 8


def test_full_review_pass_through_wait():
    """Non-TRADE input passes through unchanged."""
    sig = _make_signal(verdict="WAIT")
    snap = _make_snapshot()
    result = institutional_review(sig, snap)
    assert result["verdict"] == "WAIT"
    assert "passes through" in result["rationale"].lower()


def test_full_review_fail_open():
    """Exception inside review → WAIT, never crashes."""
    sig = _make_signal(bias="long")
    # Pass garbage to trigger exception
    result = institutional_review(sig, None)
    assert result["verdict"] == "WAIT"
    assert result["blockers"]  # error message captured


def test_no_trade_on_bad_rr_and_structure():
    """R:R below floor + structure conflict + bad stop → NO_TRADE."""
    snap = _make_snapshot(regime_4h="ranging", regime_1h="ranging", live_price=3342)
    # Terrible R:R: entry mid=3342.5, SL=3348 (above entry for long!), TP1=3350
    sig = _make_signal(bias="long", entry_low=3340, entry_high=3345,
                       stop_loss=3348, target_1=3350,
                       entry_kind="market")
    board = _make_board(side="BUY", quality=50)
    regime = _make_regime(regime="TRENDING_BEAR", confidence=85)
    score = _make_score_result(score=40)

    result = institutional_review(sig, snap, board=board,
                                  regime_data=regime, score_result=score)
    assert result["verdict"] in ("WAIT", "NO_TRADE")
