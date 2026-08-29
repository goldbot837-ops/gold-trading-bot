"""
Hard safety gates for the intraday signal engine.

Every gate FAILS OPEN: when its data source is unavailable the gate reports
``allowed=True`` with a loud warning — exactly like news_guard's calendar
contract — so a transient feed blip can never silently freeze the board into
WAIT. The engine's philosophy is FAIL CLEARLY > FAIL SILENTLY: a gate that
cannot prove a block must not invent one.

Gates
-----
  * ``market_hours_gate()``  — weekend / daily low-liquidity close, from
    news_guard.is_market_hours. This is the REAL session gate.
  * ``news_blackout_gate()`` — high-impact USD events in the ±2h/-1h blackout
    window, from news_guard.is_news_blackout.
  * ``session_gate()``       — SOFT, informational only (see intraday.py). The
    bot's OFF session bucket (17-24 UTC) is the quiet period, not a hard block
    — gold trades through it and the Asian-sweep knowledge-base strategy
    depends on that window. It is flagged, never blocking.

``evaluate_gates()`` aggregates into one ``{allowed, codes, reasons,
soft_flags, warnings}`` so the pipeline can hard-stop on a closed market /
blackout while still surfacing the softer context.
"""
import logging

log = logging.getLogger("advanced.gates")

# news_guard is the classic bot's shared calendar/market-hours module (root).
# It imports only ``database``, which the advanced path already uses, so the
# coupling is intentional and lightweight. Import failure = gates fail open.
try:
    from news_guard import is_news_blackout as _is_news_blackout
except Exception as e:  # pragma: no cover — import guard, not logic
    log.error("news_guard import failed; gates will fail open: %s", e)
    _is_news_blackout = None

from .config import (
    WAIT_CODE_MARKET_CLOSED as _MARKET_CLOSED,
    WAIT_CODE_NEWS_BLACKOUT as _NEWS_BLACKOUT,
    WAIT_CODE_SESSION_OFF as _SESSION_OFF,
)

_FEED_DOWN_REASON = ("gates inactive (news_guard unavailable) — signals are "
                     "still produced, not blocked, while the guard is down")


def market_hours_gate(inst_config):
    """Hard gate: is the market open right now for this instrument? FAILS OPEN on error."""
    if not inst_config:
        return {"allowed": True, "code": None, "reason": ""}
        
    try:
        from .instrument_profiles import PROFILES
        from datetime import datetime, timezone
        
        prof = PROFILES.get(inst_config.get("td"), {})
        mh = prof.get("market_hours", "")
        
        # Unknown instrument — no profile to validate against → fail open
        if not mh:
            return {"allowed": True, "code": None, "reason": ""}
        
        now = datetime.now(timezone.utc)
        
        if "24/7" in mh:
            return {"allowed": True, "code": None, "reason": ""}
            
        # General 23/5 or 24/5 weekend check (e.g. Gold, Forex, Indices)
        # Assuming standard FX weekend: Close Friday 22:00 UTC, Open Sunday 22:00 UTC
        weekday = now.weekday()
        hour = now.hour
        minute = now.minute
        
        if weekday == 5:
            return {"allowed": False, "code": _MARKET_CLOSED, "reason": f"Weekend — {prof.get('label', 'market')} closed"}
        if weekday == 6 and hour < 22:
            return {"allowed": False, "code": _MARKET_CLOSED, "reason": f"Weekend — {prof.get('label', 'market')} closed"}
        if weekday == 4 and hour >= 22:
            return {"allowed": False, "code": _MARKET_CLOSED, "reason": f"Weekend — {prof.get('label', 'market')} closed"}
            
        # Daily rollover low liquidity (21:55 to 22:05 UTC)
        if hour == 21 and minute >= 55:
            return {"allowed": False, "code": _MARKET_CLOSED, "reason": "Daily market close — low liquidity"}
        if hour == 22 and minute <= 5:
            return {"allowed": False, "code": _MARKET_CLOSED, "reason": "Daily market open — low liquidity"}
            
        return {"allowed": True, "code": None, "reason": ""}
        
    except Exception as e:
        log.error("market_hours_gate failed: %s", e)
        return {"allowed": True, "code": None, "reason": "",
                "warning": "market-hours gate failed open"}


def news_blackout_gate():
    """Hard gate: high-impact USD news within the blackout window. FAILS OPEN."""
    if _is_news_blackout is None:
        return {"allowed": True, "code": None, "reason": "",
                "warning": _FEED_DOWN_REASON}
    try:
        blocked, reason = _is_news_blackout()
    except Exception as e:
        log.error("is_news_blackout failed: %s", e)
        return {"allowed": True, "code": None, "reason": "",
                "warning": "news blackout gate failed open"}
    if blocked:
        return {"allowed": False, "code": _NEWS_BLACKOUT, "reason": reason}
    return {"allowed": True, "code": None, "reason": ""}


def session_gate(snap):
    """SOFT gate — informational only, never blocks. Flags the OFF bucket.

    Delegates to intraday.py so the session-label rule lives in one place.
    """
    try:
        from .intraday import session_gate as _intraday_session
        return _intraday_session(snap)
    except Exception as e:
        log.error("session_gate import/delegate failed (fail-open): %s", e)
        return {"allowed": True, "code": None, "reason": ""}


def evaluate_gates(snap, inst_config=None):
    """Aggregate every gate into one decision dict.

    Returns ``{allowed, codes, reasons, soft_flags, warnings}``. ``allowed`` is
    False only when a HARD gate blocks (market closed / news blackout). Soft
    session flags ride in ``soft_flags`` so the pipeline can surface them on
    the signal without stopping it.

    Entire aggregation is fail-open: if any unexpected exception occurs the
    function returns ``allowed=True`` with a warning rather than crashing.
    """
    try:
        hard = [market_hours_gate(inst_config), news_blackout_gate()]
        soft = session_gate(snap)

        codes, reasons, warnings = [], [], []
        for g in hard:
            if not g.get("allowed"):
                codes.append(g["code"])
                reasons.append(g["reason"])
            if g.get("warning"):
                warnings.append(g["warning"])

        soft_flags = []
        if soft.get("code"):
            soft_flags.append({"code": soft["code"], "reason": soft["reason"]})

        return {
            "allowed": not codes,
            "codes": codes,
            "reasons": reasons,
            "soft_flags": soft_flags,
            "warnings": warnings,
        }
    except Exception as e:
        log.error("evaluate_gates crashed (fail-open): %s", e)
        return {
            "allowed": True,
            "codes": [],
            "reasons": [],
            "soft_flags": [],
            "warnings": [f"gate evaluation failed open: {e}"],
        }
