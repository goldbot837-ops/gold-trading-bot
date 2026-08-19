"""
Regression tests for the trade-level validation layer.

Covers the five checks in advanced/validate_levels.py (price-scale sanity,
monotonic ordering, volatility bounds, intraday reach, R:R defined) and the two
integration points:
  - advanced/board.py compute_board  — deterministic structural levels are
    validated before they reach the Signal Board.
  - advanced/pipeline.py _merge_board — LLM levels (used when the board has a
    direction but could not build structural levels) are validated too, so a
    hallucinated price or a crossed stop never reaches the signal.

Run: python -m pytest tests/test_validation_layer.py -q
"""
import sys
import os
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from advanced.validate_levels import validate_levels
from advanced.board import compute_board
from advanced.pipeline import _merge_board
from advanced.errors import TradeEngineError
from advanced.trade_engine import _validate_signal


# ── Category A: validate_levels unit behaviour ───────────────────────────────

def test_clean_buy_levels_pass_unchanged():
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 105.00, "target_2": 108.00, "target_3": 111.00,
        "reward_risk": "1:2",
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2, tf="4h")
    assert issues == []
    assert out["stop_loss"] == 97.50
    assert out["target_1"] == 105.00
    assert out["reward_risk"] == "1:2.0"


def test_clean_sell_levels_pass_unchanged():
    levels = {
        "entry_zone": {"low": 100.00, "high": 101.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 102.50, "invalidation": 104.00,
        "target_1": 97.00, "target_2": 94.00, "target_3": 91.00,
        "reward_risk": "1:2",
    }
    out, issues = validate_levels(levels, side="sell", price=100.0, atr=1.0,
                                  decimals=2, tf="4h")
    assert issues == []
    assert out["stop_loss"] == 102.50
    assert out["target_1"] == 97.00


def test_crossed_sl_sanitized_buy():
    """SL sitting on/above entry is impossible — pushed below entry."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 99.00, "invalidation": 96.00,
        "target_1": 105.00, "target_2": 108.00, "target_3": 111.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2, tf="4h")
    assert out["stop_loss"] == 98.35          # entry_low - 0.65 ATR
    assert out["stop_loss"] < 99.00
    assert any("SL" in i for i in issues)
    # R:R recomputed from the sanitized risk.
    assert out["rr_value"] == round(5.0 / 1.65, 2)


def test_tp_below_entry_sanitized_buy():
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 99.50, "target_2": 105.00, "target_3": 110.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out["target_1"] == 101.20          # entry_high + 1.2 ATR
    assert out["target_1"] > 100.00


def test_tp_too_close_raised_buy():
    """TP1 closer than 0.3 ATR is noise-tight — pushed out to the floor."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 100.10, "target_2": 103.00, "target_3": 106.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out["target_1"] == 100.30          # entry_high + 0.3 ATR


def test_tp_too_far_clipped_buy():
    """TP1 farther than 12 ATR is off-market — clipped to the ceiling."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 120.00, "target_2": 125.00, "target_3": 130.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2, tf="4h")
    assert out["target_1"] == 112.00          # entry_high + 12 ATR


def test_sl_too_wide_clipped_buy():
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 90.00, "invalidation": 96.00,
        "target_1": 105.00, "target_2": 108.00, "target_3": 111.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out["stop_loss"] == 96.00          # entry_low - 3 ATR


def test_noise_stop_raised_buy():
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 98.99, "invalidation": 96.00,
        "target_1": 105.00, "target_2": 108.00, "target_3": 111.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out["stop_loss"] == 98.95          # entry_low - 0.05 ATR
    assert any("noise stop" in i for i in issues)


def test_intraday_cap_clips_distant_targets():
    """A distant HTF liquidity pool must never become an intraday TP."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 103.00, "target_2": 107.00, "target_3": 112.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2, tf="5m")
    cap = 2.5 * 1.0
    assert out["target_1"] == round(100.0 + cap, 2)
    assert out["target_2"] == round(100.0 + cap, 2)
    assert out["target_3"] == round(100.0 + cap, 2)
    assert any("intraday cap" in i for i in issues)


def test_crossed_sl_sanitized_sell():
    levels = {
        "entry_zone": {"low": 100.00, "high": 101.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 100.00, "invalidation": 104.00,
        "target_1": 97.00, "target_2": 94.00, "target_3": 91.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="sell", price=100.0, atr=1.0,
                                  decimals=2)
    assert out["stop_loss"] == 101.65         # entry_high + 0.65 ATR
    assert out["stop_loss"] > 101.00


def test_price_scale_hallucination_rejected():
    """A level ~10^4 off price is an LLM hallucination — levels dropped."""
    levels = {
        "entry_zone": {"low": 0.0001, "high": 0.0002},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 0.0, "invalidation": None,
        "target_1": 0.5, "target_2": 1.0, "target_3": 1.5,
        "reward_risk": "1:5",
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out is None
    assert any("Price-scale violation" in i for i in issues)


def test_none_and_empty_inputs_noop():
    assert validate_levels(None, side="buy", price=100.0, atr=1.0,
                           decimals=2) == (None, [])
    out, issues = validate_levels({}, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out == {}
    assert issues == []


def test_atr_unavailable_is_noop():
    """Without ATR the layer cannot judge volatility — levels pass unchanged."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 99.00, "invalidation": 96.00,
        "target_1": 105.00, "target_2": 108.00, "target_3": 111.00,
        "reward_risk": None,
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=None,
                                  decimals=2)
    assert out is levels
    assert issues == []


def test_non_numeric_level_rejected():
    """A dict where a price is expected (LLM emitted an object for a number
    field) is structurally invalid — the whole levels set is dropped instead of
    crashing the arithmetic checks with a TypeError."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 105.00, "target_2": {}, "target_3": 111.00,
        "reward_risk": "1:2",
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=1.0,
                                  decimals=2)
    assert out is None
    assert any("Non-numeric level" in i for i in issues)


def test_non_numeric_level_rejected_even_without_atr():
    """Type sanity is independent of ATR availability — a dict is rejected even
    when there is no ATR to judge volatility against (the missing-ATR noop must
    not smuggle a non-numeric level through)."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 105.00, "target_2": {}, "target_3": 111.00,
        "reward_risk": "1:2",
    }
    out, issues = validate_levels(levels, side="buy", price=100.0, atr=None,
                                  decimals=2)
    assert out is None
    assert any("Non-numeric level" in i for i in issues)


def _trade_signal_for_type_test(**kw):
    signal = {
        "verdict": "TRADE", "bias": "long",
        "entry_zone": {"low": 99.0, "high": 100.0},
        "stop_loss": 98.0, "invalidation": 97.0,
        "target_1": 105.0, "target_2": 108.0, "target_3": 111.0,
        "assessment": "balanced test assessment",
    }
    signal.update(kw)
    return signal


def test_trade_signal_rejects_non_numeric_optional_targets():
    for field in ("target_2", "target_3"):
        try:
            _validate_signal(_trade_signal_for_type_test(**{field: {}}))
        except TradeEngineError as exc:
            assert f"non-numeric {field}" in str(exc)
        else:
            raise AssertionError(f"{field} dict was not rejected")


def test_trade_signal_accepts_numeric_or_none_optional_targets():
    for value in (108.0, None):
        signal = _trade_signal_for_type_test(target_2=value, target_3=value)
        assert _validate_signal(signal) is signal


# ── Category B: _merge_board LLM-levels path ─────────────────────────────────

def _board(verdict="TRADE", direction="buy", **kw):
    base = {
        "verdict": verdict,
        "direction": direction,
        "entry_zone": None,
        "live_price": 100.0,
        "atr": 1.0,
        "chart_timeframe": None,
        "trade_quality": 70,
        "quality_label": "High",
    }
    base.update(kw)
    return base


def _signal(**kw):
    base = {
        "verdict": "TRADE",
        "bias": "long",
        "entry_zone": {"low": 99.0, "high": 100.0},
        "stop_loss": 98.0,
        "invalidation": 97.0,
        "target_1": 105.0,
        "target_2": 108.0,
        "target_3": 111.0,
        "reward_risk": "1:2",
    }
    base.update(kw)
    return base


def test_merge_board_hallucinated_llm_levels_penalised_not_wait():
    """LLM levels orders of magnitude off → direction stays, quality heavily penalised."""
    board = _board()          # board: TRADE buy, but no structural levels
    sig = _signal(entry_zone={"low": 0.0001, "high": 0.0002},
                  stop_loss=0.0, target_1=0.5, target_2=1.0, target_3=1.5,
                  reward_risk="1:5")
    _merge_board(sig, board)
    assert sig["verdict"] == "TRADE"
    assert sig["bias"] == "long"
    assert sig["entry_zone"] is None
    assert sig["stop_loss"] is None
    assert "validation" in (sig.get("quality_warning") or "")


def test_merge_board_crossed_llm_sl_sanitized():
    board = _board(chart_timeframe="4h")
    sig = _signal(stop_loss=100.0)            # SL on entry — impossible
    _merge_board(sig, board)
    assert sig["verdict"] == "TRADE"
    assert sig["stop_loss"] == 98.35          # sanitized below entry
    assert sig["target_1"] == 105.0


def test_merge_board_no_llm_entry_zone_noop():
    board = _board()
    sig = _signal(entry_zone=None, stop_loss=None,
                  target_1=None, target_2=None, target_3=None)
    _merge_board(sig, board)
    assert sig["verdict"] == "TRADE"
    assert sig["bias"] == "long"


def test_merge_board_dict_target_2_downgraded_to_wait():
    """Regression: a dict target_2 from the LLM (empty {} for a number field)
    used to crash validate_levels with a TypeError. It must now apply a quality
    penalty and null the levels — never a crash, never a non-numeric level in
    the signal. Verdict stays TRADE."""
    board = _board()          # TRADE buy, but no structural levels
    sig = _signal(target_2={}, target_3=None)
    sig["setup_confidence"] = {"score": 70, "label": "Moderate"}
    _merge_board(sig, board)
    assert sig["verdict"] == "TRADE"
    assert sig["bias"] == "long"
    assert sig["target_1"] is None
    assert sig["target_2"] is None
    assert sig["target_3"] is None
    assert sig["setup_confidence"]["score"] < 70
    assert "rejected" in (sig.get("quality_warning") or "").lower()


def test_merge_board_brain_levels_survive_validation():
    """Brain-primary merge: Brain's own levels survive when board validates them."""
    board = _board(
        entry_zone={"low": 99.5, "high": 100.0},
        stop_loss=97.0, invalidation=96.0,
        target_1=103.0, target_2=106.0, target_3=110.0,
        reward_risk="1:1.5",
    )
    # Brain produces levels consistent with board structure — merge keeps Brain's.
    sig = _signal(entry_zone={"low": 99.5, "high": 100.5}, stop_loss=97.0,
                  target_1=103.0, target_2=106.0, target_3=110.0,
                  reward_risk="1:1.5")

    fixed_levels = {
        "entry_zone": {"low": 99.5, "high": 100.5},
        "stop_loss": 97.0, "invalidation": 96.0,
        "target_1": 103.0, "target_2": 106.0, "target_3": 110.0,
        "reward_risk": "1:1.5",
    }
    with patch("advanced.merge.validate_levels", return_value=(fixed_levels, [])):
        _merge_board(sig, board)
    # Brain is ground truth — its levels are preserved via validated fixed levels.
    assert sig["entry_zone"] == {"low": 99.5, "high": 100.5}
    assert sig["stop_loss"] == 97.0
    assert sig["target_1"] == 103.0
    assert sig["reward_risk"] == "1:1.5"


def test_merge_board_board_conflict_penalises_quality():
    """Board says SELL while Brain says BUY → Brain wins, quality penalised."""
    board = _board(
        direction="sell",
        entry_zone={"low": 100.0, "high": 100.5},
        stop_loss=101.0, invalidation=101.5,
        target_1=99.0, target_2=98.0, target_3=97.0,
        reward_risk="1:1.5",
    )
    sig = _signal(entry_zone={"low": 100.0, "high": 100.5}, stop_loss=99.0,
                  target_1=102.0, reward_risk="1:1.5")
    _merge_board(sig, board)
    # Brain's direction is preserved — board disagreement is informational.
    assert sig["verdict"] == "TRADE"
    assert sig["bias"] == "long"
    assert sig["entry_zone"] is not None


# ── Category C: compute_board structural-levels integration ──────────────────

def _buy_snap():
    return {
        "live_price": 2405.0,
        "decimals": 2,
        "atr": {"4h": 18.5, "1h": 9.2},
        "key_levels": [{"price": 2405.5, "touches": 3}],
        "liquidity": {"nearest_above": None, "nearest_below": None},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
        "structure": {"4h": {"regime": "bullish", "up_legs": 3, "down_legs": 1},
                      "1h": {"regime": "bullish", "up_legs": 2, "down_legs": 1}},
        "ema": {"1h": {"ema8": 2408.0, "ema21": 2402.0, "ema50": 2396.0}},
        "rsi": {"1h": 58},
        "ist_time": "2026-08-09T10:00:00",
        "current_session": "asia",
        "sources": {"4h": "yfinance", "1h": "yfinance"},
    }


def test_compute_board_sanitizes_noise_tight_tp1():
    """A key level 0.5pt above a 2405 gold price is 0.05 ATR from entry on the
    button flow (1H ATR=9.2) — the validator must push TP1 out to the 0.3 ATR
    floor and report the fix."""
    board = compute_board(_buy_snap(), instrument="XAU/USD", decimals=2)
    assert board["verdict"] == "TRADE"
    # Button flow uses 1H ATR (9.2); entry_high = market price 2405.0;
    # TP1 raised from 2405.5 to 2405+0.3*9.2 = 2407.76.
    assert board["target_1"] == round(2405.0 + 0.3 * 9.2, 2)
    assert any("TP1 distance" in w for w in board["warnings"])
    # Ordering intact after sanitization: SL < entry < TP1 < TP2 < TP3.
    assert board["stop_loss"] < 2405.0
    assert board["target_1"] < board["target_2"] < board["target_3"]


def test_compute_board_full_ladder_and_rr():
    """Every tradeable board carries a full 3-target ladder and a defined R:R."""
    board = compute_board(_buy_snap(), instrument="XAU/USD", decimals=2)
    for t in ("target_1", "target_2", "target_3"):
        assert board[t] is not None, f"{t} missing on a TRADE board"
    assert board["reward_risk"] is not None
    assert board["rr_value"] > 0


def test_compute_board_no_direction_blocked_trade():
    """No directional evidence → TRADE board with direction=None and low quality."""
    snap = _buy_snap()
    snap["structure"] = {"4h": {"regime": "range"}, "1h": {"regime": "range"}}
    snap["ema"] = {"1h": {"ema8": 2402.0, "ema21": 2402.0, "ema50": 2402.0}}
    snap["rsi"] = {"1h": 50}
    snap["key_levels"] = []
    board = compute_board(snap, instrument="XAU/USD", decimals=2)
    assert board["verdict"] == "TRADE"
    assert board["direction"] is None
    assert board["trade_quality"] < 50


# ── Category D: button-flow (tf=None) intraday contract ──────────────────────

def test_button_flow_default_is_intraday_capped():
    """tf=None (button flow, no chart) must behave like 1H intraday: the
    2.5×ATR intraday cap applies so chartless analyses never emit multi-day
    targets. This is the fix for the pre-Phase-A bug where button flow
    silently used the 4H ATR and skipped the intraday cap entirely."""
    levels = {
        "entry_zone": {"low": 99.00, "high": 100.00},
        "entry_kind": "market", "entry_note": "",
        "stop_loss": 97.50, "invalidation": 96.00,
        "target_1": 103.00, "target_2": 107.00, "target_3": 112.00,
        "reward_risk": None,
    }
    cap = 2.5  # 2.5 × ATR(1.0) = 2.5
    # tf=None should apply the same intraday cap as an explicit "1h"
    out_none, issues_none = validate_levels(levels, side="buy", price=100.0,
                                            atr=1.0, decimals=2, tf=None)
    out_1h, issues_1h = validate_levels(levels, side="buy", price=100.0,
                                         atr=1.0, decimals=2, tf="1h")
    assert out_none["target_1"] == out_1h["target_1"] == round(100.0 + cap, 2)
    assert out_none["target_2"] == out_1h["target_2"] == round(100.0 + cap, 2)
    assert out_none["target_3"] == out_1h["target_3"] == round(100.0 + cap, 2)
    assert any("intraday cap" in i for i in issues_none)
    # tf="4h" should NOT apply the intraday cap (uses 12×ATR ceiling instead)
    out_4h, _ = validate_levels(levels, side="buy", price=100.0,
                                atr=1.0, decimals=2, tf="4h")
    assert out_4h["target_1"] == 103.00


def test_board_levels_button_flow_caps_target_reach_at_source():
    """Change-3 source fix: board_levels._levels_for with tf=None (button flow)
    must treat the chart as intraday, capping target reach at 2.5×ATR so a
    distant key level never becomes the TP1 at the source (previously only the
    downstream validator caught it)."""
    from advanced.board_levels import _levels_for
    # Key level 3×ATR above entry — beyond the 2.5×ATR intraday cap, and there
    # is no closer structure, so a bare ladder is built from ATR steps.
    snap = {
        "key_levels": [{"price": 2408.0, "touches": 3}],
        "liquidity": {"nearest_above": None, "nearest_below": None},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
    }
    levels, err = _levels_for(snap, side="buy", price=2405.0, atr=1.0,
                              decimals=2, tf=None)
    assert err is None
    cap = round(2405.0 + 2.5 * 1.0, 2)          # 2407.50
    # The distant level (2408.0) is NOT the TP1 — the ladder is ATR-stepped.
    assert levels["target_1"] == round(2405.0 + 1.2 * 1.0, 2)
    assert levels["target_1"] <= cap
    assert levels["target_2"] <= cap
    assert levels["target_3"] <= cap
    # Same snap on a 4H chart (uncapped reach) WOULD take the key level.
    levels_4h, _ = _levels_for(snap, side="buy", price=2405.0, atr=1.0,
                               decimals=2, tf="4h")
    assert levels_4h["target_1"] == 2408.0
