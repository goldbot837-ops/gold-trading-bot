"""
Intraday lifecycle invariants for the signal engine.

The product contract (spec Section 0) is "is there a valid trade RIGHT NOW?" —
every signal must be a short-term, intraday opportunity with a known expiry.
This module owns the deterministic rules that keep that contract:

  * ``hold_horizon_hours()`` / ``expiry_for()`` — per-timeframe hold horizon
    and expiry (IST). The button flow (no chart) uses 1H semantics, so a
    chartless analysis can never become a multi-day positional signal.
  * ``session_gate()`` — informational session flag only. The hard market-close
    gate lives in gates.py and comes from news_guard's market-hours rule; this
    function merely labels the bot's OFF bucket so the UI can explain the
    quiet window without blocking it (gold trades through 17-24 UTC and the
    Asian-sweep knowledge-base strategy depends on that window).
  * ``target_cap()`` — max per-target distance (price units) for the timeframe,
    so a distant HTF liquidity pool is never sold as a same-day TP.

All functions are pure and never raise; missing data produces a conservative
default that still honours "never multi-day".
"""
from datetime import datetime, timedelta

from .config import (
    DEFAULT_HOLD_HORIZON_HOURS as _DEFAULT_HOLD,
    HOLD_HORIZON_HOURS as _HOLD,
    INTRADAY_TARGET_ATR as _INTRADAY_CAP_ATR,
    WAIT_CODE_SESSION_OFF as _SESSION_OFF,
)
from .indicators import IST

# Timeframes the engine understands. Anything else (incl. button-flow None/""),
# including a 4H chart, still has a defined horizon — see _normalize_tf.
_TFS = ("5m", "15m", "30m", "1h", "4h")

# Targets wider than this multiple of ATR are not a same-day reach on a 4H
# chart; intraday setups are clamped tighter via _INTRADAY_CAP_ATR.
_HTF_TARGET_ATR = 12.0


def _normalize_tf(tf):
    """Normalize a chart timeframe; None/"" (button flow) → the 1H default."""
    t = (tf or "").strip().lower()
    return t if t in _TFS else "1h"


def hold_horizon_hours(tf=None):
    """Hold horizon (hours) for a chart timeframe. Button flow → 1H semantics."""
    return _HOLD.get(_normalize_tf(tf), _DEFAULT_HOLD)


def expiry_for(tf=None, ist_now=None):
    """(expires_ist, hold_hours) — the signal's validity window in IST.

    ``ist_now`` must be a timezone-aware datetime in IST (or None for now).
    Returns an (expires_ist, hold_hours) tuple; expires_ist is timezone-aware.
    """
    if ist_now is None:
        ist_now = datetime.now(IST)
    hours = hold_horizon_hours(tf)
    return ist_now + timedelta(hours=hours), hours


def _intraday_tf(tf):
    """True when the timeframe is intraday (incl. the button-flow default)."""
    return _normalize_tf(tf) != "4h"


def target_cap(atr, price, tf=None):
    """Max per-target distance in price units for the timeframe.

    Intraday setups cap at INTRADAY_TARGET_ATR × ATR (2.5) — the same cap
    validate_levels enforces — so a distant 4H liquidity pool is never offered
    as a same-day TP. 4H charts keep the wider 12× ATR ceiling. Returns None
    when ATR is missing, so callers treat "no cap" as a data gap, not zero.
    """
    if not isinstance(atr, (int, float)) or atr <= 0:
        return None
    mult = _INTRADAY_CAP_ATR if _intraday_tf(tf) else _HTF_TARGET_ATR
    return round(atr * mult, 2)


def session_gate(snap):
    """Informational session flag — NEVER blocks, only labels.

    Returns ``{"allowed": True, "code": None, "reason": ""}`` for a live
    session bucket, or ``{"allowed": True, "code": "session_off", ...}`` during
    the bot's OFF window (17-24 UTC). The hard close gate is gates.py's
    market_hours_gate(), which reflects news_guard's actual market-open rule.
    """
    session = ((snap or {}).get("current_session")) or None
    if session == "OFF":
        return {"allowed": True, "code": _SESSION_OFF,
                "reason": ("Off-session quiet window (17:00-00:00 UTC) — "
                           "spreads widen and liquidity thins; the setup may "
                           "not fill cleanly.")}
    return {"allowed": True, "code": None, "reason": ""}
