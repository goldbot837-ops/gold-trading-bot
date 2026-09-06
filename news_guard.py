import urllib.request
import json
from datetime import datetime, timedelta, timezone
from database import load_memory, save_memory

BLOCK_BEFORE_HRS = 2
BLOCK_AFTER_HRS  = 1

HIGH_IMPACT_KEYWORDS = [
    "fed", "fomc", "interest rate", "cpi", "inflation",
    "nfp", "non-farm", "gdp", "unemployment", "payroll",
    "powell", "warsh", "federal reserve", "rate decision"
]

CACHE_MINUTES = 60
RETRY_COOLDOWN_MINUTES = 5   # don't hammer a rate-limited endpoint on every call

def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None

def _fetch_ff_calendar():
    """
    Shared across BOTH the web and worker Railway services via bot_memory
    (Postgres) instead of an in-process global. Audit finding: the old
    in-memory-only cache meant each service independently hit
    ForexFactory's endpoint on its own schedule (doubling real request
    volume), and a failed fetch never set any "last tried" marker — so a
    single 429 caused every subsequent call, from either service, to
    retry immediately with zero backoff, keeping the endpoint
    rate-limited indefinitely (confirmed live: 46 consecutive 429s, 0
    successes, in one log window). Now a successful fetch is cached for
    CACHE_MINUTES and shared by both services; a failed attempt is also
    remembered, so nothing retries again for RETRY_COOLDOWN_MINUTES.
    """
    now = datetime.now(timezone.utc)
    try:
        cached = load_memory("ff_calendar_cache", {})
    except Exception:
        cached = {}
    events          = cached.get("events", [])
    fetched_at      = _parse_iso(cached.get("fetched_at"))
    last_attempt_at = _parse_iso(cached.get("last_attempt_at"))

    if fetched_at and (now - fetched_at).total_seconds() < CACHE_MINUTES * 60:
        return events
    if last_attempt_at and (now - last_attempt_at).total_seconds() < RETRY_COOLDOWN_MINUTES * 60:
        return events

    try:
        url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        r   = urllib.request.urlopen(req, timeout=8)
        events = json.loads(r.read())
        save_memory("ff_calendar_cache", {
            "events": events, "fetched_at": now.isoformat(), "last_attempt_at": now.isoformat(),
        })
        print(f"[NewsGuard] Calendar refreshed — {len(events)} events loaded")
        return events
    except Exception as e:
        print(f"[NewsGuard] Calendar fetch failed: {e}")
        try:
            save_memory("ff_calendar_cache", {
                "events": events, "fetched_at": cached.get("fetched_at"), "last_attempt_at": now.isoformat(),
            })
        except Exception:
            pass
        return events

def _calendar_ever_succeeded():
    try:
        cached = load_memory("ff_calendar_cache", {})
        return cached.get("fetched_at") is not None
    except Exception:
        return False

def get_upcoming_high_impact():
    events  = _fetch_ff_calendar()
    now     = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=48)
    results = []
    for e in events:
        if e.get("country","").upper() != "USD":
            continue
        if e.get("impact","").lower() != "high":
            continue
        title = e.get("title","").lower()
        if not any(kw in title for kw in HIGH_IMPACT_KEYWORDS):
            continue
        try:
            event_time = datetime.fromisoformat(e["date"].replace("Z","+00:00"))
            if now <= event_time <= horizon:
                results.append({
                    "title":  e.get("title"),
                    "time":   event_time.strftime("%Y-%m-%d %H:%M UTC"),
                    "impact": e.get("impact"),
                })
        except Exception:
            continue
    return results

