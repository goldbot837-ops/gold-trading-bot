"""
Tests for advanced/fundamentals.py — real news-calendar context adapter.

Covers: fail-open when the feed is down, real-data enrichment on an ok feed,
and the LLM prompt block (never fabricated fundamentals).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from unittest.mock import patch
from advanced.fundamentals import fundamental_context, context_for_prompt


# ── fundamental_context ──────────────────────────────────────────────────────

def test_fundamental_context_unavailable_on_import_failure():
    """news_guard unavailable → status=unavailable, market_open=True (fail-open)."""
    with patch("advanced.fundamentals._get_events", None), \
         patch("advanced.fundamentals._safe_to_trade", None):
        ctx = fundamental_context()
    assert ctx["status"] == "unavailable"
    assert ctx["market_open"] is True
    assert ctx["upcoming_events"] == []
    assert "unavailable" in ctx["feed_note"]


def test_fundamental_context_ok_with_events():
    """Real calendar events flow through when the feed is up."""
    events = [
        {"title": "CPI m/m", "time": "2026-08-12 12:30 UTC", "impact": "High"},
        {"title": "FOMC Statement", "time": "2026-08-13 18:00 UTC", "impact": "High"},
    ]
    with patch("advanced.fundamentals._get_events", return_value=events), \
         patch("advanced.fundamentals._safe_to_trade", return_value=(True, "")):
        ctx = fundamental_context()
    assert ctx["status"] == "ok"
    assert ctx["market_open"] is True
    assert len(ctx["upcoming_events"]) == 2
    assert ctx["upcoming_events"][0]["title"] == "CPI m/m"
    assert "2 upcoming high-impact USD event(s)" in ctx["feed_note"]


def test_fundamental_context_safe_to_trade_failure_fails_open():
    """safe_to_trade throwing keeps market_open=True (never blocks on error)."""
    with patch("advanced.fundamentals._get_events", return_value=[]), \
         patch("advanced.fundamentals._safe_to_trade", side_effect=Exception("db")):
        ctx = fundamental_context()
    assert ctx["status"] == "ok"
    assert ctx["market_open"] is True


# ── context_for_prompt ───────────────────────────────────────────────────────

def test_context_for_prompt_none_and_unavailable():
    assert context_for_prompt(None) == ""
    assert context_for_prompt({}) == ""
    assert context_for_prompt({"status": "unavailable"}) == ""
    assert context_for_prompt({"status": "ok", "upcoming_events": []}) == ""


def test_context_for_prompt_builds_block():
    events = [
        {"title": "CPI m/m", "time": "2026-08-12 12:30 UTC", "impact": "High"},
        {"title": "FOMC Statement", "time": "2026-08-13 18:00 UTC", "impact": "High"},
    ]
    block = context_for_prompt({"status": "ok", "upcoming_events": events})
    assert "Upcoming high-impact USD events" in block
    assert "CPI m/m (2026-08-12 12:30 UTC)" in block
    assert "FOMC Statement (2026-08-13 18:00 UTC)" in block


def test_context_for_prompt_caps_at_six_events():
    events = [{"title": f"Event {i}", "time": "12:00 UTC"} for i in range(10)]
    block = context_for_prompt({"status": "ok", "upcoming_events": events})
    # 1 header + 6 event lines max.
    assert len(block.splitlines()) == 7
