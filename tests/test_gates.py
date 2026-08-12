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
    with patch("advanced.gates._is_market_hours", return_value=(True, "")):
        result = market_hours_gate()
        assert result["allowed"] is True
        assert result["code"] is None


def test_market_hours_gate_closed():
    with patch("advanced.gates._is_market_hours", return_value=(False, "weekend")):
        result = market_hours_gate()
        assert result["allowed"] is False
        assert result["code"] == WAIT_CODE_MARKET_CLOSED
        assert "weekend" in result["reason"]


def test_market_hours_gate_fail_open_on_error():
    with patch("advanced.gates._is_market_hours", side_effect=Exception("boom")):
        result = market_hours_gate()
        assert result["allowed"] is True
        assert "failed open" in result["warning"]


def test_market_hours_gate_fail_open_on_unavailable():
    with patch("advanced.gates._is_market_hours", None):
        result = market_hours_gate()
        assert result["allowed"] is True
        assert "unavailable" in result["warning"]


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
    with patch("advanced.gates._is_market_hours", return_value=(False, "closed")), \
         patch("advanced.gates._is_news_blackout", return_value=(True, "CPI")):
        result = evaluate_gates({"current_session": "ASIAN"})
        assert result["allowed"] is False
        assert WAIT_CODE_MARKET_CLOSED in result["codes"]
        assert WAIT_CODE_NEWS_BLACKOUT in result["codes"]
        assert "closed" in "; ".join(result["reasons"])
        assert "CPI" in "; ".join(result["reasons"])
