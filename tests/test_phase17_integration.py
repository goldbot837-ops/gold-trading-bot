"""
Phase 17 Integration Tests — GoldBot v3.0

Verifies:
  - Enforce synthetic market data blocks in production environment.
  - Synthetic data fallback succeeds in test environment (pytest/unittest).
  - Instrument-specific weights scaling applied to board computation.
  - Strategy competition winner injected into Signal Board and prompt context.
  - End-to-end simulation of the Advanced Analysis pipeline with instrument-specific weighting.
"""
import sys
import os
import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class TestPhase17Integration(unittest.TestCase):
    """Phase 17 integration and validation test suite."""

    def test_synthetic_data_disabled_in_production(self):
        """Outside of a test environment, generate_synthetic_df must raise MarketDataError."""
        from advanced.signal_candidates import generate_synthetic_df
        from advanced.errors import MarketDataError

        # Mock the developer test environment check to return False (simulating production)
        with patch("advanced.signal_candidates.is_developer_test_environment", return_value=False):
            with self.assertRaises(MarketDataError) as context:
                generate_synthetic_df("1h", "XAU/USD")
            self.assertIn("Synthetic data fallback is disabled", str(context.exception))

    def test_synthetic_data_allowed_in_testing(self):
        """Inside a test environment, generate_synthetic_df should generate a valid DataFrame."""
        from advanced.signal_candidates import generate_synthetic_df

        with patch("advanced.signal_candidates.is_developer_test_environment", return_value=True), \
             patch("advanced.signal_candidates.load_memory", return_value={"last_price": 2000.0}):
            df = generate_synthetic_df("1h", "XAU/USD")
            self.assertIsInstance(df, pd.DataFrame)
            self.assertFalse(df.empty)
            self.assertEqual(len(df), 100)

    def test_instrument_adapted_weights(self):
        """Verify that weights are scaled differently for XAU/USD vs EUR/USD in the voting engine."""
        from advanced.evidence import _instrument_adapted_weights
        base_weights = {
            "struct_4h": 20,
            "struct_1h": 10,
            "ema": 15,
            "rsi": 6,
            "macro_dxy": 4
        }

        # XAU/USD profile weights: SMC_ICT=0.35, LIQUIDITY=0.25, DXY_YIELD=0.20, MOMENTUM=0.10, MACRO=0.10
        # For XAU/USD:
        # struct_4h (SMC_ICT) weight = 20 * 0.35 * 5 = 35.0
        # ema (MOMENTUM) weight = 15 * 0.10 * 5 = 7.5
        # macro_dxy (MACRO) weight = 4 * 0.10 * 5 = 2.0
        w_xau = _instrument_adapted_weights(base_weights, "XAU/USD")
        self.assertEqual(w_xau["struct_4h"], 35.0)
        self.assertEqual(w_xau["ema"], 7.5)
        self.assertEqual(w_xau["macro_dxy"], 2.0)

        # EUR/USD profile weights: MACRO=0.30, SMC_ICT=0.25, LIQUIDITY=0.20, MOMENTUM=0.15, CORRELATION=0.10
        # For EUR/USD:
        # struct_4h (SMC_ICT) weight = 20 * 0.25 * 5 = 25.0
        # ema (MOMENTUM) weight = 15 * 0.15 * 5 = 11.25 -> rounded to 11.25
        # macro_dxy (MACRO) weight = 4 * 0.30 * 5 = 6.0
        w_eur = _instrument_adapted_weights(base_weights, "EUR/USD")
        self.assertEqual(w_eur["struct_4h"], 25.0)
        self.assertEqual(w_eur["ema"], 11.25)
        self.assertEqual(w_eur["macro_dxy"], 6.0)

        # Test compute_board integration with and without scaling
        from advanced.board import compute_board
        snap = {
            "live_price": 2000.0,
            "sources": {"4h": "yfinance", "1h": "yfinance"},
            "structure": {
                "4h": {"regime": "bullish", "up_legs": 3, "down_legs": 0},
                "1h": {"regime": "bullish", "up_legs": 2, "down_legs": 0}
            }
        }
        
        # Without instrument adaptation (uses base weights: struct_4h = 20 * 1.2 = 24.0)
        board_unscaled = compute_board(snap, symbol="XAU/USD", instrument_adapted=False)
        struct_ev_unscaled = [e for e in board_unscaled["evidence"] if e["name"] == "4H SMC structure"][0]
        self.assertEqual(struct_ev_unscaled["weight"], 24.0)

        # With instrument adaptation (uses XAU/USD scaled weight: struct_4h = 24.0 * 1.75 = 42.0)
        board_scaled = compute_board(snap, symbol="XAU/USD", instrument_adapted=True)
        struct_ev_scaled = [e for e in board_scaled["evidence"] if e["name"] == "4H SMC structure"][0]
        self.assertEqual(struct_ev_scaled["weight"], 42.0)

    def test_strategy_winner_injected_into_board_and_prompt(self):
        """Verify strategy competition winner is injected into the board and formatted for the LLM prompt."""
        from advanced.board import board_for_prompt
        fake_board = {
            "instrument": "Gold Spot",
            "live_price": 2000.0,
            "timeframe": "4H / 1H",
            "direction_state": "BUY",
            "trade_quality": 90,
            "why_signal": "Consensus",
            "strategy_winner": {
                "strategy_id": "SweepMSSFVGSwingStrategy",
                "direction": "LONG",
                "score": 92.5,
                "reason": "Liquidity sweep detected on 4H"
            }
        }

        prompt_str = board_for_prompt(fake_board)
        self.assertIn("strategy competition winner: SweepMSSFVGSwingStrategy (LONG setup, score 92.5/100)", prompt_str)
        self.assertIn("strategy winner reason: Liquidity sweep detected on 4H", prompt_str)

    def test_pipeline_attaches_strategy_winner(self):
        """Verify the pipeline orchestrator attaches the strategy winner to the Signal Board output."""
        from advanced.pipeline import run_analysis
        
        # Mock functions to isolate pipeline run
        fake_snap = {
            "live_price": 2000.0,
            "chart_timeframe": "1h",
            "ist_time": "2026-08-13 12:00:00 IST",
            "current_session": "LONDON",
            "sources": {"4h": "twelvedata", "1h": "twelvedata"}
        }
        fake_board = {
            "instrument": "XAU/USD",
            "live_price": 2000.0,
            "verdict": "TRADE",
            "direction_state": "BUY",
            "trade_quality": 85,
            "quality_label": "High",
            "directional_confidence": "HIGH",
            "why_signal": "Strong buy",
            "current_session": "LONDON",
            "timeframe": "1h"
        }
        fake_winner = {
            "strategy_id": "EMA2050RetestStrategy",
            "direction": "LONG",
            "score": 85.0,
            "reason": "EMA cross retest complete"
        }

        def mock_stage_instrument(ctx):
            ctx["inst"] = {"td": "XAU/USD", "decimals": 2, "label": "XAU/USD"}
            ctx["decimals"] = 2
            ctx["instrument_label"] = "XAU/USD"
            ctx["detected_td"] = None
            ctx["chart_instrument_uncertain"] = False
            ctx["chart_instrument_unknown"] = False
            return None

        def mock_stage_snapshot(ctx):
            ctx["snap"] = fake_snap
            ctx["snapshot_text"] = "fake snapshot text"
            ctx["partial"]["snapshot"] = {}
            ctx["gates"] = {"allowed": True}
            ctx["chart_meta"] = None
            return None

        def mock_stage_chart_context(ctx):
            ctx["chart_ctx"] = None
            ctx["chart_readable"] = False
            return None

        with patch("advanced.pipeline._brain_instance", None), \
             patch("advanced.pipeline._stage_chart_context", side_effect=mock_stage_chart_context), \
             patch("advanced.pipeline._stage_instrument", side_effect=mock_stage_instrument), \
             patch("advanced.pipeline.market_context", return_value=({}, {"price": 2000.0, "source": "twelvedata"}, [])), \
             patch("advanced.pipeline._stage_snapshot", side_effect=mock_stage_snapshot), \
             patch("advanced.pipeline.compute_board", return_value=fake_board), \
             patch("advanced.strategy_competition.rank_strategy_candidates", return_value={"ok": True, "winner": fake_winner}), \
             patch("advanced.pipeline.analyze_signal", return_value={"verdict": "TRADE", "bias": "long"}), \
             patch("advanced.pipeline.score_signal", return_value={"ok": True, "score": 90, "label": "Strong", "checks": [], "assessment": "Good"}), \
             patch("advanced.pipeline.journal.record_signal", return_value=(1, True)):
            
            result = run_analysis(instrument="XAU/USD", journal_signal=True)
            
            self.assertTrue(result["ok"])
            self.assertIsNotNone(result.get("board"))
            self.assertEqual(result["board"].get("strategy_winner"), fake_winner)


if __name__ == "__main__":
    unittest.main()
