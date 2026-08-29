"""
Regression test for F-03: Geometry Engine V2 failure must be FAIL-CLOSED.

When build_geometry throws, the signal must:
  A. Preserve direction (LONG or SHORT)
  B. NOT produce WAIT (NO-WAIT invariant)
  C. Become BLOCKED (validation_state = BLOCKED)
  D. Have geometry_validated = False
  E. NOT silently accept raw Brain geometry as validated
  F. Keep execution_eligible = False (SIGNAL_ONLY_MODE)
  G. Generate a quality_warning about geometry failure
  H. Record geometry_engine_failed in trace
"""
import json
import pytest
from unittest.mock import MagicMock, patch
from advanced.gold_brain import run_gold_brain_analysis


@pytest.fixture(autouse=True)
def mock_database_pool():
    """Mock database._get_pool and save_gold_brain_signal."""
    mock_pool = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_pool.getconn.return_value = mock_conn
    mock_conn.cursor.return_value = mock_cur
    mock_cur.fetchone.return_value = (99,)
    with patch("database._get_pool", return_value=mock_pool), \
         patch("advanced.replay.load_memory", return_value=[]), \
         patch("advanced.replay.save_memory", return_value=None):
        yield mock_conn, mock_cur


def _make_market_context():
    """Return a realistic mocked market_context return value."""
    mock_df = MagicMock()
    mock_df.__len__ = MagicMock(return_value=100)
    return (
        {"1h": {"df": mock_df}},
        {"price": 3250.00},
        []
    )


def _make_indicator_snapshot():
    """Return a realistic mocked indicator snapshot."""
    return {
        "decimals": 2,
        "live_price": 3250.00,
        "quote": {"price": 3250.00},
        "sources": {"1h": "twelve_data"},
        "ist_time": "2026-08-29 10:00 AM",
        "current_session": "London",
        "chart_timeframe": "1h",
        "structure": {
            "4h": {"regime": "bullish", "up_legs": 2, "down_legs": 0},
            "1h": {"regime": "bullish", "up_legs": 1, "down_legs": 0}
        },
        "atr": {"4h": 15.0, "1h": 12.0},
        "rsi": {"1h": 65.0},
        "ema": {"1h": {"ema8": 3248.0, "ema21": 3240.0, "ema50": 3230.0}},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {
            "4h": {"bullish": [], "bearish": []},
            "1h": {"bullish": [], "bearish": []}
        },
        "session_range": {"high": 3255.0, "low": 3240.0, "mid": 3247.5, "count": 20},
        "key_levels": [
            {"price": 3230.0, "type": "horizontal", "touches": 2},
            {"price": 3260.0, "type": "horizontal", "touches": 1},
            {"price": 3210.0, "type": "horizontal", "touches": 1}
        ],
        "liquidity": {"nearest_above": 3260.0, "nearest_below": 3230.0}
    }


def _make_llm_response():
    """Return a mocked LLM response producing a LONG signal."""
    return (
        {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "produce_gold_brain_signal",
                            "arguments": json.dumps({
                                "verdict": "TRADE",
                                "bias": "long",
                                "market_regime": "TRENDING_BULL",
                                "concepts_used": ["EMA_alignment", "FVG_alignment"],
                                "board_explanation": "Bullish structure.",
                                "board_agreement": True,
                                "thesis": "Long with entry at 3248, SL at 3235, targets above.",
                                "entry_zone": {"low": 3246.0, "high": 3250.0},
                                "stop_loss": 3235.0,
                                "invalidation": 3228.0,
                                "target_1": 3265.0,
                                "target_2": 3275.0,
                                "target_3": 3285.0,
                                "reward_risk": "1:1.92",
                                "setup_confidence": {"score": 72, "label": "High"},
                                "assessment": "Good bullish setup"
                            })
                        }
                    }]
                }
            }],
        },
        "Groq",
        "llama-3"
    )


