import unittest
import os
from unittest.mock import patch
from advanced.grok_verifier import (
    verify_and_refine_signal,
    reset_grok_session_counter,
    MAX_GROK_CALLS_PER_SESSION
)

class TestGrokVerifier(unittest.TestCase):
    def setUp(self):
        reset_grok_session_counter()

    def test_verify_tier1_native_fallback_when_no_api_key(self):
        with patch.dict(os.environ, {"XAI_API_KEY": ""}, clear=False):
            draft = {
                "signal_num": 163,
                "bias": "SELL",
                "entry_price": 2650.0,
                "stop_loss": 2660.0,
                "target_1": 2640.0,
                "target_2": 2625.0,
                "target_3": 2610.0
            }
            res = verify_and_refine_signal(draft, live_spot=2650.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["verified_by"], "tier1_native")
            self.assertEqual(res["signal"]["entry_price"], 2650.0)

    def test_verify_governor_cap(self):
        with patch.dict(os.environ, {"XAI_API_KEY": "test-key"}, clear=False):
            draft = {"bias": "BUY", "entry_price": 2650.0, "stop_loss": 2640.0}
            for _ in range(MAX_GROK_CALLS_PER_SESSION):
                verify_and_refine_signal(draft, live_spot=2650.0)
            
            res = verify_and_refine_signal(draft, live_spot=2650.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["verified_by"], "tier1_arbiter_fallback")

    def test_anti_hunt_buffer_application(self):
        draft = {
            "bias": "SELL",
            "entry_price": 2650.0,
            "stop_loss": 2658.0,
            "target_1": 2642.0,
            "target_2": 2630.0,
            "target_3": 2620.0
        }
        res = verify_and_refine_signal(draft, live_spot=2650.0)
        self.assertTrue(res["ok"])
        self.assertGreater(res["signal"]["stop_loss"], 2650.0)

if __name__ == "__main__":
    unittest.main()
