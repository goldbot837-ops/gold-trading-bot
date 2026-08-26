import pytest
import json
from unittest.mock import MagicMock, patch
from advanced.gold_brain_db import (
    init_gold_brain_db,
    save_gold_brain_signal,
    get_gold_brain_signals,
    save_gold_brain_event,
    get_gold_brain_events,
    save_gold_brain_lesson,
    get_relevant_gold_brain_lessons,
    process_manual_outcome,
    get_gold_brain_stats
)
from advanced.gold_brain import run_gold_brain_analysis

@pytest.fixture(autouse=True)
def mock_database_pool():
    """Automatically mock database._get_pool, load_memory, and save_memory to isolate tests."""
    mock_pool = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    
    # Mock connection borrow/return flow
    mock_pool.getconn.return_value = mock_conn
    mock_conn.cursor.return_value = mock_cur
    
    with patch("database._get_pool", return_value=mock_pool):
        yield mock_conn, mock_cur

def test_gold_brain_db_lifecycle(mock_database_pool):
    """Verify schema initialization and signal/event/lesson flow with mock database."""
    fake_conn, fake_cur = mock_database_pool
    
    # 1. Initialize schema
    init_gold_brain_db()
    assert fake_cur.execute.called
    
    # 2. Save a signal
    mock_sig = {
        "verdict": "TRADE",
        "bias": "long",
        "market_condition": "BULLISH",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 1990.0,
        "target_1": 2030.0,
        "target_2": 2040.0,
        "target_3": 2050.0,
        "invalidation": 1985.0,
        "reward_risk": "1:2",
        "setup_confidence": {"score": 85, "label": "HIGH"}
    }
    
    # Mock returning sequential ID or version
    fake_cur.fetchone.return_value = (1,)
    
    sig_num = save_gold_brain_signal(mock_sig)
    assert sig_num == 1
    
    # 3. Save event
    success = save_gold_brain_event(1, "TP1_HIT")
    assert success is True
    
    # 4. Save resolving event
    success = save_gold_brain_event(1, "SL_HIT")
    assert success is True
    
    # 5. Fetch signals
    fake_cur.description = [("id",), ("signal_num",), ("version",), ("parent_signal_num",), ("verdict",), ("bias",), ("status",), ("payload",)]
    fake_cur.fetchall.return_value = [
        (1, 1, 1, None, "TRADE", "long", "RESOLVED", json.dumps(mock_sig))
    ]
    signals = get_gold_brain_signals(limit=10)
    assert len(signals) == 1
    assert signals[0]["signal_num"] == 1
    
    # 6. Fetch events
    fake_cur.description = [("id",), ("signal_num",), ("event_type",), ("notes",)]
    fake_cur.fetchall.return_value = [
        (1, 1, "TP1_HIT", ""),
        (2, 1, "SL_HIT", "")
    ]
    events = get_gold_brain_events(1)
    assert len(events) == 2
    assert events[0]["event_type"] == "TP1_HIT"
    assert events[1]["event_type"] == "SL_HIT"
    
    # 7. Process manual outcome
    fake_cur.fetchone.return_value = (1, 1, 1, None, "TRADE", "long", "BULLISH", 2000.0, 2010.0, 1990.0, 2030.0, 2040.0, 2050.0, 1985.0, "1:2", 85.0, "HIGH", "assessment", json.dumps(mock_sig), "RESOLVED", "2026-08-24T10:00:00")
    process_manual_outcome(1)
    assert fake_cur.execute.called

def test_gold_brain_contextual_memory(mock_database_pool):
    """Verify lessons can be retrieved and ranked by context similarity."""
    fake_conn, fake_cur = mock_database_pool
    
    # Mock database rows for get_relevant_gold_brain_lessons
    fake_cur.fetchall.return_value = [
        (999, "tp3_hit", "notes", {
            "market_regime": "BREAKOUT",
            "session": "London",
            "direction": "LONG",
            "is_win": True
        }),
        (1000, "sl_hit", "notes", {
            "market_regime": "RANGING",
            "session": "Asian",
            "direction": "SHORT",
            "is_win": False
        })
    ]
    
    lessons_prompt = get_relevant_gold_brain_lessons({
        "regime": "BREAKOUT",
        "session": "London",
        "bias": "LONG"
    }, limit=5)
    
    assert "Signal #999" in lessons_prompt

