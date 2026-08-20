"""
Phase 20 Audit Verification Tests — GoldBot v3.0

Verifies 5-min candles Twelve Data isolation and API governance plugs.
"""
import sys
import os
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
from datetime import datetime, timezone


class TestPhase20Audit(unittest.TestCase):

    def test_fetch_5m_data_governance(self):
        """Verifies fetch_5m_data accepts and propagates free_data_only argument."""
        from strategies.poc_5m_candle_strategy import fetch_5m_data
        
        # Build mock data
        fake_df = pd.DataFrame({"Open": [2000.0], "High": [2001.0], "Low": [1999.0], "Close": [2000.0], "Volume": [100]})
        fake_df.index = [pd.Timestamp(datetime.now(timezone.utc))]

        # Mock yfinance download and requests.get to spy on Twelve Data
        with patch("yfinance.download", return_value=fake_df) as mock_yf, \
             patch("requests.get") as mock_get, \
             patch("strategies.poc_5m_candle_strategy.load_memory", return_value={}), \
             patch("strategies.poc_5m_candle_strategy.save_memory"):

            # Calling with free_data_only=True should skip requests.get (Twelve Data)
            df = fetch_5m_data(free_data_only=True)
            self.assertFalse(mock_get.called, "requests.get was called even with free_data_only=True")
            self.assertTrue(mock_yf.called, "yfinance.download was not called as fallback")

    def test_app_endpoints_use_free_data(self):
        """Verifies dashboard endpoints pass free_data_only=True when fetching 5-min candles."""
        os.environ.setdefault("DASHBOARD_SECRET", "test-only-secret")
        os.environ.setdefault("DASHBOARD_PASSWORD", "test-only-password")
        import dashboard.app as app

        # We can scan the source code of dashboard/app.py using inspect or string checking
        # to ensure that calls to fetch_5m_data specify free_data_only=True.
        import inspect
        app_source = inspect.getsource(app)
        
        # Find all calls to fetch_5m_data in app.py source code
        import re
        calls = re.findall(r"fetch_5m_data\((.*?)\)", app_source)
        
        for arg in calls:
            self.assertIn("free_data_only=True", arg, f"Found fetch_5m_data call without free_data_only=True in app.py: fetch_5m_data({arg})")
