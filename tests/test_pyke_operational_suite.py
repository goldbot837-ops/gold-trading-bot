"""
Unit tests for Pyke $5K Operational Suite:
1. Real-Time High-Impact News Risk Shield (Red Folder News Lockout)
2. Weekend & Low-Liquidity Overnight Exposure Lockout (Friday 20:00 UTC / Sunday 22:30 UTC)
3. Drawdown-Adaptive Dynamic Lot Sizing & Risk Calculator
4. Telegram Interactive Command Handlers
"""

import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

import news_guard
from advanced.gates import market_hours_gate, pyke_funding_compliance_gate
from engine.portfolio_state import compute_adaptive_lot_size


class TestPykeOperationalSuite(unittest.TestCase):

    def test_news_red_folder_shield_active_during_event_window(self):
        """Red folder shield locks trading 30m prior and 15m after high-impact USD events."""
        event_time = datetime(2026, 9, 10, 12, 30, tzinfo=timezone.utc)
        fake_events = [{
            "country": "USD",
            "impact": "High",
            "title": "CPI m/m (Consumer Price Index)",
            "date": event_time.isoformat()
        }]

        with patch("news_guard._fetch_ff_calendar", return_value=fake_events):
            # 20 mins before event -> BLOCKED
            t_before = event_time - timedelta(minutes=20)
            blocked, reason = news_guard.is_red_folder_shield_active(now=t_before)
            self.assertTrue(blocked)
            self.assertIn("Red Folder News Shield", reason)

            # Exactly at event -> BLOCKED
            blocked, reason = news_guard.is_red_folder_shield_active(now=event_time)
            self.assertTrue(blocked)

            # 10 mins after event -> BLOCKED
            t_after = event_time + timedelta(minutes=10)
            blocked, reason = news_guard.is_red_folder_shield_active(now=t_after)
            self.assertTrue(blocked)

            # 45 mins before event -> SAFE
            t_safe_before = event_time - timedelta(minutes=45)
            blocked, reason = news_guard.is_red_folder_shield_active(now=t_safe_before)
            self.assertFalse(blocked)

            # 30 mins after event -> SAFE
            t_safe_after = event_time + timedelta(minutes=30)
            blocked, reason = news_guard.is_red_folder_shield_active(now=t_safe_after)
            self.assertFalse(blocked)

    def test_weekend_friday_pre_close_lockout(self):
        """Friday after 20:00 UTC must block new trade entries for weekend gap protection."""
        fri_late = datetime(2026, 9, 11, 20, 30, tzinfo=timezone.utc)
        self.assertEqual(fri_late.weekday(), 4)

        ok, reason = news_guard.is_market_hours(now=fri_late)
        self.assertFalse(ok)
        self.assertIn("Weekend gap protection", reason)

        with patch("advanced.gates.datetime") as mock_dt:
            mock_dt.now.return_value = fri_late
            mock_dt.side_effect = lambda *args, **kwargs: datetime(*args, **kwargs)
            res = market_hours_gate({"td": "XAU/USD"})
            self.assertFalse(res["allowed"])
            self.assertIn("Weekend gap protection", res["reason"])

    def test_sunday_spread_stabilization_buffer(self):
        """Sunday open before 22:30 UTC must block trading to allow spreads to stabilize."""
        sun_open = datetime(2026, 9, 13, 22, 15, tzinfo=timezone.utc)
        self.assertEqual(sun_open.weekday(), 6)

        ok, reason = news_guard.is_market_hours(now=sun_open)
        self.assertFalse(ok)
        self.assertIn("Sunday market open", reason)

        sun_stable = datetime(2026, 9, 13, 22, 35, tzinfo=timezone.utc)
        ok, reason = news_guard.is_market_hours(now=sun_stable)
        self.assertTrue(ok)

    def test_drawdown_adaptive_lot_sizing_standard(self):
        """Standard $5,000 equity calculates safe lot size capped at <= $25 risk."""
        res = compute_adaptive_lot_size(entry_price=2900.0, stop_loss_price=2895.0, current_equity=5000.0)
        self.assertTrue(res["allowed"])
        self.assertGreaterEqual(res["lot_size"], 0.01)
        self.assertLessEqual(res["lot_size"], 0.03)
        self.assertLessEqual(res["risk_dollars"], 25.0)

    def test_drawdown_adaptive_lot_sizing_defensive_mode(self):
        """When equity drops near $4,500 floor (e.g. $4,700), defensive mode clamps lot size to 0.01."""
        res = compute_adaptive_lot_size(entry_price=2900.0, stop_loss_price=2890.0, current_equity=4700.0)
        self.assertTrue(res["allowed"])
        self.assertTrue(res["defensive_mode"])
        self.assertEqual(res["lot_size"], 0.01)

    def test_drawdown_adaptive_lot_sizing_blocks_on_exhausted_buffer(self):
        """When daily loss buffer is < $15, adaptive calculator rejects new positions."""
        fake_comp = {
            "current_equity": 4910.0,
            "daily_buffer_remaining": 10.0
        }
        with patch("engine.portfolio_state.get_funding_compliance_status", return_value=fake_comp):
            res = compute_adaptive_lot_size(entry_price=2900.0, stop_loss_price=2895.0, current_equity=4910.0)
            self.assertFalse(res["allowed"])
            self.assertEqual(res["lot_size"], 0.0)
            self.assertIn("buffer nearly exhausted", res["reason"])

    def test_drawdown_adaptive_lot_sizing_blocks_near_floor(self):
        """When equity is within $50 of $4,500 floor (e.g. $4,530), calculator blocks trading."""
        res = compute_adaptive_lot_size(entry_price=2900.0, stop_loss_price=2895.0, current_equity=4530.0)
        self.assertFalse(res["allowed"])
        self.assertEqual(res["lot_size"], 0.0)
        self.assertIn("too close to $4,500.00 hard floor", res["reason"])

    def test_telegram_funding_command_dispatch(self):
        """Test formatting of Telegram /funding and /rules commands."""
        import telegram_signal_service
        with patch("telegram_signal_service.send_telegram") as mock_send:
            telegram_signal_service._handle_funding_status_command()
            self.assertTrue(mock_send.called)
            sent_text = mock_send.call_args[0][0]
            self.assertIn("PYKE $5K FUNDED ACCOUNT STATUS", sent_text)
            self.assertIn("Current Equity", sent_text)

        with patch("telegram_signal_service.send_telegram") as mock_send:
            telegram_signal_service._handle_rules_command()
            self.assertTrue(mock_send.called)
            sent_text = mock_send.call_args[0][0]
            self.assertIn("PYKE $5,000 PROP CHALLENGE RULES", sent_text)
            self.assertIn("Phase 1 Evaluation", sent_text)


if __name__ == "__main__":
    unittest.main()
