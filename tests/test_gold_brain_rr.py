import pytest
from advanced.gold_brain import run_gold_brain_analysis, _compute_execution_eligibility, _build_gold_brain_fallback_signal
from advanced.geometry_engine import _compute_rr

def test_rr_0_67_hard_failure():
    sig = {
        "verdict": "TRADE",
        "bias": "long",
        "rr_value": 0.67,
        "reward_risk": "1:0.67",
        "exec_rr_ok": False,
        "rr_ok": False
    }
    eligible, blockers = _compute_execution_eligibility(sig, {})
    assert eligible is False
    assert any("1:0.67" in b or "Hard R:R failure" in b or "floor" in b for b in blockers)

def test_rr_sub_1_0_hard_failure():
    sig = {
        "verdict": "TRADE",
        "bias": "long",
        "rr_value": 0.85,
        "reward_risk": "1:0.85"
    }
    eligible, blockers = _compute_execution_eligibility(sig, {})
    assert eligible is False
    assert any("Hard R:R failure" in b for b in blockers)

def test_rr_borderline_blocked():
    sig = {
        "verdict": "TRADE",
        "bias": "long",
        "rr_value": 1.15,
        "reward_risk": "1:1.15"
    }
    eligible, blockers = _compute_execution_eligibility(sig, {})
    assert eligible is False
    assert any("execution floor 1:1.3" in b for b in blockers)

def test_rr_above_1_3_passes_rr_gate():
    sig = {
        "verdict": "TRADE",
        "bias": "long",
        "rr_value": 1.65,
        "reward_risk": "1:1.65",
        "exec_rr_ok": True
    }
    eligible, blockers = _compute_execution_eligibility(sig, {})
    assert eligible is True
    assert blockers == []

def test_sl_widening_invalidates_rr():
    # Buy entry_high=2389.32, SL=2369.67 (risk=19.65), TP1=2402.56 (reward=13.24) -> R:R=0.67
    rr_val, rr_str, rr_ok, exec_rr_ok = _compute_rr(2385.87, 2389.32, 2369.67, 2402.56, "buy")
    assert rr_val == 0.67
    assert rr_ok is False
    assert exec_rr_ok is False

def test_fallback_cannot_produce_sub_floor_normal_signal():
    snap = {"price": 2384.50, "structure": {"4h": {"regime": "trending"}}}
    board = {"direction": "buy", "entry_zone": {"low": 2383.0, "high": 2386.0}, "stop_loss": 2370.0}
    fallback_sig = _build_gold_brain_fallback_signal(board, snap, {"allowed": True}, "")
    
    assert fallback_sig["rr_value"] >= 1.3
    assert fallback_sig["exec_rr_ok"] is True
    assert fallback_sig["rr_ok"] is True
