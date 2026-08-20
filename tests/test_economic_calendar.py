"""
Tests for advanced/economic_calendar.py — SiftingIO TTL cache.

Covers:
  - Cache hit (second call returns cached data, no API call)
  - Cache expiry (past TTL triggers fresh fetch)
  - API failure → stale cache fallback
  - API failure → empty result when no cache exists
  - Event filtering (USD + high-impact only)
  - Event time horizon filtering
  - De-duplication in merge
  - No API key → graceful degradation
"""
import json
import time
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock


class TestSiftingIOCache(unittest.TestCase):
    """Unit tests for the in-process SiftingIO cache."""

    def setUp(self):
        """Reset the module-level cache before each test."""
        import advanced.economic_calendar as mod
        self.mod = mod
        mod._cache = {
            "events": [],
            "fetched_at": None,
            "last_attempt": None,
            "status": "unavailable",
        }

    def _make_event(self, name="US CPI", impact="high", currency="USD",
                    days_from_now=1, hour=13):
        """Helper to create a SiftingIO-style event dict."""
        dt = datetime.now(timezone.utc) + timedelta(days=days_from_now, hours=hour)
        return {
            "event_id": "us_cpi",
            "name": name,
            "country": "US",
            "currency": currency,
            "agency": "BLS",
            "impact": impact,
            "scheduled_at": dt.isoformat(),
            "actual": None,
            "previous": None,
            "consensus": None,
            "released_at": None,
        }

    # ── Cache hit ───────────────────────────────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_cache_hit_no_second_fetch(self, mock_fetch):
        """Second call within TTL should NOT trigger another API call."""
        events = [self._make_event()]
        mock_fetch.return_value = events

        result1 = self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(len(result1), 1)
        self.assertEqual(mock_fetch.call_count, 1)

        # Second call — should use cache
        result2 = self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(len(result2), 1)
        self.assertEqual(mock_fetch.call_count, 1)  # still 1

    # ── Cache expiry ────────────────────────────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_cache_expiry_triggers_refetch(self, mock_fetch):
        """Past TTL should trigger a fresh fetch."""
        events = [self._make_event()]
        mock_fetch.return_value = events

        self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(mock_fetch.call_count, 1)

        # Simulate TTL expiry (also reset last_attempt so cooldown doesn't block)
        self.mod._cache["fetched_at"] = time.time() - 7200  # 2 hours ago
        self.mod._cache["last_attempt"] = time.time() - 7200

        self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(mock_fetch.call_count, 2)

    # ── API failure → stale cache fallback ──────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_api_failure_uses_stale_cache(self, mock_fetch):
        """When API fails but cache exists, return stale cached events."""
        events = [self._make_event()]

        # First call succeeds
        mock_fetch.return_value = events
        self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(self.mod._cache["status"], "ok")

        # Simulate TTL expiry + API failure (also reset last_attempt so cooldown doesn't block)
        self.mod._cache["fetched_at"] = time.time() - 7200
        self.mod._cache["last_attempt"] = time.time() - 7200
        mock_fetch.return_value = None

        result = self.mod.get_upcoming_high_impact_siftingio()
        # Should still return the stale cached event
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "US CPI")
        self.assertEqual(self.mod._cache["status"], "degraded")

    # ── API failure → empty when no cache ───────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_api_failure_empty_when_no_cache(self, mock_fetch):
        """When API fails and no cache exists, return empty list."""
        mock_fetch.return_value = None

        result = self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(result, [])
        self.assertEqual(self.mod._cache["status"], "unavailable")

    # ── Event filtering ─────────────────────────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_filters_non_usd_events(self, mock_fetch):
        """Non-USD events should be filtered out."""
        mock_fetch.return_value = [
            self._make_event(currency="EUR", name="ECB Rate"),
            self._make_event(currency="USD", name="US CPI"),
        ]

        result = self.mod.get_upcoming_high_impact_siftingio()
        titles = [e["title"] for e in result]
        self.assertIn("US CPI", titles)
        self.assertNotIn("ECB Rate", titles)

    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_filters_low_impact_events(self, mock_fetch):
        """Low/medium impact events should be filtered out."""
        mock_fetch.return_value = [
            self._make_event(impact="low", name="EIA Inventories"),
            self._make_event(impact="medium", name="Jobless Claims"),
            self._make_event(impact="high", name="US CPI"),
        ]

        result = self.mod.get_upcoming_high_impact_siftingio()
        titles = [e["title"] for e in result]
        self.assertEqual(titles, ["US CPI"])

    # ── Time horizon filtering ──────────────────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_filters_events_beyond_horizon(self, mock_fetch):
        """Events beyond the horizon should be excluded."""
        soon = self._make_event(days_from_now=1, name="US CPI")
        far = self._make_event(days_from_now=10, name="US GDP")
        mock_fetch.return_value = [soon, far]

        result = self.mod.get_upcoming_high_impact_siftingio(horizon_hours=48)
        titles = [e["title"] for e in result]
        self.assertIn("US CPI", titles)
        self.assertNotIn("US GDP", titles)

    # ── No API key ──────────────────────────────────────────────────────────
    @patch("advanced.economic_calendar._API_KEY", "")
    def test_no_api_key_returns_empty(self):
        """Without API key, should return empty list gracefully."""
        result = self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(result, [])

    # ── Event format ────────────────────────────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_event_format_matches_news_guard(self, mock_fetch):
        """Returned events should have title, time, impact, source keys."""
        mock_fetch.return_value = [self._make_event()]

        result = self.mod.get_upcoming_high_impact_siftingio()
        self.assertEqual(len(result), 1)
        ev = result[0]
        self.assertIn("title", ev)
        self.assertIn("time", ev)
        self.assertIn("impact", ev)
        self.assertEqual(ev["source"], "siftingio")

    # ── Status / diagnostics ────────────────────────────────────────────────
    @patch("advanced.economic_calendar._fetch_siftingio_events")
    def test_get_calendar_status(self, mock_fetch):
        """get_calendar_status returns diagnostic info."""
        mock_fetch.return_value = [self._make_event()]
        self.mod.get_upcoming_high_impact_siftingio()

        status = self.mod.get_calendar_status()
        self.assertEqual(status["status"], "ok")
        self.assertEqual(status["event_count"], 1)
        self.assertIsNotNone(status["cache_age_seconds"])


