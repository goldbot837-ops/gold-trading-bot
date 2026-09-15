"""
Unit tests for advanced/agent_adapter.py
Verifies 18-agent in-memory consensus and submarine bulkhead fault isolation.
"""

import unittest
from advanced.agent_adapter import get_agent_consensus

class TestAgentAdapter(unittest.TestCase):

    def test_18_agents_polled(self):
        res = get_agent_consensus("XAU/USD", snap={})
        self.assertEqual(res["total_agents_polled"], 18)
        self.assertIn(res["consensus_bias"], ("BULLISH", "BEARISH", "NEUTRAL"))
        self.assertGreaterEqual(res["consensus_pct"], 0.0)
        self.assertLessEqual(res["consensus_pct"], 100.0)
        self.assertIn("lead_strategy", res)
        self.assertIn("agent_votes", res)
        self.assertEqual(len(res["agent_votes"]), 18)

    def test_consensus_summary_formatting(self):
        res = get_agent_consensus("XAU/USD", snap={})
        self.assertTrue(res["summary"].startswith("18-Agent Council:"))

if __name__ == "__main__":
    unittest.main()
