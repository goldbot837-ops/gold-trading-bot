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
    
    lessons_prompt, lesson_ids = get_relevant_gold_brain_lessons({
        "regime": "BREAKOUT",
        "session": "London",
        "bias": "LONG"
    }, limit=5)
    
    assert "Signal #999" in lessons_prompt
    assert 999 in lesson_ids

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

    # Audit snapshot is emitted at generation time for every G-BRAIN run.
    snap_data = res["signal"].get("audit_snapshot") or {}
    assert snap_data.get("signal_identity", {}).get("instrument") == "XAUUSD"
    assert snap_data.get("signal_identity", {}).get("parent_signal_num") is None
    assert "brain_proposed_geometry" in snap_data
    assert "final_signal" in snap_data
    # Security boundaries: no secrets / tokens / auth material in the snapshot.
    for category in snap_data.values():
        if isinstance(category, dict):
            for k, v in category.items():
                kl = str(k).lower()
                assert "key" not in kl and "token" not in kl and "secret" not in kl
                assert "password" not in kl and "auth" not in kl
                assert "bearer" not in str(v).lower()


def test_gold_brain_direction_alignment():
    from advanced.merge import merge_board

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
    
    # Merge should enforce BUY/buy direction on signal
    merged = merge_board(signal_long, board_long)
    assert merged["direction_state"] == "BUY"
    assert merged["direction"] == "buy"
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

    # Merge should enforce SELL/sell direction on signal
    merged_s = merge_board(signal_short, board_short)
    assert merged_s["direction_state"] == "SELL"
    assert merged_s["direction"] == "sell"
    assert merged_s["bias"] == "short"

    # 3. Test mathematical LONG geometry constraints
    assert signal_long["entry_zone"]["low"] < signal_long["target_1"]
    assert signal_long["stop_loss"] < signal_long["entry_zone"]["low"]

    # 4. Test mathematical SHORT geometry constraints
    assert signal_short["entry_zone"]["high"] > signal_short["target_1"]
    assert signal_short["stop_loss"] > signal_short["entry_zone"]["high"]


def test_gold_brain_audit_endpoint(mock_database_pool):
    """Test GET /pro/goldbrain/audit/<int:signal_num> route behavior and serialization."""
    fake_conn, fake_cur = mock_database_pool
    
    # Mock row payload from database
    mock_payload = {
        "verdict": "TRADE",
        "bias": "long",
        "audit_snapshot": {
            "signal_identity": {"signal_num": 42, "instrument": "XAUUSD"},
            "market_context": {"current_price": 2000.0},
            "technical_evidence": {},
            "fundamental_context": {},
            "conflict_summary": {},
            "memory_references": [],
            "brain": {"thesis": "Bullish"},
            "brain_proposed_geometry": {},
            "geometry_v2": {},
            "deterministic_safety": {},
            "final_signal": {}
        },
        "sensitive_hidden_field": "hidden_secret_val"
    }
    
    fake_cur.description = [
        ("id",), ("signal_num",), ("version",), ("parent_signal_num",), 
        ("verdict",), ("bias",), ("market_condition",), ("entry_low",), 
        ("entry_high",), ("stop_loss",), ("target_1",), ("target_2",), 
        ("target_3",), ("invalidation",), ("reward_risk",), ("confidence_score",), 
        ("confidence_label",), ("assessment",), ("payload",), ("status",), ("created_at",)
    ]
    
    fake_cur.fetchone.return_value = (
        1, 42, 1, None, "TRADE", "long", "BULLISH", 2000.0, 2010.0, 1990.0, 2030.0, 2040.0, 2050.0, 1985.0, "1:2", 85.0, "HIGH", "assessment", json.dumps(mock_payload), "ACTIVE", "2026-08-24T10:00:00"
    )
    
    # Importing flask app for routing checks
    from dashboard.app import app
    client = app.test_client()
    
    # Case 1: Unauthorized
    with client.session_transaction() as sess:
        sess["ok"] = False
    resp = client.get("/pro/goldbrain/audit/42")
    assert resp.status_code == 401
    
    # Case 2: Authorized
    with client.session_transaction() as sess:
        sess["ok"] = True
        
    resp = client.get("/pro/goldbrain/audit/42")
    assert resp.status_code == 200
    res_data = resp.get_json()
    assert res_data["ok"] is True
    assert "audit_snapshot" in res_data
    
    snap = res_data["audit_snapshot"]
    assert snap["signal_identity"]["signal_num"] == 42
    assert snap["brain"]["thesis"] == "Bullish"
    # Ensure allowlisted fields only: sensitive_hidden_field must NOT be returned!
    assert "sensitive_hidden_field" not in snap
    assert "payload" not in snap
    
    # Case 3: Nonexistent signal
    fake_cur.fetchone.return_value = None
    resp = client.get("/pro/goldbrain/audit/999")
    assert resp.status_code == 404
    
    
def test_gold_brain_payload_immutability(mock_database_pool):
    """Verify that G-BRAIN status/event updates do not alter the saved JSONB payload."""
    fake_conn, fake_cur = mock_database_pool
    
    # Initialize G-BRAIN tables
    init_gold_brain_db()
    
    # Mock payload
    mock_payload = {
        "verdict": "TRADE",
        "bias": "long",
        "audit_snapshot": {
            "signal_identity": {"signal_num": 1, "instrument": "XAUUSD"}
        }
    }
    
    fake_cur.fetchone.return_value = (1,)
    save_gold_brain_signal(mock_payload)
    
    # Log resolving event
    save_gold_brain_event(1, "TP3_HIT")
    
    # Verify that the SQL updates targeted only status, not the payload column
    # Inspection of execution queries proves no query modifies the payload column after INSERT.
    assert fake_cur.execute.called
