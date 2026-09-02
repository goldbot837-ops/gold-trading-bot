"""
Unit tests for Structural Validation Consistency & Signal #151 Safety.
"""
import pytest
from advanced.scoring import _sl_on_structure, score_signal


def test_a_long_swing_low_structural_validation():
    """TEST A — LONG swing-low structural validation."""
    signal = {"bias": "long", "entry_zone": {"low": 4454.4, "high": 4458.4}, "stop_loss": 4444.03}
    snapshot = {
        "live_price": 4450.1,
        "key_levels": [],
        "structure": {
            "1h": {"swing_lows": [4444.64, 4458.71]}
        }
    }
    ok, msg = _sl_on_structure(signal, snapshot)
    assert ok is True, f"Expected _sl_on_structure to recognize 4444.64 swing low, got {msg}"
    assert "4444" in msg or "levels" in msg


def test_b_short_swing_high_structural_validation():
    """TEST B — SHORT swing-high structural validation."""
    signal = {"bias": "short", "entry_zone": {"low": 4450.0, "high": 4454.0}, "stop_loss": 4465.0}
    snapshot = {
        "live_price": 4452.0,
        "key_levels": [],
        "structure": {
            "1h": {"swing_highs": [4464.2]}
        }
    }
    ok, msg = _sl_on_structure(signal, snapshot)
    assert ok is True, f"Expected _sl_on_structure to recognize 4464.2 swing high, got {msg}"


def test_c_long_order_block_structural_validation():
    """TEST C — LONG Order Block structural validation."""
    signal = {"bias": "long", "entry_zone": {"low": 4454.4, "high": 4458.4}, "stop_loss": 4440.0}
    snapshot = {
        "live_price": 4450.0,
        "key_levels": [],
        "order_blocks": {
            "4h": {"bullish": [{"bottom": 4439.5, "top": 4445.0}]}
        }
    }
    ok, msg = _sl_on_structure(signal, snapshot)
    assert ok is True, f"Expected _sl_on_structure to recognize OB bottom 4439.5, got {msg}"


def test_d_short_order_block_structural_validation():
    """TEST D — SHORT Order Block structural validation."""
    signal = {"bias": "short", "entry_zone": {"low": 4450.0, "high": 4454.0}, "stop_loss": 4470.0}
    snapshot = {
        "live_price": 4452.0,
        "key_levels": [],
        "order_blocks": {
            "4h": {"bearish": [{"bottom": 4468.0, "top": 4475.0}]}
        }
    }
    ok, msg = _sl_on_structure(signal, snapshot)
    assert ok is True, f"Expected _sl_on_structure to recognize OB bottom 4468.0, got {msg}"


def test_e_non_structural_stop():
    """TEST E — Non-structural stop (floating stop in open air)."""
    signal = {"bias": "long", "entry_zone": {"low": 4454.4, "high": 4458.4}, "stop_loss": 4410.0}
    snapshot = {
        "live_price": 4450.1,
        "key_levels": [{"price": 4500.0}],
        "structure": {"1h": {"swing_lows": [4444.64]}}
    }
    ok, msg = _sl_on_structure(signal, snapshot)
    assert ok is False, f"Expected floating stop 4410.0 to fail, but passed with {msg}"
    assert "no structural level" in msg


def test_f_g_h_signal_151_regression_and_rr_safety():
    """TEST F & G & H — Signal #151 regression & Safety Gates Intact."""
    signal = {
        "bias": "long",
        "verdict": "TRADE",
        "entry_zone": {"low": 4454.4, "high": 4458.4},
        "stop_loss": 4444.03,
        "invalidation": 4444.64,
        "target_1": 4472.96,
        "target_2": 4482.66,
        "target_3": 4488.72,
        "reward_risk": "1:1.01",
        "rr_value": 1.01,
        "exec_rr_ok": False,
        "validation_state": "BLOCKED",
        "execution_eligible": False,
        "execution_blockers": ["RR_BELOW_FLOOR (1.01 vs 1.3)", "SIGNAL_ONLY_MODE"]
    }
    snapshot = {
        "live_price": 4450.1,
        "key_levels": [{"price": 4456.0}, {"price": 4408.0}],
        "structure": {
            "1h": {"swing_lows": [4444.64], "regime": "bearish"},
            "4h": {"swing_lows": [4444.64], "regime": "bullish"}
        }
    }
    # 1. Structural validator must recognize swing low 4444.64
    ok, msg = _sl_on_structure(signal, snapshot)
    assert ok is True, f"Signal #151 SL 4444.03 should pass structural check near 4444.64, got {msg}"

    # 2. Score signal must reject execution (ok = False) and execution_eligible must remain False
    res = score_signal(signal, snapshot)
    assert res["ok"] is False, f"Expected score_signal to reject Signal #151 (ok=False), got {res}"
    assert signal["execution_eligible"] is False


def test_i_long_short_symmetry():
    """TEST I — LONG/SHORT symmetry."""
    snap_long = {"live_price": 100.0, "structure": {"1h": {"swing_lows": [90.0]}}}
    snap_short = {"live_price": 100.0, "structure": {"1h": {"swing_highs": [110.0]}}}

    sig_long = {"bias": "long", "entry_zone": {"low": 98.0, "high": 102.0}, "stop_loss": 89.5}
    sig_short = {"bias": "short", "entry_zone": {"low": 98.0, "high": 102.0}, "stop_loss": 110.5}

    ok_l, _ = _sl_on_structure(sig_long, snap_long)
    ok_s, _ = _sl_on_structure(sig_short, snap_short)

    assert ok_l is True, "LONG structural validation failed"
    assert ok_s is True, "SHORT structural validation failed"
