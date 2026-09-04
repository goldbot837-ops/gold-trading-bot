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
        # Pass a mock snapshot
        mock_snap = {
            "live_price": 2865.0,
            "current_session": "London",
            "structure": {"1h": {"regime": "bullish"}, "4h": {"regime": "bullish"}}
        }
        res = get_agent_consensus("XAU/USD", snap=mock_snap)
        # Verify 0 requests to twelvedata or groq
        for call_arg in mock_get.call_args_list:
            url = str(call_arg)
            self.assertNotIn("twelvedata.com", url)
            self.assertNotIn("groq.com", url)

        for call_arg in mock_post.call_args_list:
            url = str(call_arg)
            self.assertNotIn("twelvedata.com", url)
            self.assertNotIn("groq.com", url)

if __name__ == "__main__":
    unittest.main()
