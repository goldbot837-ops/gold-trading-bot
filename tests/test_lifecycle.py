"""
Tests for advanced/lifecycle.py — signal lifecycle (ACTIVE / WAIT / EXPIRED).

Covers: enrich_signal status/expiry/wait-code attachment, gate-code + board
wait-code fusion, and status_for time transitions.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta

from advanced.lifecycle import enrich_signal, status_for
from advanced.indicators import IST
from advanced.config import (
    WAIT_CODE_NO_CONFLUENCE,
    WAIT_CODE_QUALITY_FELL,
    WAIT_CODE_DATA_UNAVAILABLE,
    WAIT_CODE_MARKET_CLOSED,
)


def _trade_signal():
    return {"verdict": "TRADE", "bias": "long", "entry_zone": {"low": 100.0, "high": 101.0}}


def _wait_board(direction=None):
    return {"verdict": "WAIT", "direction": direction, "chart_timeframe": "1h"}


# ── enrich_signal ────────────────────────────────────────────────────────────

def test_enrich_trade_marks_active_with_expiry():
    signal = _trade_signal()
    board = {"verdict": "TRADE", "direction": "buy", "chart_timeframe": "1h"}
    enrich_signal(signal, board, {"current_session": "NEW_YORK"})
    assert signal["status"] == "ACTIVE"
    assert signal["lifecycle"]["status"] == "ACTIVE"
    assert signal["hold_horizon_hours"] == 12
    assert signal["wait_codes"] == []
    # expires_ist is an ISO timestamp in the future.
    assert signal["expires_ist"].startswith("2026")
    assert datetime.fromisoformat(signal["expires_ist"]) > datetime.now(IST)
    assert board["status"] == "ACTIVE"
    assert board["expires_ist"] == signal["expires_ist"]


def test_enrich_wait_no_confluence():
    signal = {"verdict": "WAIT", "bias": "neutral"}
    enrich_signal(signal, _wait_board(direction=None), {})
    assert signal["status"] == "WAIT"
    assert WAIT_CODE_NO_CONFLUENCE in signal["wait_codes"]


def test_enrich_wait_quality_fell():
    """WAIT board with a direction → the direction faded, quality fell."""
    signal = {"verdict": "WAIT", "bias": "long"}
    enrich_signal(signal, _wait_board(direction="buy"), {})
    assert signal["status"] == "WAIT"
    assert WAIT_CODE_QUALITY_FELL in signal["wait_codes"]
    assert WAIT_CODE_NO_CONFLUENCE not in signal["wait_codes"]


def test_enrich_fuses_gate_and_board_codes():
    """Hard gate codes ride alongside the board's own wait code, deduped."""
    signal = {"verdict": "WAIT", "bias": "neutral"}
    gates = {"allowed": False, "codes": [WAIT_CODE_MARKET_CLOSED],
             "reasons": ["Weekend"], "soft_flags": [], "warnings": []}
    enrich_signal(signal, _wait_board(direction=None), {}, gates=gates)
    assert WAIT_CODE_MARKET_CLOSED in signal["wait_codes"]
    assert WAIT_CODE_NO_CONFLUENCE in signal["wait_codes"]
    # Dedup: market_closed appears exactly once.
    assert signal["wait_codes"].count(WAIT_CODE_MARKET_CLOSED) == 1


def test_enrich_data_unavailable_without_board():
    signal = {"verdict": "WAIT"}
    enrich_signal(signal, None, {})
    assert WAIT_CODE_DATA_UNAVAILABLE in signal["wait_codes"]


def test_enrich_replaces_fundamental_reasons():
    """LLM-invented fundamental reasons are replaced by real calendar facts."""
    signal = _trade_signal()
    signal["fundamental_reasons"] = ["Gold is strong this week"]  # invented
    fundamental = {
        "status": "ok",
        "blackout_reason": "",
        "upcoming_events": [
            {"title": "CPI m/m", "time": "2026-08-12 12:30 UTC", "impact": "High"},
        ],
    }
    enrich_signal(signal, {"verdict": "TRADE", "direction": "buy"}, {}, fundamental=fundamental)
    reasons = signal["fundamental_reasons"]
    assert any("CPI m/m" in r for r in reasons)
    assert not any("Gold is strong this week" == r for r in reasons)
    assert signal["fundamental_context"]["status"] == "ok"


# ── status_for ───────────────────────────────────────────────────────────────

def _now():
    return datetime(2026, 8, 12, 10, 0, tzinfo=IST)


def test_status_for_wait_stays_wait():
    assert status_for({"status": "WAIT"}) == "WAIT"
    assert status_for({}) == "WAIT"
    assert status_for(None) == "WAIT"


def test_status_for_active_before_expiry():
    signal = {"status": "ACTIVE", "expires_ist": (_now() + timedelta(hours=5)).isoformat()}
    assert status_for(signal, now_ist=_now()) == "ACTIVE"


def test_status_for_expired_after_expiry():
    signal = {"status": "ACTIVE", "expires_ist": (_now() - timedelta(hours=1)).isoformat()}
    assert status_for(signal, now_ist=_now()) == "EXPIRED"


def test_status_for_reads_nested_lifecycle():
    signal = {"lifecycle": {"status": "ACTIVE",
                            "expires_ist": (_now() - timedelta(minutes=30)).isoformat()}}
    assert status_for(signal, now_ist=_now()) == "EXPIRED"


def test_status_for_active_without_expiry_stays_active():
    """No expiry recorded → never blindly expire an old signal format."""
    signal = {"status": "ACTIVE"}
    assert status_for(signal, now_ist=_now()) == "ACTIVE"
