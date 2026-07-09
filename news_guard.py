import urllib.request
import json
from datetime import datetime, timedelta, timezone

BLOCK_BEFORE_HRS = 2
BLOCK_AFTER_HRS  = 1

HIGH_IMPACT_KEYWORDS = [
    "fed", "fomc", "interest rate", "cpi", "inflation",
    "nfp", "non-farm", "gdp", "unemployment", "payroll",
    "powell", "warsh", "federal reserve", "rate decision"
]

_calendar_cache = []
_calendar_fetched_at = None
CACHE_MINUTES = 60

def _fetch_ff_calendar():
    global _calendar_cache, _calendar_fetched_at
    now = datetime.now(timezone.utc)
    if _calendar_fetched_at and (now - _calendar_fetched_at).seconds < CACHE_MINUTES * 60:
        return _calendar_cache
    try:
        url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        r   = urllib.request.urlopen(req, timeout=8)
        _calendar_cache = json.loads(r.read())
        _calendar_fetched_at = now
        print(f"[NewsGuard] Calendar refreshed — {len(_calendar_cache)} events loaded")
        return _calendar_cache
    except Exception as e:
        print(f"[NewsGuard] Calendar fetch failed: {e}")
        return _calendar_cache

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

def is_news_blackout():
    events = _fetch_ff_calendar()
    now    = datetime.now(timezone.utc)

    # NOTE: previously this failed CLOSED (blocked all trading) whenever the
    # calendar feed had never successfully fetched — e.g. on a cloud host
    # where the first few outbound requests to nfs.faireconomy.media time out
    # or get rate-limited. Because _calendar_fetched_at only flips away from
    # None on a *successful* fetch, a single bad network blip at process
    # startup could block every trade indefinitely. We now fail OPEN (allow
    # trading) when the calendar is unavailable, but log loudly so it's
    # visible in the logs that the news filter is not actually active.
    global _calendar_fetched_at
    if not events and _calendar_fetched_at is None:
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

def is_market_hours():
    now     = datetime.now(timezone.utc)
    weekday = now.weekday()
    hour    = now.hour
    minute  = now.minute
    if weekday == 5:
        return False, "Weekend — gold market closed"
    if weekday == 6 and hour < 22:
        return False, "Weekend — gold market closed"
    if weekday == 4 and hour >= 22:
        return False, "Weekend — gold market closed"
    if hour == 21 and minute >= 55:
        return False, "Daily market close — low liquidity"
    if hour == 22 and minute <= 5:
        return False, "Daily market open — low liquidity"
    return True, ""

def safe_to_trade():
    ok, reason = is_market_hours()
    if not ok:
        return False, reason
    blackout, reason = is_news_blackout()
    if blackout:
        return False, reason
    return True, ""
