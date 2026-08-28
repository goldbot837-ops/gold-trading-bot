"""
Tests for advanced/lifecycle.py — signal lifecycle (ACTIVE / EXPIRED / BLOCKED).

Covers: enrich_signal status/expiry attachment, gate-blocked status,
and status_for time transitions.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta

from advanced.lifecycle import enrich_signal, status_for
from advanced.indicators import IST
from advanced.config import (
    WAIT_CODE_DATA_UNAVAILABLE,
    WAIT_CODE_FUNDA_CONFLICT,
    WAIT_CODE_MARKET_CLOSED,
)


def _trade_signal():
    return {"verdict": "TRADE", "bias": "long", "entry_zone": {"low": 100.0, "high": 101.0}}


def _blocked_board(reason="Market closed"):
    return {"verdict": "TRADE", "blocked": True, "blocked_reason": reason,
            "direction": None, "chart_timeframe": "1h"}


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


def test_enrich_blocked_board_sets_blocked_status():
    """Gate-blocked board → status=BLOCKED with directional signal preserved."""
    signal = {"verdict": "TRADE", "bias": "long", "entry_zone": {"low": 100.0, "high": 101.0}}
    board = _blocked_board(reason="Market closed on weekend")
    enrich_signal(signal, board, {})
    assert signal["status"] == "BLOCKED"
    assert signal["lifecycle"]["status"] == "BLOCKED"
    assert signal["bias"] == "long"  # direction preserved
    assert board["status"] == "BLOCKED"


def test_enrich_fuses_gate_codes_on_blocked():
    """Gate codes are attached to a blocked signal."""
    signal = {"verdict": "TRADE", "bias": "long"}
    board = _blocked_board()
    gates = {"allowed": False, "codes": [WAIT_CODE_MARKET_CLOSED],
             "reasons": ["Weekend"], "soft_flags": [], "warnings": []}
    enrich_signal(signal, board, {}, gates=gates)
    assert signal["status"] == "BLOCKED"
    assert WAIT_CODE_MARKET_CLOSED in signal["wait_codes"]


def test_enrich_no_board_stays_active():
    """Missing board does not produce WAIT — signal stays ACTIVE."""
    signal = {"verdict": "TRADE"}
    enrich_signal(signal, None, {})
    assert signal["status"] == "ACTIVE"
    assert signal["wait_codes"] == []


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


def test_enrich_confluence_wait_does_not_change_status():
    """Confluence material conflict no longer forces WAIT — signal stays ACTIVE.
    Quality is penalized upstream in the pipeline, not here."""
    signal = _trade_signal()
    board = {"verdict": "TRADE", "direction": "buy", "chart_timeframe": "1h"}
    confluence = {"penalty": 18, "wait": True, "flags": ["material_conflict"],
                  "reasons": ["NFP in 1.5h — material conflict"]}
    enrich_signal(signal, board, {}, confluence=confluence)
    assert signal["status"] == "ACTIVE"
    assert signal["wait_codes"] == []
    assert board["status"] == "ACTIVE"


def test_enrich_penalty_only_confluence_keeps_trade_status():
    """Penalty-only confluence (no material conflict) does not change status —
    the signal stays ACTIVE (TRADE) with reduced quality."""
    signal = _trade_signal()
    board = {"verdict": "TRADE", "direction": "buy", "chart_timeframe": "1h"}
    confluence = {"penalty": 10, "wait": False, "flags": ["event_risk"],
                  "reasons": ["CPI at 15:00 UTC"]}
    enrich_signal(signal, board, {"current_session": "NEW_YORK"},
                  confluence=confluence)
    assert signal["status"] == "ACTIVE"
    assert signal["wait_codes"] == []
    assert board["status"] == "ACTIVE"


# ── status_for ───────────────────────────────────────────────────────────────

def _now():
    return datetime(2026, 8, 12, 10, 0, tzinfo=IST)


def test_status_for_empty_returns_active():
    """Empty/None signals default to ACTIVE (verdict is always TRADE now)."""
    assert status_for({}) == "ACTIVE"
    assert status_for(None) == "ACTIVE"


def test_status_for_blocked_stays_blocked():
    assert status_for({"status": "BLOCKED"}) == "BLOCKED"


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


def test_news_blackout_preserves_analysis():
    """Valid technical analysis + active News Blackout must preserve analysis fields while blocking execution."""
    from advanced.lifecycle import validate_and_route_wait

    signal = {
        "verdict": "TRADE",
        "bias": "short",
        "entry_zone": {"low": 2500.0, "high": 2505.0},
        "stop_loss": 2515.0,
        "target_1": 2480.0,
        "target_2": 2460.0,
        "target_3": 2440.0,
        "reward_risk": "1:2.5",
        "rr_value": 2.5,
        "rr_ok": True,
        "exec_rr_ok": True,
        "thesis": "Bearish order block tap.",
        "setup_confidence": {"score": 75, "label": "High"},
    }

    board = {
        "instrument": "XAU/USD",
        "live_price": 2502.0,
        "timeframe": "1h",
        "direction": "sell",
        "direction_state": "SHORT",
        "directional_confidence": "HIGH",
        "trade_quality": 75,
        "quality_label": "High",
        "entry_zone": {"low": 2500.0, "high": 2505.0},
        "stop_loss": 2515.0,
        "target_1": 2480.0,
        "target_2": 2460.0,
        "target_3": 2440.0,
        "confluence": ["fvg_1h", "ob_1h"],
    }

    gates = {
        "allowed": False,
        "codes": ["news_blackout"],
        "reasons": ["NEWS_BLACKOUT (High impact USD Core CPI at 13:00 UTC)"],
    }

    validate_and_route_wait(signal, board, snap={}, gates=gates)

    # 1. Validation state should be BLOCKED
    assert signal["validation_state"] == "BLOCKED"
    assert board["validation_state"] == "BLOCKED"

    # 2. Blocked reasons should contain the specific news blackout reason
    assert "NEWS_BLACKOUT" in signal["blocked_reason"]
    assert "NEWS_BLACKOUT" in board["blocked_reason"]

    # 3. Technical analysis fields must remain fully intact
    assert signal["bias"] == "short"
    assert signal["entry_zone"] == {"low": 2500.0, "high": 2505.0}
    assert signal["stop_loss"] == 2515.0
    assert signal["target_1"] == 2480.0
    assert signal["setup_confidence"]["score"] == 75

    assert board["instrument"] == "XAU/USD"
    assert board["timeframe"] == "1h"
    assert board["direction"] == "sell"
    assert board["directional_confidence"] == "HIGH"
    assert board["trade_quality"] == 75
    assert board["confluence"] == ["fvg_1h", "ob_1h"]

