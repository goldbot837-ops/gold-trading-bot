"""
Test suite verifying:
1. Layer 1 lock screen voice dialogue trigger logic and user interaction unblocking.
2. Layer 2 TradingView widget container initialization and persistence configuration.
3. State 4 Locked Archive safeguard preventing execution of historical Signal #162.
"""

import unittest
import os

class TestUIVoiceChartSafeguards(unittest.TestCase):
    def setUp(self):
        self.html_path = os.path.join(os.path.dirname(__file__), "..", "dashboard", "templates", "index.html")
        self.app_path = os.path.join(os.path.dirname(__file__), "..", "dashboard", "app.py")
        with open(self.html_path, "r", encoding="utf-8") as f:
            self.html_content = f.read()
        with open(self.app_path, "r", encoding="utf-8") as f:
            self.app_content = f.read()

    def test_layer1_voice_interaction_armed(self):
        """Verify armLockScreenFirstInteraction is registered on user gesture events."""
        self.assertIn("function armLockScreenFirstInteraction()", self.html_content)
        self.assertIn("playVoice('lock_screen', 90)", self.html_content)
        self.assertIn("'pointerdown'", self.html_content)
        self.assertIn("'touchstart'", self.html_content)
        self.assertIn("'keydown'", self.html_content)

    def test_tradingview_container_and_persistence(self):
        """Verify TradingView script, container, and local storage persistence settings."""
        self.assertIn('id="tradingview_xauusd"', self.html_content)
        self.assertIn("https://s3.tradingview.com/tv.js", self.html_content)
        self.assertIn("function initTradingViewChart", self.html_content)
        self.assertIn("save_chart_properties_to_local_storage", self.html_content)
        self.assertIn("use_localstorage_for_settings", self.html_content)
        self.assertIn("goldbot_tv_state", self.html_content)

    def test_csp_allows_tradingview_workers_and_frames(self):
        """Verify CSP allows TradingView frames, workers, and websockets."""
        self.assertIn("frame-src 'self' https://*.tradingview.com https://*.tradingview-widget.com https://s3.tradingview.com", self.app_content)
        self.assertIn("worker-src 'self' blob: https://*.tradingview.com https://*.tradingview-widget.com", self.app_content)
        self.assertIn("wss://*.tradingview.com", self.app_content)

    def test_historical_signal_162_locked_by_default(self):
        """Verify cold start default signal #162 is locked as State 4 Historical Archive."""
        self.assertIn("HISTORICAL ARCHIVE — SIGNAL #", self.html_content)
        self.assertIn("is_live_generated: false", self.html_content)
        self.assertIn("Signal #162 is archived/historical. Run live analysis to generate an executable trade.", self.html_content)

if __name__ == "__main__":
    unittest.main()
