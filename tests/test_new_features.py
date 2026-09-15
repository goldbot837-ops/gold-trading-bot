import unittest
from engine.session_scheduler import (
    get_current_session_info,
    notify_session_trade_executed,
    reset_daily_session_quotas,
    get_ist_now,
    is_active_day
)
from advanced.grok_verifier import (
    verify_and_refine_signal,
    reset_grok_session_counter,
    get_latest_validated_signal
)
from engine.telegram_controller import (
    dispatch_signal_card,
    dispatch_session_notification,
    dispatch_telemetry_heartbeat,
    send_telegram_raw
)

class TestNewFeatures(unittest.TestCase):
    def test_session_scheduler_info(self):
        info = get_current_session_info()
        self.assertIn("ist_time", info)
        self.assertIn("session_name", info)
        self.assertIn("is_active_session", info)
        self.assertIn("state", info)
        self.assertIn("quota_filled", info)

        notify_session_trade_executed("ASIAN")
        info2 = get_current_session_info()
        self.assertTrue(info2["trades_taken_today"]["asian"])

        reset_daily_session_quotas()
        info3 = get_current_session_info()
        self.assertFalse(info3["trades_taken_today"]["asian"])

    def test_grok_verifier(self):
        reset_grok_session_counter()
        draft = {
            "signal_num": 101,
            "bias": "SELL",
            "entry_price": 2750.0,
            "stop_loss": 2758.0,
            "target_1": 2740.0,
            "target_2": 2730.0,
            "target_3": 2715.0
        }
        res = verify_and_refine_signal(draft, live_spot=2750.0)
        self.assertTrue(res.get("ok", False))
        self.assertIn("signal", res)

    def test_telegram_controller(self):
        # When bot token is empty or no chat id configured, gracefully handles without crash
        raw_res = send_telegram_raw("getMe", {})
        self.assertIsInstance(raw_res, dict)

        signal_data = {
            "signal_num": 101,
            "bias": "SELL",
            "entry_price": 2750.0,
            "stop_loss": 2758.0,
            "target_1": 2740.0,
            "target_2": 2730.0,
            "target_3": 2715.0
        }
        res = dispatch_signal_card(signal_data)
        self.assertIsInstance(res, dict)

        res_sess = dispatch_session_notification("ASIAN", "START")
        self.assertIsInstance(res_sess, dict)

if __name__ == "__main__":
    unittest.main()
