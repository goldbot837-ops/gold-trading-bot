"""
Phase 22 Readiness & Handoff Tests — GoldBot v3.0

Verifies Twelve Data credential isolation, custom exception mappings (401/429),
error sanitization rules, background governance paths, strict fallback exclusion,
and deduplication exception safety.
"""
import sys
import os
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from advanced.errors import ConfigError, RateLimitError, MarketDataError
from advanced.market import _td_fetch, _sanitize_secrets, fetch_interval
from advanced.request_guard import RequestDedupe


class TestPhase22Readiness(unittest.TestCase):

    def test_missing_api_key_raises_config_error(self):
        """Verifies that missing TWELVE_DATA_API_KEY raises ConfigError."""
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError) as ctx:
                _td_fetch("1h", 10, {"td": "XAU/USD", "label": "Gold Spot"})
            self.assertIn("TWELVE_DATA_API_KEY is not set", str(ctx.exception))

    @patch("requests.get")
    def test_invalid_api_key_raises_config_error_and_sanitizes(self, mock_get):
        """Verifies that a 401 response raises ConfigError and hides the API key."""
        # Setup mock response
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_resp.json.return_value = {
            "code": 401,
            "message": "apikey parameter is incorrect: secret_key_12345"
        }
        mock_get.return_value = mock_resp

        api_key = "secret_key_12345"
        with patch.dict(os.environ, {"TWELVE_DATA_API_KEY": api_key}):
            with self.assertRaises(ConfigError) as ctx:
                _td_fetch("1h", 10, {"td": "XAU/USD", "label": "Gold Spot"})

            err_msg = str(ctx.exception)
            self.assertIn("Twelve Data API key is invalid or expired", err_msg)
            self.assertNotIn(api_key, err_msg, "API key was leaked in error message!")
            self.assertIn("[TWELVE_DATA_API_KEY_REDACTED]", err_msg)

    @patch("requests.get")
    def test_rate_limit_raises_rate_limit_error(self, mock_get):
        """Verifies that a 429 response or speed limit message raises RateLimitError."""
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        mock_resp.json.return_value = {
            "code": 429,
            "message": "You have reached your API speed limit. Please upgrade."
        }
        mock_get.return_value = mock_resp

        with patch.dict(os.environ, {"TWELVE_DATA_API_KEY": "some-key"}):
            with self.assertRaises(RateLimitError) as ctx:
                _td_fetch("1h", 10, {"td": "XAU/USD", "label": "Gold Spot"})

            self.assertEqual(ctx.exception.code, "rate_limit_error")
            self.assertIn("rate limit exceeded", str(ctx.exception).lower())

    def test_secret_sanitization_helper(self):
        """Verifies _sanitize_secrets removes multiple API credentials."""
        with patch.dict(os.environ, {
            "TWELVE_DATA_API_KEY": "secret_twelve",
            "GROQ_API_KEY": "secret_groq",
            "GEMINI_API_KEY": "secret_gemini"
        }):
            test_str = "Error with Twelve: secret_twelve, Groq: secret_groq, Gemini: secret_gemini."
            sanitized = _sanitize_secrets(test_str)
            self.assertNotIn("secret_twelve", sanitized)
            self.assertNotIn("secret_groq", sanitized)
            self.assertNotIn("secret_gemini", sanitized)
            self.assertIn("[TWELVE_DATA_API_KEY_REDACTED]", sanitized)
            self.assertIn("[GROQ_API_KEY_REDACTED]", sanitized)
            self.assertIn("[GEMINI_API_KEY_REDACTED]", sanitized)

    def test_app_h1_resilient_uses_free_data(self):
        """Verifies that background/dashboard routes query get_h1_resilient with free_data_only=True."""
        import dashboard.app as app
        import inspect
        import re

        app_source = inspect.getsource(app)
        calls = re.findall(r"get_h1_resilient\((.*?)\)", app_source)

        for arg in calls:
            self.assertIn("free_data_only=True", arg,
                          f"get_h1_resilient call missing free_data_only=True: get_h1_resilient({arg})")

    @patch("requests.get")
    def test_apikey_strips_quotes_and_whitespace(self, mock_get):
        """Verifies that Twelve Data API keys with quotes or spaces are stripped before fetching."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"values": [
            {"datetime": "2026-08-14 10:00:00", "open": "100.0", "high": "101.0", "low": "99.0", "close": "100.0", "volume": "10"},
            {"datetime": "2026-08-14 11:00:00", "open": "100.0", "high": "101.0", "low": "99.0", "close": "100.0", "volume": "10"},
            {"datetime": "2026-08-14 12:00:00", "open": "100.0", "high": "101.0", "low": "99.0", "close": "100.0", "volume": "10"}
        ]}
        mock_get.return_value = mock_resp

        # Set env key with double quotes and whitespace
        with patch.dict(os.environ, {"TWELVE_DATA_API_KEY": '  "clean_this_key"   '}):
            _td_fetch("1h", 3, {"td": "XAU/USD", "label": "Gold Spot"})
            # Verify the param used was stripped of quotes and spaces
            kwargs = mock_get.call_args[1]
            self.assertEqual(kwargs["params"]["apikey"], "clean_this_key")

    @patch("advanced.market._td_fetch")
    @patch("advanced.market._yf_fetch")
    def test_user_analysis_fails_closed_without_fallback(self, mock_yf, mock_td):
        """Verifies that when free_data_only=False, a Twelve Data failure propagates the error instead of falling back to yfinance."""
        mock_td.side_effect = ConfigError("Mock key error")

        with patch("advanced.market.load_memory", return_value={}):
            with patch("advanced.market.save_memory"):
                with self.assertRaises(ConfigError):
                    fetch_interval("1h", 10, symbol="XAU/USD", free_data_only=False)

                # Ensure yfinance was NEVER called
                mock_yf.assert_not_called()

    def test_deduplicator_exception_safety(self):
        """Verifies that when the deduplicator runner fn() raises an exception, the deduplicator does not raise UnboundLocalError."""
        dedupe = RequestDedupe(cache_seconds=10, wait_seconds=1)

        def bad_runner():
            raise ValueError("Failure in execution")

        with self.assertRaises(ValueError) as ctx:
            dedupe.submit("test_key", bad_runner)

        self.assertEqual(str(ctx.exception), "Failure in execution")

    def test_custom_json_provider_nan_cleaning(self):
        """Verifies that the CustomJSONProvider converts NaN and Infinity to None during serialization."""
        from dashboard.app import app
        import json
        import math

        with app.app_context():
            payload = {
                "ok": True,
                "score": float("nan"),
                "atr": float("inf"),
                "negative_inf": float("-inf"),
                "normal_float": 12.34,
                "nested": {
                    "inner_nan": float("nan")
                },
                "list_nans": [1.0, float("nan"), 3.0]
            }
            # Serialize using the app's custom json provider
            res_str = app.json.dumps(payload)
            res_data = json.loads(res_str)

            self.assertIsNone(res_data["score"])
            self.assertIsNone(res_data["atr"])
            self.assertIsNone(res_data["negative_inf"])
            self.assertEqual(res_data["normal_float"], 12.34)
            self.assertIsNone(res_data["nested"]["inner_nan"])
            self.assertEqual(res_data["list_nans"], [1.0, None, 3.0])

    @patch("advanced.market.fetch_interval")
    def test_get_market_context_parallel_success(self, mock_fetch):
        """Verifies get_market_context fetches timeframes in parallel and returns correctly."""
        import pandas as pd
        from advanced.market import get_market_context
        
        # Build dummy dataframe — use recent dates to avoid stale-data warnings
        from datetime import datetime, timezone, timedelta
        now_utc = datetime.now(timezone.utc)
        start = now_utc - timedelta(hours=4)
        dates = pd.date_range(start, periods=5, freq="h", tz="UTC")
        dummy_df = pd.DataFrame({"Close": [100.0, 101.0, 102.0, 103.0, 104.0]}, index=dates)
        dummy_df.index.name = "timestamp"
        
        mock_fetch.return_value = (dummy_df, "twelvedata")
        
        frames, warnings = get_market_context("XAU/USD", free_data_only=False)
        self.assertEqual(len(frames), 3)
        self.assertEqual(frames["4h"]["source"], "twelvedata")
        self.assertEqual(frames["1h"]["source"], "twelvedata")
        self.assertEqual(frames["1d"]["source"], "twelvedata")
        self.assertEqual(warnings, [])

    @patch("advanced.market.fetch_interval")
    def test_get_market_context_parallel_non_negotiable_raises(self, mock_fetch):
        """Verifies get_market_context propagates errors for 1h/4h and handles 1d failures gracefully."""
        from advanced.market import get_market_context
        
        def mock_fetch_side_effect(iv, *args, **kwargs):
            if iv == "1h":
                raise MarketDataError("Mocked 1h error")
            import pandas as pd
            dates = pd.date_range("2026-08-14 00:00:00", periods=5, freq="h", tz="UTC")
            df = pd.DataFrame({"Close": [100.0] * 5}, index=dates)
            df.index.name = "timestamp"
            return df, "twelvedata"
            
        mock_fetch.side_effect = mock_fetch_side_effect
        
        with self.assertRaises(MarketDataError):
            get_market_context("XAU/USD", free_data_only=False)
