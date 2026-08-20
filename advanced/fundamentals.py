"""
Real fundamental / news context for the intraday signal engine.

Two calendar sources are merged:

  1. **news_guard** (ForexFactory) — the classic bot's shared Postgres cache,
     used by both web and worker services.
  2. **SiftingIO** — an in-process TTL cache (advanced/economic_calendar.py)
     keyed by SIFTINGIO_API_KEY env var.  Events are de-duplicated by name +
     scheduled_at so the two sources never double-count the same release.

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

# SiftingIO in-process calendar cache (fail-safe import)
try:
    from .economic_calendar import get_upcoming_high_impact_siftingio as _get_siftingio
except Exception as e:
    log.debug("SiftingIO calendar import unavailable: %s", e)
    _get_siftingio = None


def _merge_events(ff_events, sio_events):
    """Merge ForexFactory and SiftingIO event lists, de-duplicating by
    (normalised title, date prefix).  SiftingIO events win on conflict
    (they carry richer metadata)."""
    seen = set()
    merged = []
    for ev in (sio_events or []):
        key = (_norm_title(ev.get("title")), _date_prefix(ev.get("time")))
        if key not in seen:
            seen.add(key)
            merged.append(ev)
    for ev in (ff_events or []):
        key = (_norm_title(ev.get("title")), _date_prefix(ev.get("time")))
        if key not in seen:
            seen.add(key)
            merged.append(ev)
    return merged


def _norm_title(title):
    return (title or "").strip().lower()


def _date_prefix(time_str):
    """First 10 chars of a time string (YYYY-MM-DD) for de-dup grouping."""
    return (time_str or "")[:10]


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
        sources         list[str] — which calendar feeds contributed events
    """
    result = {
        "status": "unavailable", "market_open": True, "market_reason": "",
        "blackout": False, "blackout_reason": "",
        "upcoming_events": [], "feed_note": None, "sources": [],
    }

    # ── 1. ForexFactory via news_guard ──────────────────────────────────────
    ff_events = []
    if _get_events is not None and _safe_to_trade is not None:
        try:
            ok, reason = _safe_to_trade()
            result["market_open"] = ok
            result["market_reason"] = reason or ""
        except Exception as e:
            log.error("safe_to_trade failed: %s", e)

        try:
            ff_events = _get_events() or []
            result["status"] = "ok"
            result["sources"].append("forexfactory")
        except Exception as e:
            log.error("get_upcoming_high_impact failed: %s", e)

        # Blackout detection (unchanged)
        try:
            _, blk_reason = __import__("news_guard", fromlist=["is_news_blackout"]).is_news_blackout()
            if blk_reason:
                result["blackout"] = True
                result["blackout_reason"] = blk_reason
        except Exception:
            pass
    else:
        log.warning("news_guard unavailable — proceeding without ForexFactory feed")

    # ── 2. SiftingIO in-process cache ───────────────────────────────────────
    sio_events = []
    if _get_siftingio is not None:
        try:
            sio_events = _get_siftingio() or []
            print(f"[SiftingIO DEBUG] fundamental_context: {len(sio_events)} events fetched", flush=True)
            if sio_events:
                result["sources"].append("siftingio")
            # Mark ok if at least one source succeeded
            if result["status"] != "ok" and sio_events:
                result["status"] = "ok"
        except Exception as e:
            print(f"[SiftingIO DEBUG] Calendar failed: {e}", flush=True)
            log.warning("SiftingIO calendar failed (fail-open): %s", e)
    else:
        print("[SiftingIO DEBUG] _get_siftingio is None — import may have failed", flush=True)
        log.warning("[SiftingIO] _get_siftingio is None — import may have failed")

    # ── 3. Merge ────────────────────────────────────────────────────────────
    result["upcoming_events"] = _merge_events(ff_events, sio_events)

    if result["status"] == "ok":
        ev_count = len(result["upcoming_events"])
        src = "+".join(result["sources"]) or "none"
        result["feed_note"] = (f"{ev_count} upcoming high-impact USD event(s) "
                               f"within 48h (sources: {src})" if ev_count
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
