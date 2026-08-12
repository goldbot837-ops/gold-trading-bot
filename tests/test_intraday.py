"""
Tests for advanced/intraday.py — intraday lifecycle invariants.

Covers: per-TF hold horizons, button-flow (None or empty string) defaults to
1H semantics, expiry_for IST window, target cap intraday vs HTF, session gate
SOFT behaviour.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta

from advanced.intraday import (
    _normalize_tf,
    hold_horizon_hours,
    expiry_for,
    _intraday_tf,
    target_cap,
    session_gate,
)
from advanced.indicators import IST
from advanced.config import WAIT_CODE_SESSION_OFF


# ── _normalize_tf ────────────────────────────────────────────────────────────

def test_normalize_tf_known_values():
    for tf in ("5m", "15m", "30m", "1h", "4h"):
        assert _normalize_tf(tf) == tf


def test_normalize_tf_none_becomes_1h():
    assert _normalize_tf(None) == "1h"


def test_normalize_tf_empty_becomes_1h():
    assert _normalize_tf("") == "1h"


def test_normalize_tf_unknown_becomes_1h():
    assert _normalize_tf("random") == "1h"
    assert _normalize_tf("1d") == "1h"


# ── hold_horizon_hours ──────────────────────────────────────────────────────

def test_hold_horizons_match_config():
    from advanced.config import HOLD_HORIZON_HOURS
    for tf, hours in HOLD_HORIZON_HOURS.items():
        assert hold_horizon_hours(tf) == hours


def test_hold_horizon_button_flow_is_12h():
    """Button flow (None) must use 1H semantics → 12 hours."""
    assert hold_horizon_hours(None) == 12
    assert hold_horizon_hours("") == 12
    assert hold_horizon_hours("1h") == 12


def test_hold_horizon_4h_is_24h():
    """4H chart gets the longer 24-hour hold horizon."""
    assert hold_horizon_hours("4h") == 24


# ── expiry_for ──────────────────────────────────────────────────────────────

def test_expiry_for_1h_from_now():
    ist_now = datetime(2026, 8, 12, 10, 0, tzinfo=IST)
    expires, hours = expiry_for("1h", ist_now=ist_now)
    assert hours == 12
    assert expires == ist_now + timedelta(hours=12)


def test_expiry_for_button_flow_uses_1h_semantics():
    ist_now = datetime(2026, 8, 12, 10, 0, tzinfo=IST)
    expires, hours = expiry_for(None, ist_now=ist_now)
    assert hours == 12
    assert expires == ist_now + timedelta(hours=12)


def test_expiry_for_5m():
    ist_now = datetime(2026, 8, 12, 10, 0, tzinfo=IST)
    expires, hours = expiry_for("5m", ist_now=ist_now)
    assert hours == 2
    assert expires == ist_now + timedelta(hours=2)


# ── _intraday_tf ────────────────────────────────────────────────────────────

def test_intraday_tf_includes_button_flow():
    assert _intraday_tf(None) is True
    assert _intraday_tf("") is True


def test_intraday_tf_all_intraday_tfs():
    for tf in ("5m", "15m", "30m", "1h"):
        assert _intraday_tf(tf) is True


def test_intraday_tf_4h_is_not_intraday():
    assert _intraday_tf("4h") is False


# ── target_cap ──────────────────────────────────────────────────────────────

def test_target_cap_intraday():
    """Intraday cap = 2.5 × ATR."""
    assert target_cap(1.0, 100.0, None) == 2.5
    assert target_cap(1.0, 100.0, "1h") == 2.5
    assert target_cap(1.0, 100.0, "5m") == 2.5


def test_target_cap_htf():
    """4H cap = 12 × ATR."""
    assert target_cap(1.0, 100.0, "4h") == 12.0


def test_target_cap_none_atr():
    """Missing ATR → None (data gap, not zero)."""
    assert target_cap(None, 100.0, "1h") is None
    assert target_cap(0, 100.0, "1h") is None


# ── session_gate ────────────────────────────────────────────────────────────

def test_session_gate_live_session():
    """ASIAN / LONDON / NEW_YORK → allowed, no code."""
    for s in ("ASIAN", "LONDON", "NEW_YORK"):
        result = session_gate({"current_session": s})
        assert result["allowed"] is True
        assert result["code"] is None


def test_session_gate_off_bucket():
    """OFF bucket → allowed=True but flagged with session_off code."""
    result = session_gate({"current_session": "OFF"})
    assert result["allowed"] is True
    assert result["code"] == WAIT_CODE_SESSION_OFF
    assert "17:00" in result["reason"]


def test_session_gate_always_allowed():
    """Session gate is SOFT — never blocks, only labels."""
    result = session_gate({"current_session": "OFF"})
    assert result["allowed"] is True  # even OFF


def test_session_gate_missing_snap():
    """Empty / None snap → allowed, no code."""
    assert session_gate(None)["allowed"] is True
    assert session_gate({})["allowed"] is True