def is_news_blackout(now=None):
    events = _fetch_ff_calendar()
    if now is None:
        now = datetime.now(timezone.utc)

    # NOTE: previously this failed CLOSED (blocked all trading) whenever the
    # calendar feed had never successfully fetched — e.g. on a cloud host
    # where the first few outbound requests to nfs.faireconomy.media time out
    # or get rate-limited. Because _calendar_ever_succeeded() only becomes
    # true after a *successful* fetch, a single bad network blip at process
    # startup could block every trade indefinitely. We now fail OPEN (allow
    # trading) when the calendar is unavailable, but log loudly so it's
    # visible in the logs that the news filter is not actually active.
    if not events and not _calendar_ever_succeeded():
        print("[NewsGuard] ⚠️ calendar feed unavailable — trading normally "
              "(news blackout filter is temporarily inactive, not blocking trades)")
        return False, ""

    for e in events:
        if e.get("country","").upper() != "USD":
            continue
        if e.get("impact","").lower() != "high":
            continue
        title = e.get("title","").lower()
        if not any(kw in title for kw in HIGH_IMPACT_KEYWORDS):
            continue
        try:
            event_time  = datetime.fromisoformat(e["date"].replace("Z","+00:00"))
            block_start = event_time - timedelta(hours=BLOCK_BEFORE_HRS)
            block_end   = event_time + timedelta(hours=BLOCK_AFTER_HRS)
            if block_start <= now <= block_end:
                return True, f"News blackout: {e.get('title')} at {event_time.strftime('%H:%M UTC')}"
        except Exception:
            continue
    return False, ""


def is_red_folder_shield_active(now=None, pre_minutes=30, post_minutes=15):
    """
    Focused Red Folder News Shield for Prop Firm accounts.
    Locks trading 30m prior and 15m after high-impact USD economic releases
    (CPI, NFP, FOMC, Fed Rate Decisions, Core PCE, Unemployment).
    """
    events = _fetch_ff_calendar()
    if now is None:
        now = datetime.now(timezone.utc)

    if not events and not _calendar_ever_succeeded():
        return False, ""

    for e in events:
        if e.get("country", "").upper() != "USD":
            continue
        if e.get("impact", "").lower() != "high":
            continue
        title = e.get("title", "").lower()
        if not any(kw in title for kw in HIGH_IMPACT_KEYWORDS):
            continue
        try:
            event_time  = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
            block_start = event_time - timedelta(minutes=pre_minutes)
            block_end   = event_time + timedelta(minutes=post_minutes)
            if block_start <= now <= block_end:
                return True, f"Red Folder News Shield: {e.get('title')} at {event_time.strftime('%H:%M UTC')} (locked {pre_minutes}m pre / {post_minutes}m post)"
        except Exception:
            continue
    return False, ""


def is_market_hours(now=None):
    if now is None:
        now     = datetime.now(timezone.utc)
    weekday = now.weekday()
    hour    = now.hour
    minute  = now.minute

    # Friday Pre-Weekend Lockout (Past 20:00 UTC):
    # Closes new trade entries 2 hours before Friday 22:00 UTC close to eliminate Sunday gap-risk
    if weekday == 4 and hour >= 20:
        return False, "Weekend gap protection — no new trades within 2h of Friday close"
    if weekday == 5:
        return False, "Weekend — gold market closed"
    # Sunday Open Buffer: Wait until 22:30 UTC for spreads to stabilize
    if weekday == 6 and (hour < 22 or (hour == 22 and minute < 30)):
        return False, "Sunday market open — spread stabilization buffer (opens 22:30 UTC)"
    if weekday == 4 and hour >= 22:
        return False, "Weekend — gold market closed"
    if hour == 21 and minute >= 55:
        return False, "Daily market close — low liquidity"
    if hour == 22 and minute <= 5:
        return False, "Daily market open — low liquidity"
    return True, ""

def get_news_feed_health():
    """Classify news calendar feed health and availability."""
    events = _fetch_ff_calendar()
    blackout, blackout_reason = is_news_blackout()
    ever_ok = _calendar_ever_succeeded()

    if not events and not ever_ok:
        status = "NEWS_UNAVAILABLE"
        reason = "News feed unavailable — economic calendar feed could not be reached"
    elif blackout:
        status = "NEWS_DEGRADED"
        reason = blackout_reason
    else:
        status = "NEWS_HEALTHY"
        reason = "Economic news calendar healthy and clear of high-impact events"

    return {
        "status": status,
        "is_safe": status in ("NEWS_HEALTHY", "NEWS_DEGRADED"),
        "reason": reason,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }

def safe_to_trade():
    ok, reason = is_market_hours()
    if not ok:
        return False, reason
    blackout, reason = is_news_blackout()
    if blackout:
        return False, reason
    return True, ""