@patch("news_guard.load_memory", return_value=None)
@patch("news_guard.save_memory", return_value=None)
@patch("advanced.gold_brain.build_indicator_snapshot")
@patch("advanced.gold_brain.chat_completion")
@patch("advanced.gold_brain.market_context")
@patch("advanced.geometry_engine.build_geometry", side_effect=RuntimeError("Geometry Engine crashed"))
def test_geometry_failure_fail_closed(
    mock_build_geo, mock_market, mock_llm, mock_snap,
    mock_ng_save, mock_ng_load, mock_database_pool
):
    """When Geometry Engine V2 throws, signal must be BLOCKED with direction preserved."""
    mock_market.return_value = _make_market_context()
    mock_snap.return_value = _make_indicator_snapshot()
    mock_llm.return_value = _make_llm_response()

    res = run_gold_brain_analysis(user_note="F-03 Regression Test")

    assert res["ok"] is True

    signal = res["signal"]
    board = res["board"]

    # A. Direction is preserved (Brain proposed LONG)
    assert signal.get("bias") == "long", "Direction must be preserved on geometry failure"

    # B. NO-WAIT invariant: validation_state is never "WAIT"
    assert signal.get("validation_state") != "WAIT", "NO-WAIT invariant violated"
    assert signal.get("validation_state") in ("VALID", "BLOCKED")

    # C. Signal becomes BLOCKED (geometry failure triggers degradation)
    assert signal.get("validation_state") == "BLOCKED", \
        "Signal must be BLOCKED when Geometry Engine V2 fails"
    assert board.get("validation_state") == "BLOCKED", \
        "Board must also be BLOCKED on geometry failure"

    # D. geometry_validated is explicitly False
    assert signal.get("geometry_validated") is False, \
        "geometry_validated must be False when geometry engine fails"

    # E. Raw Brain geometry is NOT silently accepted as validated
    # The Brain proposed entry_zone {3246, 3250} — these may still be on the
    # signal (Brain's raw proposal), but they must NOT have been overwritten
    # by Geometry Engine output (since Geometry Engine never ran successfully).
    trace = signal.get("_trace", {})
    assert trace.get("geometry_engine_failed") is True, \
        "Trace must record geometry_engine_failed = True"
    geo_trace = trace.get("geometry_engine", "")
    assert "FAILED" in str(geo_trace), \
        "Trace geometry_engine must contain FAILED"

    # quality_warning must mention geometry failure
    quality_warning = signal.get("quality_warning", "")
    assert "Geometry Engine" in quality_warning or "geometry" in quality_warning.lower(), \
        "quality_warning must mention geometry failure"

    # F. execution_eligible remains False (SIGNAL_ONLY_MODE)
    assert signal.get("execution_eligible") is False, \
        "execution_eligible must remain False (SIGNAL_ONLY_MODE)"
    blockers = signal.get("execution_blockers", [])
    assert "SIGNAL_ONLY_MODE" in blockers, \
        "SIGNAL_ONLY_MODE must be in execution_blockers"

    # G. Verdict remains TRADE (directional, not WAIT)
    assert signal.get("verdict") == "TRADE", \
        "Verdict must remain TRADE (not WAIT) even when geometry fails"

    # H. Wait codes include geometry_validation_failed
    wait_codes = signal.get("wait_codes", [])
    assert "geometry_validation_failed" in wait_codes, \
        "wait_codes must include geometry_validation_failed"

    # I. Blocked reason mentions geometry
    blocked_reason = signal.get("blocked_reason", "")
    assert "Geometry" in blocked_reason or "geometry" in blocked_reason, \
        "blocked_reason must mention geometry failure"


@patch("news_guard.load_memory", return_value=None)
@patch("news_guard.save_memory", return_value=None)
@patch("advanced.gold_brain.build_indicator_snapshot")
@patch("advanced.gold_brain.chat_completion")
@patch("advanced.gold_brain.market_context")
def test_geometry_success_unchanged(
    mock_market, mock_llm, mock_snap,
    mock_ng_save, mock_ng_load, mock_database_pool
):
    """Normal geometry engine path remains VALID when it succeeds."""
    mock_market.return_value = _make_market_context()
    mock_snap.return_value = _make_indicator_snapshot()
    mock_llm.return_value = _make_llm_response()

    # build_geometry runs normally (not mocked to fail)
    res = run_gold_brain_analysis(user_note="Normal Geometry Test")

    assert res["ok"] is True
    signal = res["signal"]

    # Direction is preserved
    assert signal.get("bias") == "long"

    # geometry_validated is explicitly True on success path
    assert signal.get("geometry_validated") is True, \
        "geometry_validated must be True when geometry engine succeeds"

    # No geometry failure warning
    quality_warning = signal.get("quality_warning", "")
    assert "Geometry Engine" not in quality_warning, \
        "quality_warning must not mention geometry failure on success path"
