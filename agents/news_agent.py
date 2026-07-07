"""
Agent 1 — News Intelligence Agent
Monitors gold-related news and outputs sentiment bias.
Completely free — uses RSS feeds and keyword matching.
"""

import urllib.request
import json
from datetime import datetime, timezone, timedelta

BULLISH_KEYWORDS = [
    "rate cut", "dovish", "inflation falls", "fed pause", "geopolitical",
    "war", "crisis", "safe haven", "gold demand", "central bank buying",
    "dollar falls", "dollar weakness", "recession fears", "uncertainty"
]

BEARISH_KEYWORDS = [
    "rate hike", "hawkish", "strong dollar", "risk on", "inflation rises",
    "fed hike", "tightening", "gold sells off", "profit taking",
    "dollar strength", "economic growth", "risk appetite"
]


class NewsAgent:
    name = "NEWS_AGENT"

    def analyze(self) -> dict:
        upcoming = self._fetch_events()
        if upcoming:
            return {
                "bias": "NEUTRAL", "confidence": 0,
                "upcoming_events": upcoming, "safe_to_trade": False,
                "reason": f"High-impact event imminent: {upcoming[0]['title']} at {upcoming[0]['time']}"
            }
        try:
            req = urllib.request.Request(
                "https://api.gold-api.com/price/XAU",
                headers={"User-Agent": "Mozilla/5.0"}
            )
            data = json.loads(urllib.request.urlopen(req, timeout=5).read())
            price = float(data.get("price", 0))
            prev_close = float(data.get("prev_close_price", price))
            change_pct = ((price - prev_close) / prev_close * 100) if prev_close else 0
            if change_pct > 0.5:
                bias, confidence, reason = "BULLISH", min(80, int(change_pct * 20)), f"Gold up {change_pct:.2f}% today"
            elif change_pct < -0.5:
                bias, confidence, reason = "BEARISH", min(80, int(abs(change_pct) * 20)), f"Gold down {abs(change_pct):.2f}% today"
            else:
                bias, confidence, reason = "NEUTRAL", 20, f"Gold flat ({change_pct:.2f}%)"
            return {"bias": bias, "confidence": confidence, "price": price,
                    "change_pct": round(change_pct, 2), "upcoming_events": [],
                    "safe_to_trade": True, "reason": reason}
        except Exception as e:
            return {"bias": "NEUTRAL", "confidence": 0, "upcoming_events": [],
                    "safe_to_trade": False, "reason": f"News agent error: {e}"}

    def _fetch_events(self) -> list:
        try:
            from news_guard import _fetch_ff_calendar
            events = _fetch_ff_calendar()
            now = datetime.now(timezone.utc)
            upcoming = []
            for e in events:
                if e.get("country", "").upper() != "USD": continue
                if e.get("impact", "").lower() != "high": continue
                try:
                    event_time = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
                    if now <= event_time <= now + timedelta(hours=2):
                        upcoming.append({"title": e.get("title", ""), "time": event_time.strftime("%H:%M UTC")})
                except Exception:
                    continue
            return upcoming
        except Exception:
            return []
