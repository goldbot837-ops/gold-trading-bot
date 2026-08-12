"""
Real fundamental / news context for the intraday signal engine.

The classic bot's ``news_guard.py`` module already owns ForexFactory high-impact
calendar access and market-hours enforcement via a shared Postgres cache (so
the web and worker services never double-fetch). This adapter makes that same
real data available to the advanced path so the LLM **reasons from actual
calendar events** rather than inventing fundamental reasons.

Fail-open contract (consistent with news_guard): a feed failure yields
``status="unavailable"`` with ``market_open=True`` (trading not blocked),
and the prompt section is skipped entirely rather than filled with stale or
fabricated data. The user never sees an invented ``fundamental_reasons`` list
— they see either the real calendar or nothing.
"""
import logging

log = logging.getLogger("advanced.fundamentals")

# news_guard lives in the project root and depends only on ``database`` (Postgres),
# which the advanced path already uses — this coupling is intentional and thin.
try:
    from news_guard import get_upcoming_high_impact as _get_events
    from news_guard import safe_to_trade as _safe_to_trade
except Exception as e:  # pragma: no cover — import guard, not logic
    log.error("news_guard import unavailable: %s", e)
    _get_events = None
    _safe_to_trade = None


def fundamental_context():
    """Real fundamental / news context from the shared calendar cache.

    Returns
    -------
    dict with keys:
        status          "ok" | "unavailable" (feed down or import failed)
        market_open     bool — news_guard.is_market_hours result
        market_reason   str  — closed-market reason (empty when open)
        blackout        bool — news_guard.is_news_blackout result
        blackout_reason str  — blackout reason (empty when not blocked)
        upcoming_events list[dict] — high-impact USD events within 48h
        feed_note       str | None — human-readable status note for the prompt
    """
    result = {
        "status": "unavailable", "market_open": True, "market_reason": "",
        "blackout": False, "blackout_reason": "",
        "upcoming_events": [], "feed_note": None,
    }
    if _get_events is None or _safe_to_trade is None:
        result["feed_note"] = ("Calendar feed unavailable (news_guard import "
                               "failed) — signal produced without fundamental "
                               "context.")
        return result

    try:
        ok, reason = _safe_to_trade()
        result["market_open"] = ok
        result["market_reason"] = reason or ""
    except Exception as e:
        log.error("safe_to_trade failed: %s", e)

    try:
        events = _get_events()
        result["upcoming_events"] = events or []
        result["status"] = "ok"
    except Exception as e:
        log.error("get_upcoming_high_impact failed: %s", e)

    # Determine blackout status from the events list — safe_to_trade already
    # checks the same data, but we need the blackout boolean on its own for the
    # gates module. We re-derive from the events to avoid calling
    # is_news_blackout() twice (it parses the full calendar).
    if _safe_to_trade is not None:
        try:
            _, blk_reason = __import__("news_guard", fromlist=["is_news_blackout"]).is_news_blackout()
            if blk_reason:
                result["blackout"] = True
                result["blackout_reason"] = blk_reason
        except Exception:
            pass

    if result["status"] == "ok":
        ev_count = len(result["upcoming_events"])
        result["feed_note"] = (f"{ev_count} upcoming high-impact USD event(s) "
                               f"within 48h" if ev_count
                               else "No upcoming high-impact USD events within 48h.")
    else:
        result["feed_note"] = ("Calendar feed unavailable — signal produced "
                               "without fundamental context.")

    return result


def context_for_prompt(fundamental):
    """Compact, LLM-safe prompt block from a fundamental_context dict.

    Returns a short string to insert into the system prompt. Empty string when
    the feed is unavailable — the LLM never invents fundamentals.
    """
    if not isinstance(fundamental, dict):
        return ""
    if fundamental.get("status") != "ok":
        return ""
    events = fundamental.get("upcoming_events") or []
    if not events:
        return ""
    lines = ["Upcoming high-impact USD events (from ForexFactory calendar):"]
    for ev in events[:6]:
        title = ev.get("title") or "?"
        time_str = ev.get("time") or "?"
        lines.append(f"- {title} ({time_str})")
    return "\n".join(lines)