@patch("advanced.replay.load_memory", return_value=[])
@patch("advanced.replay.save_memory", return_value=None)
@patch("news_guard.load_memory", return_value=None)
@patch("news_guard.save_memory", return_value=None)
@patch("advanced.gold_brain.build_indicator_snapshot")
@patch("advanced.gold_brain.chat_completion")
@patch("advanced.gold_brain.market_context")
def test_gold_brain_pipeline_execution(mock_market, mock_llm, mock_snap, mock_ng_save, mock_ng_load, mock_save_mem, mock_load_mem, mock_database_pool):
    """Test the Gold Brain analysis orchestrator mock run."""
    fake_conn, fake_cur = mock_database_pool
    
    # Mock market context
    mock_market.return_value = (
        {"1h": {"df": MagicMock()}},
        {"price": 2025.50},
        []
    )
    
    # Mock builder snapshot
    mock_snap.return_value = {
        "decimals": 2,
        "live_price": 2025.50,
        "quote": {"price": 2025.50},
        "sources": {"1h": "twelve_data"},
        "ist_time": "2026-08-24 10:00 AM",
        "current_session": "London",
        "structure": {
            "4h": {"regime": "BREAKOUT", "up_legs": 1, "down_legs": 0},
            "1h": {"regime": "BREAKOUT", "up_legs": 1, "down_legs": 0}
        },
        "atr": {"4h": 15.0, "1h": 8.0},
        "rsi": {"1h": 65.0},
        "ema": {"1h": {"ema8": 2020.0, "ema21": 2015.0, "ema50": 2005.0}},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {
            "4h": {"bullish": [], "bearish": []},
            "1h": {"bullish": [], "bearish": []}
        },
        "session_range": {"high": None, "low": None},
        "key_levels": [],
        "liquidity": {"nearest_above": None, "nearest_below": None}
    }
    
    # Mock LLM tool call return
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
                                        "bias": "long",
                                        "market_regime": "TRENDING",
                                        "concepts_used": ["FVG", "OB"],
                                        "board_explanation": "Aligned.",
                                        "board_agreement": True,
                                        "thesis": "Gold is bullish.",
                                        "entry_zone": {"low": 2020.0, "high": 2022.0},
                                        "stop_loss": 2015.0,
                                        "invalidation": 2010.0,
                                        "target_1": 2035.0,
                                        "target_2": 2045.0,
                                        "target_3": 2055.0,
                                        "reward_risk": "1:2.5",
                                        "setup_confidence": {"score": 75, "label": "HIGH"},
                                        "assessment": "Bullish trend."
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
    
    # Mock return value for max(signal_num)
    fake_cur.fetchone.return_value = (1,)
    
    res = run_gold_brain_analysis(user_note="Test note")
    
    assert res["ok"] is True
    assert res["signal"]["bias"] == "long"
    assert res["execution_eligible"] is False
    assert "SIGNAL_ONLY_MODE" in res["execution_blockers"]
    assert res["signal_num"] == 1


def test_gold_brain_quality_gates():
    """Verify that validate_and_route_wait correctly enforces the quality/safety contract."""
    from advanced.lifecycle import validate_and_route_wait
    from advanced.config import WAIT_CODE_QUALITY_FELL

    # 1. Valid Class-A sniper setup (must remain untouched)
    sig_valid = {
        "verdict": "TRADE",
        "bias": "long",
        "status": "ACTIVE",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 1995.0,
        "target_1": 2025.0,
        "target_2": 2035.0,
        "target_3": 2045.0,
        "rr_value": 2.0,
        "setup_confidence": {"score": 85, "label": "HIGH"}
    }
    board_valid = {
        "verdict": "TRADE",
        "status": "ACTIVE"
    }
    snap_valid = {
        "structure": {
            "4h": {"regime": "bullish"},
            "1h": {"regime": "bullish"}
        }
    }
    validate_and_route_wait(sig_valid, board_valid, snap_valid)
    assert sig_valid["verdict"] == "TRADE"
    assert sig_valid["status"] == "ACTIVE"
    assert sig_valid.get("validation_state") == "VALID"
    assert board_valid["verdict"] == "TRADE"
    assert board_valid["status"] == "ACTIVE"
    assert board_valid.get("validation_state") == "VALID"

    # 2. Conflicting 4H/1H setup resulting in low quality score (< 50)
    sig_conflict = {
        "verdict": "TRADE",
        "bias": "short",
        "status": "ACTIVE",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 2015.0,
        "target_1": 1980.0,
        "target_2": 1970.0,
        "target_3": 1960.0,
        "rr_value": 2.0,
        "setup_confidence": {"score": 45, "label": "Medium"}
    }
    board_conflict = {
        "verdict": "TRADE",
        "status": "ACTIVE"
    }
    snap_conflict = {
        "structure": {
            "4h": {"regime": "bearish"},
            "1h": {"regime": "bullish"}
        }
    }
    validate_and_route_wait(sig_conflict, board_conflict, snap_conflict)
    assert sig_conflict["verdict"] == "TRADE"
    assert sig_conflict["status"] == "ACTIVE"
    assert sig_conflict.get("validation_state") == "WAIT"
    assert WAIT_CODE_QUALITY_FELL in sig_conflict["wait_codes"]
    assert board_conflict["verdict"] == "TRADE"
    assert board_conflict["status"] == "ACTIVE"
    assert board_conflict.get("validation_state") == "WAIT"

    # 3. Final R:R below configured execution floor (1.3)
    sig_low_rr = {
        "verdict": "TRADE",
        "bias": "long",
        "status": "ACTIVE",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 1995.0,
        "target_1": 2012.0,
        "target_2": 2020.0,
        "target_3": 2030.0,
        "rr_value": 0.8,
        "setup_confidence": {"score": 85, "label": "HIGH"}
    }
    board_low_rr = {
        "verdict": "TRADE",
        "status": "ACTIVE"
    }
    snap_low_rr = {
        "structure": {
            "4h": {"regime": "bullish"},
            "1h": {"regime": "bullish"}
        }
    }
    validate_and_route_wait(sig_low_rr, board_low_rr, snap_low_rr)
    assert sig_low_rr["verdict"] == "TRADE"
    assert sig_low_rr["status"] == "ACTIVE"
    assert sig_low_rr.get("validation_state") == "BLOCKED"
    assert board_low_rr["verdict"] == "TRADE"
    assert board_low_rr["status"] == "ACTIVE"
    assert board_low_rr.get("validation_state") == "BLOCKED"

    # 4. Duplicate targets (TP2 == TP3)
    sig_duplicate = {
        "verdict": "TRADE",
        "bias": "long",
        "status": "ACTIVE",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 1990.0,
        "target_1": 2030.0,
        "target_2": 2040.0,
        "target_3": 2040.0,
        "rr_value": 2.0,
        "setup_confidence": {"score": 85, "label": "HIGH"}
    }

    board_duplicate = {
        "verdict": "TRADE",
        "status": "ACTIVE"
    }
    snap_duplicate = {
        "structure": {
            "4h": {"regime": "bullish"},
            "1h": {"regime": "bullish"}
        }
    }
    validate_and_route_wait(sig_duplicate, board_duplicate, snap_duplicate)
    assert sig_duplicate["verdict"] == "TRADE"
    assert sig_duplicate["status"] == "ACTIVE"
    assert sig_duplicate.get("validation_state") == "BLOCKED"