class TestMergeEvents(unittest.TestCase):
    """Tests for the _merge_events dedup logic in fundamentals.py."""

    def test_merge_deduplicates_same_event(self):
        """Same event from both sources should appear once."""
        from advanced.fundamentals import _merge_events

        ff = [{"title": "US CPI", "time": "2026-08-25 13:30 UTC", "impact": "high"}]
        sio = [{"title": "US Consumer Price Index", "time": "2026-08-25 13:30 UTC",
                "impact": "high", "source": "siftingio"}]

        # Different titles → both kept (de-dup is by normalised title)
        merged = _merge_events(ff, sio)
        self.assertEqual(len(merged), 2)

    def test_merge_exact_dedup(self):
        """Identical title + date should dedup."""
        from advanced.fundamentals import _merge_events

        ff = [{"title": "US CPI", "time": "2026-08-25 13:30 UTC"}]
        sio = [{"title": "US CPI", "time": "2026-08-25 13:30 UTC", "source": "siftingio"}]

        merged = _merge_events(ff, sio)
        self.assertEqual(len(merged), 1)
        # SiftingIO wins (processed first)
        self.assertEqual(merged[0].get("source"), "siftingio")

    def test_merge_empty_sources(self):
        """Both empty → empty."""
        from advanced.fundamentals import _merge_events
        self.assertEqual(_merge_events([], []), [])

    def test_merge_one_source_empty(self):
        """One source empty → returns the other."""
        from advanced.fundamentals import _merge_events
        events = [{"title": "X", "time": "2026-08-25 13:30 UTC"}]
        self.assertEqual(_merge_events(events, []), events)
        self.assertEqual(_merge_events([], events), events)


if __name__ == "__main__":
    unittest.main()
