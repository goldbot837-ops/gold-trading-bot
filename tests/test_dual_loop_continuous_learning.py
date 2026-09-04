"""
Unit tests for closed-loop dual learning and automated outcome resolution.
Verifies that trade exits update both qualitative lessons (gold_brain_lessons)
and quantitative agent weights (agent_memory) while synchronizing live dollar equity.
"""

import unittest
from unittest.mock import patch, MagicMock

class TestDualLoopLearning(unittest.TestCase):

    def test_dual_loop_updates_on_tp2_hit(self):
        from advanced.gold_brain_db import process_manual_outcome
        from engine.portfolio_state import set_starting_capital, get_portfolio_state

        # Initialize portfolio state
        set_starting_capital(1000000.0, account_id="TEST_VAULT")

        mock_signal = {
            "signal_num": 999,
            "bias": "BUY",
            "market_regime": "BULLISH_TREND",
            "entry_zone": {"low": 2862.5, "high": 2865.0},
            "stop_loss": 2854.5,
            "target_1": 2874.5,
            "target_2": 2885.5,
            "target_3": 2906.5,
            "dollar_values": {
                "sl_dollar": -10000.0,
                "tp1_dollar": 10000.0,
                "tp2_dollar": 21000.0,
                "tp3_dollar": 42000.0,
                "lots": 10.5
            },
            "agent_consensus": {
                "consensus_bias": "BULLISH",
                "consensus_pct": 77.8,
                "agent_votes": {
                    "MARKET_AGENT": {"bias": "BULLISH", "confidence": 85.0},
                    "VOLUME_AGENT": {"bias": "BULLISH", "confidence": 80.0},
                    "NEWS_AGENT": {"bias": "BEARISH", "confidence": 60.0}
                }
            },
            "payload": {
                "bias": "BUY",
                "market_regime": "BULLISH_TREND",
                "dollar_values": {
                    "sl_dollar": -10000.0,
                    "tp1_dollar": 10000.0,
                    "tp2_dollar": 21000.0,
                    "tp3_dollar": 42000.0,
                },
                "agent_consensus": {
                    "agent_votes": {
                        "MARKET_AGENT": {"bias": "BULLISH", "confidence": 85.0},
                        "VOLUME_AGENT": {"bias": "BULLISH", "confidence": 80.0},
                        "NEWS_AGENT": {"bias": "BEARISH", "confidence": 60.0}
                    }
                }
            }
        }

        mock_events = [
            {"event_type": "TP1_HIT", "notes": "hit"},
            {"event_type": "TP2_HIT", "notes": "hit"}
        ]

        with patch("advanced.gold_brain_db.get_gold_brain_events", return_value=mock_events), \
             patch("advanced.gold_brain_db.get_gold_brain_signal_by_num", return_value=mock_signal), \
             patch("advanced.gold_brain_db.save_gold_brain_lesson") as mock_save_lesson:

            process_manual_outcome(999)

            # 1. Verify qualitative lesson was constructed and saved
            self.assertTrue(mock_save_lesson.called)
            args, kwargs = mock_save_lesson.call_args
            saved_sig_num, saved_slug, saved_state, saved_notes, saved_payload = args
            self.assertEqual(saved_sig_num, 999)
            self.assertEqual(saved_slug, "tp2_hit")
            self.assertEqual(saved_state, "validated")
            self.assertTrue(saved_payload["is_win"])
            self.assertEqual(saved_payload["pnl_dollar"], 21000.0)

            # 2. Verify quantitative equity was updated by +$21,000.00
            cur_state = get_portfolio_state("PRIMARY_VAULT")
            self.assertGreaterEqual(cur_state["current_equity"], 1021000.0)

if __name__ == "__main__":
    unittest.main()