def test_gold_brain_direction_alignment():
    from advanced.merge import merge_board
    from advanced.lifecycle import validate_and_route_wait

    # 1. Test LONG Brain bias vs SELL board
    board_long = {
        "verdict": "TRADE",
        "direction": "bearish",
        "direction_state": "SELL",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 1990.0,
        "target_1": 2020.0,
        "target_2": 2030.0,
        "target_3": 2040.0,
        "reward_risk": "1:2.0",
        "rr_value": 2.0
    }
    signal_long = {
        "verdict": "TRADE",
        "bias": "long",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 1990.0,
        "target_1": 2020.0,
        "target_2": 2030.0,
        "target_3": 2040.0,
        "reward_risk": "1:2.0",
        "rr_value": 2.0,
        "setup_confidence": {"score": 85, "label": "HIGH"}
    }
    
    # Merge should enforce BUY/bullish direction on signal
    merged = merge_board(signal_long, board_long)
    assert merged["direction_state"] == "BUY"
    assert merged["direction"] == "bullish"
    assert merged["bias"] == "long"

    # 2. Test SHORT Brain bias vs BUY board
    board_short = {
        "verdict": "TRADE",
        "direction": "bullish",
        "direction_state": "BUY",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 2020.0,
        "target_1": 1980.0,
        "target_2": 1970.0,
        "target_3": 1960.0,
        "reward_risk": "1:2.0",
        "rr_value": 2.0
    }
    signal_short = {
        "verdict": "TRADE",
        "bias": "short",
        "entry_zone": {"low": 2000.0, "high": 2010.0},
        "stop_loss": 2020.0,
        "target_1": 1980.0,
        "target_2": 1970.0,
        "target_3": 1960.0,
        "reward_risk": "1:2.0",
        "rr_value": 2.0,
        "setup_confidence": {"score": 85, "label": "HIGH"}
    }

    # Merge should enforce SELL/bearish direction on signal
    merged_s = merge_board(signal_short, board_short)
    assert merged_s["direction_state"] == "SELL"
    assert merged_s["direction"] == "bearish"
    assert merged_s["bias"] == "short"

    # 3. Test mathematical LONG geometry constraints
    assert signal_long["entry_zone"]["low"] < signal_long["target_1"]
    assert signal_long["stop_loss"] < signal_long["entry_zone"]["low"]

    # 4. Test mathematical SHORT geometry constraints
    assert signal_short["entry_zone"]["high"] > signal_short["target_1"]
    assert signal_short["stop_loss"] > signal_short["entry_zone"]["high"]



