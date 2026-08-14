"""
Phase 21 Audit Verification Tests — GoldBot v3.0

Verifies signal outcome auto-resolution and price tracing.
"""
import sys
import os
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
from datetime import datetime, timezone, timedelta


class TestPhase21OutcomeTracker(unittest.TestCase):

    @patch("yfinance.download")
    @patch("advanced.outcome_tracker._pool_conn")
    @patch("advanced.outcome_tracker.load_memory", return_value=None)
    @patch("advanced.outcome_tracker.save_memory")
    @patch("advanced.outcome_tracker.record_lesson")
    def test_auto_resolve_long_win(self, mock_record_lesson, mock_save_memory, mock_load_memory, mock_pool_conn, mock_yf):
        """Verifies that a LONG signal that hits targets before SL is resolved as hit_target."""
        from advanced.outcome_tracker import auto_resolve_signals

        # Mock database connection to return one unresolved signal
        mock_cur = MagicMock()
        mock_cur.fetchall.return_value = [
            (
                1,              # signal_num
                "TRADE",        # verdict
                "LONG",         # bias
                2000.0,         # entry_low
                2005.0,         # entry_high
                1990.0,         # stop_loss
                2010.0,         # target_1
                2015.0,         # target_2
                2020.0,         # target_3
                {"hold_horizon_hours": 4, "instrument": "XAU/USD"}, # payload
                datetime.now(timezone.utc) - timedelta(hours=2) # created_at
            )
        ]
        # Set column descriptions
        mock_cur.description = [
            ("signal_num",), ("verdict",), ("bias",), ("entry_low",), ("entry_high",),
            ("stop_loss",), ("target_1",), ("target_2",), ("target_3",), ("payload",), ("created_at",)
        ]

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cur
        
        # Enter/exit context manager mock
        mock_pool_conn.return_value.__enter__.return_value = (mock_conn, mock_cur)

        # Mock yfinance to return a series of candles:
        # Candle 1: Open=2002, High=2003, Low=2001, Close=2002 -> triggers entry
        # Candle 2: Open=2002, High=2022, Low=2001, Close=2021 -> hits target_1, target_2, target_3 (TP3)
        dates = pd.date_range(end=datetime.now(timezone.utc), periods=2, freq="5min")
        fake_df = pd.DataFrame(
            {
                "Open": [2002.0, 2002.0],
                "High": [2003.0, 2022.0],
                "Low": [2001.0, 2001.0],
                "Close": [2002.0, 2021.0],
                "Volume": [100, 100]
            },
            index=dates
        )
        mock_yf.return_value = fake_df

        count = auto_resolve_signals()
        self.assertEqual(count, 1)
        mock_record_lesson.assert_called_once()
        args, kwargs = mock_record_lesson.call_args
        self.assertEqual(kwargs["outcome"], "hit_target")
        self.assertIn("Hit full targets", kwargs["notes"])

    @patch("yfinance.download")
    @patch("advanced.outcome_tracker._pool_conn")
    @patch("advanced.outcome_tracker.load_memory", return_value=None)
    @patch("advanced.outcome_tracker.save_memory")
    @patch("advanced.outcome_tracker.record_lesson")
    def test_auto_resolve_long_loss(self, mock_record_lesson, mock_save_memory, mock_load_memory, mock_pool_conn, mock_yf):
        """Verifies that a LONG signal that hits SL before targets is resolved as hit_sl."""
        from advanced.outcome_tracker import auto_resolve_signals

        mock_cur = MagicMock()
        mock_cur.fetchall.return_value = [
            (
                2,
                "TRADE",
                "LONG",
                2000.0,
                2005.0,
                1990.0,
                2010.0,
                2015.0,
                2020.0,
                {"hold_horizon_hours": 4, "instrument": "XAU/USD"},
                datetime.now(timezone.utc) - timedelta(hours=2)
            )
        ]
        mock_cur.description = [
            ("signal_num",), ("verdict",), ("bias",), ("entry_low",), ("entry_high",),
            ("stop_loss",), ("target_1",), ("target_2",), ("target_3",), ("payload",), ("created_at",)
        ]

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cur
        mock_pool_conn.return_value.__enter__.return_value = (mock_conn, mock_cur)

        # Mock yfinance to return:
        # Candle 1: Open=2002, High=2003, Low=2001, Close=2002 -> triggers entry
        # Candle 2: Open=2002, High=2003, Low=1988, Close=1989 -> hits Stop Loss (1988 <= 1990)
        dates = pd.date_range(end=datetime.now(timezone.utc), periods=2, freq="5min")
        fake_df = pd.DataFrame(
            {
                "Open": [2002.0, 2002.0],
                "High": [2003.0, 2003.0],
                "Low": [2001.0, 1988.0],
                "Close": [2002.0, 1989.0],
                "Volume": [100, 100]
            },
            index=dates
        )
        mock_yf.return_value = fake_df

        count = auto_resolve_signals()
        self.assertEqual(count, 1)
        mock_record_lesson.assert_called_once()
        args, kwargs = mock_record_lesson.call_args
        self.assertEqual(kwargs["outcome"], "hit_sl")
        self.assertIn("Stop loss hit", kwargs["notes"])

    @patch("yfinance.download")
    @patch("advanced.outcome_tracker._pool_conn")
    @patch("advanced.outcome_tracker.load_memory", return_value=None)
    @patch("advanced.outcome_tracker.save_memory")
    @patch("advanced.outcome_tracker.record_lesson")
    def test_auto_resolve_long_partial(self, mock_record_lesson, mock_save_memory, mock_load_memory, mock_pool_conn, mock_yf):
        """Verifies that a LONG signal that hits TP1 but hits SL before TP3 is resolved as target_partial."""
        from advanced.outcome_tracker import auto_resolve_signals

        mock_cur = MagicMock()
        mock_cur.fetchall.return_value = [
            (
                3,
                "TRADE",
                "LONG",
                2000.0,
                2005.0,
                1990.0,
                2010.0,
                2015.0,
                2020.0,
                {"hold_horizon_hours": 4, "instrument": "XAU/USD"},
                datetime.now(timezone.utc) - timedelta(hours=2)
            )
        ]
        mock_cur.description = [
            ("signal_num",), ("verdict",), ("bias",), ("entry_low",), ("entry_high",),
            ("stop_loss",), ("target_1",), ("target_2",), ("target_3",), ("payload",), ("created_at",)
        ]

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cur
        mock_pool_conn.return_value.__enter__.return_value = (mock_conn, mock_cur)

        # Mock yfinance to return:
        # Candle 1: Open=2002, High=2003, Low=2001, Close=2002 -> triggers entry
        # Candle 2: Open=2002, High=2012, Low=2001, Close=2011 -> hits TP1 (2010)
        # Candle 3: Open=2011, High=2012, Low=1988, Close=1989 -> hits Stop Loss (1990)
        dates = pd.date_range(end=datetime.now(timezone.utc), periods=3, freq="5min")
        fake_df = pd.DataFrame(
            {
                "Open": [2002.0, 2002.0, 2011.0],
                "High": [2003.0, 2012.0, 2012.0],
                "Low": [2001.0, 2001.0, 1988.0],
                "Close": [2002.0, 2011.0, 1989.0],
                "Volume": [100, 100, 100]
            },
            index=dates
        )
        mock_yf.return_value = fake_df

        count = auto_resolve_signals()
        self.assertEqual(count, 1)
        mock_record_lesson.assert_called_once()
        args, kwargs = mock_record_lesson.call_args
        self.assertEqual(kwargs["outcome"], "target_partial")
        self.assertIn("Hit TP1 but subsequently hit SL", kwargs["notes"])
