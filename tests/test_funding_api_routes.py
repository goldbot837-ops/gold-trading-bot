"""
Unit tests for Operation LegionShield API endpoints in dashboard/app.py.
"""

import unittest
from dashboard.app import app
from engine.portfolio_state import (
    _in_memory_cycles,
    _in_memory_qualifying_days,
    restart_funding_account
)

class TestFundingAPIRoutes(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        _in_memory_cycles.clear()
        _in_memory_qualifying_days.clear()
        restart_funding_account(target_stage="PHASE_1", reason="TEST_SETUP", force_close_active=True)

    def _login(self):
        with self.client.session_transaction() as sess:
            sess["ok"] = True

    def test_funding_status_unauthorized(self):
        res = self.client.get("/api/funding/status")
        self.assertEqual(res.status_code, 401)

    def test_funding_status_authorized(self):
        self._login()
        res = self.client.get("/api/funding/status")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["ok"])
        self.assertIn("compliance", data)
        self.assertEqual(data["compliance"]["stage"], "PHASE_1")
        self.assertEqual(data["compliance"]["starting_capital"], 5000.0)

    def test_funding_restart_endpoint(self):
        self._login()
        payload = {
            "target_stage": "PHASE_2",
            "reason": "TEST_RESTART",
            "force_close_active": True
        }
        res = self.client.post("/api/funding/restart", json=payload)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["result"]["active_cycle"]["stage"], "PHASE_2")
        self.assertEqual(data["result"]["active_cycle"]["current_equity"], 5000.0)

    def test_funding_history_endpoint(self):
        self._login()
        # Trigger a restart to create history
        self.client.post("/api/funding/restart", json={"target_stage": "PHASE_1", "reason": "HISTORY_TEST"})
        res = self.client.get("/api/funding/history")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["ok"])
        self.assertIsInstance(data["history"], list)
        self.assertGreaterEqual(len(data["history"]), 1)

if __name__ == "__main__":
    unittest.main()
