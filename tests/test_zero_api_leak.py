"""
Unit tests verifying zero background Twelve Data & Groq API leakage.
"""

import unittest
from unittest.mock import patch

class TestZeroAPILeak(unittest.TestCase):

    @patch("urllib.request.urlopen")
    @patch("requests.get")
    @patch("requests.post")
    def test_agent_adapter_makes_zero_external_api_calls(self, mock_post, mock_get, mock_urlopen):
        from advanced.agent_adapter import get_agent_consensus
        mock_snap = {
            "live_price": 2865.0,
            "current_session": "London",
            "structure": {"1h": {"regime": "bullish"}, "4h": {"regime": "bullish"}}
        }
        res = get_agent_consensus("XAU/USD", snap=mock_snap)
        for call_arg in list(mock_get.call_args_list) + list(mock_post.call_args_list):
            url = str(call_arg)
            self.assertNotIn("twelvedata.com", url)
            self.assertNotIn("groq.com", url)

    @patch("requests.get")
    @patch("requests.post")
    def test_background_data_helpers_make_zero_twelvedata_calls(self, mock_post, mock_get):
        from strategies.poc_5m_candle_strategy import fetch_5m_data
        from gold_autotrader import get_h1_resilient
        from engine.macro_engine import get_macro_confluence
        from engine.free_gold_feed import get_live_gold_spot

        _ = fetch_5m_data(free_data_only=True)
        _ = get_h1_resilient(free_data_only=True)
        _ = get_macro_confluence()
        _ = get_live_gold_spot()

        for call_arg in list(mock_get.call_args_list) + list(mock_post.call_args_list):
            url = str(call_arg)
            self.assertNotIn("twelvedata.com", url)
            self.assertNotIn("groq.com", url)

if __name__ == "__main__":
    unittest.main()
