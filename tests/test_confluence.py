"""
Tests for advanced/confluence.py — deterministic technical × fundamental
confluence layer.

Covers: direction-neutral penalty-only semantics, fail-open on missing feed,
event inside hold horizon (mild disagreement), imminent event (material conflict →
WAIT), events beyond horizon ignored, hold-horizon boundary, determinism, and
now_utc injection.
"""
import os
import sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from advanced.confluence import fundamental_confluence
from advanced.config import (
    PEN_FUNDA_EVENT_HORIZON,
    PEN_FUNDA_EVENT_IMINENT,
    FUNDA_IMINENT_HOURS,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _fundamental(events=None, status="ok"):
    return {"status": status, "upcoming_events": events or []}


def _event(title="CPI m/m", hours_from_now=5.0, impact="High"):
    """Build an event dict with a deterministic UTC time string."""
    now = datetime(2026, 8, 12, 10, 0, tzinfo=timezone.utc)
    ev_time = now + timedelta(hours=hours_from_now)
    return {"title": title, "time": ev_time.strftime("%Y-%m-%d %H:%M UTC"),
            "impact": impact}


def _now():
    return datetime(2026, 8, 12, 10, 0, tzinfo=timezone.utc)


# ── Fail-open: missing / unavailable feed → neutral ─────────────────────────

def test_none_fundamental_is_neutral():
    r = fundamental_confluence(None, hold_horizon_hours=12, now_utc=_now())
    assert r["penalty"] == 0
    assert r["wait"] is False
    assert r["flags"] == []
    assert r["reasons"] == []


def test_unavailable_status_is_neutral():
    r = fundamental_confluence(_fundamental(status="unavailable"),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["penalty"] == 0
    assert r["wait"] is False


# ── No events → neutral ─────────────────────────────────────────────────────

def test_no_events_is_neutral():
    r = fundamental_confluence(_fundamental(events=[]),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["penalty"] == 0
    assert r["wait"] is False
    assert r["flags"] == []


# ── Event inside hold horizon → penalty, no wait ─────────────────────────────

def test_event_inside_horizon_penalizes():
    """Event 5h away on a 12h horizon → mild disagreement, no wait."""
    ev = _event(hours_from_now=5.0)
    r = fundamental_confluence(_fundamental(events=[ev]),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["penalty"] == PEN_FUNDA_EVENT_HORIZON
    assert r["wait"] is False
    assert "event_risk" in r["flags"]
    assert any("CPI m/m" in reason for reason in r["reasons"])


# ── Event ≤ imminent hours → material conflict, WAIT ──────────────────────────

def test_imminent_event_forces_wait():
    """Event 2h away on a 12h horizon → material conflict, prefer WAIT."""
    ev = _event(hours_from_now=2.0)
    r = fundamental_confluence(_fundamental(events=[ev]),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["wait"] is True
    assert r["penalty"] == PEN_FUNDA_EVENT_IMINENT
    assert "material_conflict" in r["flags"]
    assert any("material conflict" in reason.lower() for reason in r["reasons"])


def test_imminent_boundary():
    """Event exactly at FUNDA_IMINENT_HOURS → material conflict."""
    ev = _event(hours_from_now=FUNDA_IMINENT_HOURS)
    r = fundamental_confluence(_fundamental(events=[ev]),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["wait"] is True
    assert r["penalty"] == PEN_FUNDA_EVENT_IMINENT


# ── Event beyond hold horizon → neutral ───────────────────────────────────────

def test_event_beyond_horizon_is_neutral():
    """Event 13h away on a 12h horizon → outside the trade's lifetime."""
    ev = _event(hours_from_now=13.0)
    r = fundamental_confluence(_fundamental(events=[ev]),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["penalty"] == 0
    assert r["wait"] is False
    assert r["flags"] == []


# ── Hold-horizon boundary ─────────────────────────────────────────────────────

def test_hold_horizon_boundary_respected():
    """Event at 11h on a 12h horizon → penalty; at 13h → neutral."""
    ev_in = _event(hours_from_now=11.0)
    r_in = fundamental_confluence(_fundamental(events=[ev_in]),
                                  hold_horizon_hours=12, now_utc=_now())
    assert r_in["penalty"] == PEN_FUNDA_EVENT_HORIZON
    assert r_in["wait"] is False

    ev_out = _event(hours_from_now=13.0)
    r_out = fundamental_confluence(_fundamental(events=[ev_out]),
                                   hold_horizon_hours=12, now_utc=_now())
    assert r_out["penalty"] == 0
    assert r_out["wait"] is False


# ── Determinism ───────────────────────────────────────────────────────────────

def test_same_input_same_output():
    ev = _event(hours_from_now=4.0)
    f = _fundamental(events=[ev])
    r1 = fundamental_confluence(f, hold_horizon_hours=12, now_utc=_now())
    r2 = fundamental_confluence(f, hold_horizon_hours=12, now_utc=_now())
    assert r1 == r2


# ── Multiple events: worst penalty wins ───────────────────────────────────────

def test_worst_penalty_wins():
    """When one event is imminent and another is just in-horizon, the
    imminent penalty (material_conflict) governs."""
    ev1 = _event(title="NFP", hours_from_now=1.5)
    ev2 = _event(title="CPI m/m", hours_from_now=6.0)
    r = fundamental_confluence(_fundamental(events=[ev1, ev2]),
                               hold_horizon_hours=12, now_utc=_now())
    assert r["wait"] is True  # imminent event triggers material conflict
    assert r["penalty"] == PEN_FUNDA_EVENT_IMINENT  # imminent penalty wins
    assert "material_conflict" in r["flags"]
    assert "event_risk" in r["flags"]
