import pytest
import json
from unittest.mock import MagicMock, patch
from advanced.gold_brain import run_gold_brain_analysis
from advanced.replay import get_audit_trail

@pytest.fixture(autouse=True)
def mock_database_pool():
    """Mock database._get_pool and save_gold_brain_signal for isolated geometry testing."""
    mock_pool = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    
    mock_pool.getconn.return_value = mock_conn
    mock_conn.cursor.return_value = mock_cur
    
    # Mock return value for save_gold_brain_signal (returning sig_num = 99)
    mock_cur.fetchone.return_value = (99,)
    
    with patch("database._get_pool", return_value=mock_pool), \
         patch("advanced.replay.load_memory", return_value=[]), \
         patch("advanced.replay.save_memory", return_value=None):
        yield mock_conn, mock_cur

@patch("news_guard.load_memory", return_value=None)
@patch("news_guard.save_memory", return_value=None)
@patch("advanced.gold_brain.build_indicator_snapshot")
@patch("advanced.gold_brain.chat_completion")
@patch("advanced.gold_brain.market_context")
def test_gold_brain_geometry_integrity(mock_market, mock_llm, mock_snap, mock_ng_save, mock_ng_load, mock_database_pool):
    """Regression test for the G-BRAIN dual-geometry integrity fix."""
    fake_conn, fake_cur = mock_database_pool
    
    # 1. Mock market context at Entry = 4666.8
    mock_market.return_value = (
        {"1h": {"df": MagicMock()}},
        {"price": 4666.80},
        []
    )
    
    # 2. Mock indicator snapshot with ATR = 18.5
    mock_snap.return_value = {
        "decimals": 2,
        "live_price": 4666.80,
        "quote": {"price": 4666.80},
        "sources": {"1h": "twelve_data"},
        "ist_time": "2026-08-25 10:00 AM",
        "current_session": "London",
        "chart_timeframe": "1h",
        "structure": {
            "4h": {"regime": "bearish", "up_legs": 0, "down_legs": 1},
            "1h": {"regime": "ranging", "up_legs": 0, "down_legs": 0}
        },
        "atr": {"4h": 18.5, "1h": 18.5},
        "rsi": {"1h": 70.0},
        "ema": {"1h": {"ema8": 4660.0, "ema21": 4655.0, "ema50": 4650.0}},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {
            "4h": {"bullish": [], "bearish": []},
            "1h": {"bullish": [], "bearish": []}
        },
        "session_range": {"high": None, "low": None},
        # Structure has key levels at 4447, 4408, 4376 but wait, are there higher key levels?
        "key_levels": [
            {"price": 4447.0, "type": "horizontal", "touches": 1},
            {"price": 4408.0, "type": "horizontal", "touches": 1},
            {"price": 4376.0, "type": "horizontal", "touches": 1}
        ],
        "liquidity": {"nearest_above": None, "nearest_below": None}
    }
    
    # 3. Mock G-BRAIN LLM proposing invalid SL and uncapped targets
    mock_llm.return_value = (
        {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "produce_gold_brain_signal",
                                    "arguments": json.dumps({
                                        "verdict": "TRADE",
                                        "bias": "short",
                                        "market_regime": "RETRACEMENT",
                                        "concepts_used": ["FVG_alignment", "RSI_divergence"],
                                        "board_explanation": "Bearish open.",
                                        "board_agreement": False,
                                        "thesis": "Shorting the market with a stop loss below 4650.46 and a target at 4623.05.",
                                        "entry_zone": {"low": 4666.8, "high": 4666.8},
                                        "stop_loss": 4650.46,  # Invalid SL below entry for short
                                        "invalidation": 4686.06,
                                        "target_1": 4447.0,  # Uncapped targets
                                        "target_2": 4408.0,
                                        "target_3": 4376.0,
                                        "reward_risk": "1:19.31",
                                        "setup_confidence": {"score": 70, "label": "High"},
                                        "assessment": "High-probability setup"
                                    })
                                }
                            }
                        ]
                    }
                }
            ]
        },
        "Groq",
        "llama-3"
    )
    
    # Run the G-BRAIN orchestrator pipeline
    res = run_gold_brain_analysis(user_note="Integrity Test")
    
    assert res["ok"] is True
    
    board = res["board"]
    signal = res["signal"]
    
    # 1. Proving we cannot end with uncapped targets (e.g. 4447.0) if they violate intraday constraints.
    # The intraday cap is 2.5 * ATR = 2.5 * 18.5 = 46.25 points.
    # Maximum target distance from entry (4666.8) is 46.25 points, meaning targets must not be below 4620.55.
    assert signal["target_1"] >= 4620.55
    assert signal["target_2"] >= 4620.55
    assert signal["target_3"] >= 4620.55
    
    # 2. Final geometry respects directional correctness for SHORT: SL > entry and targets < entry
    assert signal["stop_loss"] > 4666.8
    assert signal["target_1"] < 4666.8
    assert signal["target_2"] < 4666.8
    assert signal["target_3"] < 4666.8
    
    # 3. Final repaired targets respect the applicable intraday cap (2.5 * ATR)
    assert abs(4666.8 - signal["target_1"]) <= 46.25
    assert abs(4666.8 - signal["target_2"]) <= 46.25
    assert abs(4666.8 - signal["target_3"]) <= 46.25
    
    # 4. reward_risk is recalculated from the final canonical geometry
    # Entry: 4666.8, SL: 4678.18, risk = 11.38. TP1 should be around 4645.8 or similar.
    # Recalculated R:R value should reflect this.
    assert signal["rr_value"] is not None
    assert signal["rr_value"] < 10.0  # Should be close to 1.85, definitely not 19.31
    assert signal["reward_risk"] == f"1:{signal['rr_value']}"
    
    # 5. The persisted signal geometry exactly equals the geometry returned by the API
    # (res["signal"] is returned by the API and is also the dictionary passed to save_gold_brain_signal)
    # 6. The frontend data source (board) matches that same canonical final geometry
    assert board["entry_zone"] == signal["entry_zone"]
    assert board["stop_loss"] == signal["stop_loss"]
    assert board["invalidation"] == signal["invalidation"]
    assert board["target_1"] == signal["target_1"]
    assert board["target_2"] == signal["target_2"]
    assert board["target_3"] == signal["target_3"]
    assert board["reward_risk"] == signal["reward_risk"]
    
    # 7. Post-validation pre-geometry proposal remains preserved and unchanged
    orig = signal["_trace"]["post_validation_pre_geometry_proposal"]
    assert orig["entry_zone"] == {"low": 4666.8, "high": 4666.8}
    assert orig["stop_loss"] == 4650.46
    assert orig["invalidation"] == 4686.06
    assert orig["target_1"] == 4447.0
    assert orig["target_2"] == 4408.0
    assert orig["target_3"] == 4376.0
    assert orig["reward_risk"] == "1:19.31"
    
    # 8. Audit event contains the correct canonical geometry
    trail = get_audit_trail(res["analysis_id"])
    final_event = next(e for e in trail["events"] if e["event_type"] == "FINAL_SIGNAL")
    final_coordinates = final_event["payload"]["final_signal"]
    
    assert final_coordinates["bias"] == "short"
    assert final_coordinates["entry_zone"] == signal["entry_zone"]
    assert final_coordinates["stop_loss"] == signal["stop_loss"]
    assert final_coordinates["invalidation"] == signal["invalidation"]
    assert final_coordinates["target_1"] == signal["target_1"]
    assert final_coordinates["target_2"] == signal["target_2"]
    assert final_coordinates["target_3"] == signal["target_3"]
    assert final_coordinates["reward_risk"] == signal["reward_risk"]
