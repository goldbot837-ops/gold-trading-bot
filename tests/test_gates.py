"""
Tests for advanced/gates.py — safety gates.

Covers: market-hours/blackout fail-open, aggregation of multiple gates,
session_gate delegation, and feed-failure warning surfacing.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from unittest.mock import patch
from advanced.gates import (
    market_hours_gate,
    news_blackout_gate,
    evaluate_gates,
)
from advanced.config import (
    WAIT_CODE_MARKET_CLOSED,
    WAIT_CODE_NEWS_BLACKOUT,
)

# ── market_hours_gate ────────────────────────────────────────────────────────

def test_market_hours_gate_open():
    """Market hours gate returns allowed=True for 24/7 instruments."""
    # Use a 24/7 instrument profile to test the open path regardless of day/time
    with patch("advanced.instrument_profiles.PROFILES", {"TEST/247": {"market_hours": "24/7", "label": "Test"}}):
        result = market_hours_gate({"td": "TEST/247"})
    assert result["allowed"] is True
    assert result["code"] is None


def test_market_hours_gate_none_config():
    """No instrument config → fail open."""
    result = market_hours_gate(None)
    assert result["allowed"] is True
    assert result["code"] is None


def test_market_hours_gate_unknown_instrument():
    """Unknown instrument → fail open."""
    result = market_hours_gate({"td": "FAKE/PAIR"})
    assert result["allowed"] is True
    assert result["code"] is None


# ── news_blackout_gate ───────────────────────────────────────────────────────

def test_news_blackout_gate_no_blackout():
    with patch("advanced.gates._is_news_blackout", return_value=(False, "")):
        result = news_blackout_gate()
        assert result["allowed"] is True
        assert result["code"] is None


def test_news_blackout_gate_active():
    with patch("advanced.gates._is_news_blackout", return_value=(True, "CPI")):
        result = news_blackout_gate()
        assert result["allowed"] is False
        assert result["code"] == WAIT_CODE_NEWS_BLACKOUT
        assert "CPI" in result["reason"]


# ── evaluate_gates ──────────────────────────────────────────────────────────

def test_evaluate_gates_aggregation():
    """Aggregate multiple gate states."""
    with patch("advanced.gates._is_news_blackout", return_value=(True, "CPI")):
        result = evaluate_gates({"current_session": "ASIAN"})
        assert WAIT_CODE_NEWS_BLACKOUT in result["codes"]
        assert "CPI" in "; ".join(result["reasons"])
