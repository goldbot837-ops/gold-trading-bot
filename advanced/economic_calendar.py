"""
SiftingIO economic-calendar cache for the advanced signal pipeline.

Fetches USD high-impact events from the SiftingIO REST API, caches them
in-process with a configurable TTL, and falls back to stale cache on
failure.  The cache is shared across all requests within a single Railway
dyno — no Postgres round-trip needed (unlike news_guard's ForexFactory
cache which is shared across web + worker via Postgres).

Fail-open contract (consistent with news_guard / fundamentals):
  • API key missing       → status "unavailable", empty events
  • API call fails        → serve stale cache if available, else empty
  • No high-impact events → empty list, status "ok"
  • Never raises — every path returns a dict

Usage from pipeline.py / fundamentals.py:
    from .economic_calendar import get_upcoming_high_impact_siftingio

    siftingio_events = get_upcoming_high_impact_siftingio()
    # → list[dict] with keys: title, time, impact, source
"""
import os
import time
import logging
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

log = logging.getLogger("advanced.economic_calendar")

# ── Configuration ───────────────────────────────────────────────────────────
_API_KEY = os.environ.get("SIFTINGIO_API_KEY", "")
_BASE_URL = "https://api.sifting.io/v1/fnd/economic-calendar"
_CACHE_TTL_SECONDS = int(os.environ.get("SIFTINGIO_CACHE_TTL", "3600"))  # 1 hour
_REQUEST_TIMEOUT = 10  # seconds

# In-memory cache (per dyno process)
_cache = {
    "events": [],
    "fetched_at": None,     # epoch float
    "last_attempt": None,   # epoch float
    "status": "unavailable",
}


def _now_epoch():
    return time.time()


def _fetch_siftingio_events():
    """Fetch USD high-impact events from SiftingIO. Returns raw event list."""
    if not _API_KEY:
        log.debug("[SiftingIO] No API key configured — skipping fetch")
        return None

    from urllib.parse import urlencode
    now = datetime.now(timezone.utc)
    params = urlencode({
        "country": "US",
        "impact": "high",
        "limit": "50",
        "from": now.strftime("%Y-%m-%d"),
        "to": (now + timedelta(days=14)).strftime("%Y-%m-%d"),
    })
    url = f"{_BASE_URL}?{params}"
    req = urllib.request.Request(url, headers={
        "X-API-Key": _API_KEY,
        "Accept": "application/json",
    })

    try:
        resp = urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT)
        raw = resp.read()
        data = _safe_json(raw)
        print(f"[SiftingIO DEBUG] API response status: {resp.status}", flush=True)
        print(f"[SiftingIO DEBUG] Response keys: {list(data.keys()) if data else 'None'}", flush=True)
        if data and "events" in data:
            print(f"[SiftingIO DEBUG] Events count: {len(data['events'])}", flush=True)
            if data["events"]:
                print(f"[SiftingIO DEBUG] First event: {data['events'][0]}", flush=True)
            log.info("[SiftingIO] Calendar refreshed — %d events fetched", len(data["events"]))
            return data["events"]
        print(f"[SiftingIO DEBUG] Unexpected response: {str(data)[:200]}", flush=True)
        log.warning("[SiftingIO] Unexpected response shape: %s", type(data))
        return None
    except urllib.error.HTTPError as e:
        print(f"[SiftingIO DEBUG] HTTP Error: {e.code} {e.reason}", flush=True)
        log.warning("[SiftingIO] HTTP %d: %s", e.code, e.reason)
        return None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        print(f"[SiftingIO DEBUG] Network error: {e}", flush=True)
        log.warning("[SiftingIO] Network error: %s", e)
        return None
    except Exception as e:
        print(f"[SiftingIO DEBUG] Unexpected error: {e}", flush=True)
        log.warning("[SiftingIO] Unexpected error: %s", e)
        return None


def _safe_json(raw):
    """Parse JSON safely — returns dict/list or None."""
    import json
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None


def _update_cache():
    """Fetch from SiftingIO and update the in-memory cache."""
    global _cache
    now = _now_epoch()

    # Rate-limit: don't re-fetch within the TTL window
    if _cache["fetched_at"] and (now - _cache["fetched_at"]) < _CACHE_TTL_SECONDS:
        return

    # Cooldown: don't hammer the API after a failed attempt
    if _cache["last_attempt"] and (now - _cache["last_attempt"]) < 60:
        return

    events = _fetch_siftingio_events()
    _cache["last_attempt"] = now

    if events is not None:
        _cache["events"] = events
        _cache["fetched_at"] = now
        _cache["status"] = "ok"
    else:
        # Failed — keep existing cache, just update last_attempt
        _cache["status"] = "degraded" if _cache["events"] else "unavailable"


def _parse_event_time(time_str):
    """Parse ISO-8601 datetime string to timezone-aware datetime."""
    if not isinstance(time_str, str):
        return None
    try:
        dt = datetime.fromisoformat(time_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def get_upcoming_high_impact_siftingio(horizon_hours=48, now_utc=None):
    """Get upcoming high-impact USD events from the SiftingIO cache.

    Returns
    -------
    list[dict]
        Each dict has keys: title, time (formatted), impact, source.
        Compatible with the event format used by news_guard / confluence.py.
    """
    _update_cache()

    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    horizon_end = now_utc + timedelta(hours=horizon_hours)
    results = []

    for ev in _cache.get("events", []):
        currency = (ev.get("currency") or "").upper()
        impact = (ev.get("impact") or "").lower()
        if currency != "USD" or impact != "high":
            continue

        ev_time = _parse_event_time(ev.get("scheduled_at"))
        if ev_time is None:
            continue
        if not (now_utc <= ev_time <= horizon_end):
            continue

        results.append({
            "title": ev.get("name") or ev.get("event_id") or "Unknown event",
            "time": ev_time.strftime("%Y-%m-%d %H:%M UTC"),
            "impact": impact,
            "source": "siftingio",
        })

    return results


def get_calendar_status():
    """Return cache status for logging / diagnostics."""
    age_s = None
    if _cache["fetched_at"]:
        age_s = int(_now_epoch() - _cache["fetched_at"])
    return {
        "status": _cache["status"],
        "event_count": len(_cache.get("events", [])),
        "cache_age_seconds": age_s,
        "ttl_seconds": _CACHE_TTL_SECONDS,
        "api_key_present": bool(_API_KEY),
    }
