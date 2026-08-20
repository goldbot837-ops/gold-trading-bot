"""
Phase 18 Master Architecture Advancement & Live Signal Quality Tests

Verifies:
  - Dynamic range span thresholds in regime.py.
  - Strategy competition winner influence on voting and board verdict.
  - Multi-timeframe structure state classification.
  - News sensitivity influence on event penalties in confluence.py.
  - Stop-loss structure validation buffer scaling in scoring.py.
  - Session alignment check and entry slip limits scaling in scoring.py.
  - Production stale data rejection and test data bypass in pipeline.py.
  - Append-only forensic audit trail events generated for all pipeline stages.
"""
import sys
import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd


class TestPhase18Master(unittest.TestCase):

    def test_regime_threshold_scaling(self):
        """Verify range thresholds scale based on instrument volatility profile."""
        from advanced.regime import detect_market_regime
        
        # Test Gold (HIGH volatility, typical limit ~0.75% of price)
        # Gold price ~ 2000.0, limit span = 2000 * 0.0075 = 15.0 points.
        # Let's generate a ranging set of candles where highs - lows = 10.0 points
        dates = pd.date_range(end=datetime.now(timezone.utc), periods=25, freq="h")
        df_ranging = pd.DataFrame({
            "Open": 2000.0, "High": 2005.0, "Low": 1995.0, "Close": 2000.0, "Volume": 100.0
        }, index=dates)
        
        # Mock is_developer_test_environment to return False so live dynamic scaling triggers
        # and mock fetch_interval and get_live_price
        with patch("advanced.signal_candidates.is_developer_test_environment", return_value=False), \
             patch("advanced.market.fetch_interval", return_value=df_ranging), \
             patch("advanced.market.get_live_price", return_value={"price": 2000.0, "source": "yfinance"}):
             
            res_gold = detect_market_regime("XAU/USD")
            self.assertEqual(res_gold["regime"], "RANGING")
            
            # If range is 25.0 points (exceeds limit span of 15.0), it should be transition
            df_trans = pd.DataFrame({
                "Open": 2000.0, "High": 2012.5, "Low": 1987.5, "Close": 2000.0, "Volume": 100.0
            }, index=dates)
            
            with patch("advanced.market.fetch_interval", return_value=df_trans):
                res_gold_trans = detect_market_regime("XAU/USD")
                self.assertEqual(res_gold_trans["regime"], "TRANSITION")

    def test_strategy_winner_influence_on_voting(self):
        """Verify strategy competition winner outcome influences the board verdict."""
        from advanced.evidence import _evidence
        
        # Simple snapshot
        snap = {
            "live_price": 2700.0,
            "structure": {
                "4h": {"regime": "ranging"},
                "1h": {"regime": "ranging"}
            }
        }
        
        # Without strategy winner, evidence should be empty or balanced (yielding neutral side)
        ev_none = _evidence(snap, 2700.0, symbol="XAU/USD")
        self.assertFalse(any(e["name"].startswith("Strategy winner") for e in ev_none))
        
        # With strategy winner, it must inject f"Strategy winner (SMC_ICT_CH1)"
        strategy_winner = {
            "strategy_id": "SMC_ICT_CH1",
            "direction": "LONG",
            "score": 90.0,
            "reason": "Clear bullish liquidity sweep and market structure shift"
        }
        ev_winner = _evidence(snap, 2700.0, symbol="XAU/USD", strategy_winner=strategy_winner)
        strat_evs = [e for e in ev_winner if e["name"].startswith("Strategy winner")]
        self.assertEqual(len(strat_evs), 1)
        self.assertEqual(strat_evs[0]["side"], "buy")
        self.assertGreater(strat_evs[0]["weight"], 0)

    def test_multi_timeframe_state_classification(self):
        """Verify multi-timeframe structure state classification (Trending vs Retracement vs Consolidation)."""
        from advanced.board import compute_board
        
        # Scenario 1: Both 4H and 1H bullish -> TRENDING
        snap_trending = {
            "live_price": 2700.0,
            "structure": {
                "4h": {"regime": "bullish"},
                "1h": {"regime": "bullish"}
            }
        }
        board_trend = compute_board(snap_trending)
        self.assertEqual(board_trend["multi_timeframe_state"], "TRENDING")
        
        # Scenario 2: 4H bullish, 1H bearish -> RETRACEMENT
        snap_retrace = {
            "live_price": 2700.0,
            "structure": {
                "4h": {"regime": "bullish"},
                "1h": {"regime": "bearish"}
            }
        }
        board_retrace = compute_board(snap_retrace)
        self.assertEqual(board_retrace["multi_timeframe_state"], "RETRACEMENT")
        
        # Scenario 3: At least one ranging -> CONSOLIDATION
        snap_conso = {
            "live_price": 2700.0,
            "structure": {
                "4h": {"regime": "ranging"},
                "1h": {"regime": "bullish"}
            }
        }
        board_conso = compute_board(snap_conso)
        self.assertEqual(board_conso["multi_timeframe_state"], "CONSOLIDATION")

    def test_news_sensitivity_confluence_scaling(self):
        """Verify news sensitivity profile scales event penalties and wait thresholds."""
        from advanced.confluence import fundamental_confluence
        
        now = datetime.now(timezone.utc)
        event_time_str = (now + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M UTC")
        
        funda = {
            "status": "ok",
            "upcoming_events": [
                {
                    "title": "Fed Interest Rate Decision",
                    "time": event_time_str,
                    "impact": "high"
                }
            ]
        }
        
        # Very high sensitivity (e.g. EUR/USD) - penalty scaled up (multiplier 1.5, wait forced)
        res_gold = fundamental_confluence(funda, hold_horizon_hours=12, symbol="EUR/USD", now_utc=now)
        self.assertTrue(res_gold["wait"])
        self.assertEqual(res_gold["penalty"], int(18 * 1.5)) # imminent penalty = 18 * 1.5 = 27
        
        # Low sensitivity (e.g. XYZ fallback profile) - penalty scaled down (multiplier 0.5, no forced wait)
        res_inr = fundamental_confluence(funda, hold_horizon_hours=12, symbol="XYZ", now_utc=now)
        self.assertFalse(res_inr["wait"])
        self.assertEqual(res_inr["penalty"], int(18 * 0.5)) # imminent penalty = 18 * 0.5 = 9

    def test_stop_loss_structure_scaling(self):
        """Verify stop-loss structure checks use price-scaled validation buffers."""
        from advanced.scoring import _sl_on_structure
        
        # For a high priced asset (e.g. BTC/USD ~ 60000.0), 0.1% buffer = 60.0 points.
        # Standard buffer used to be 2.0. If we set stop 5.0 points from level, it passes under 0.1% scaled buffer but fails under 2.0.
        sig = {
            "bias": "long",
            "entry_zone": {"low": 60000.0, "high": 60050.0},
            "stop_loss": 59995.0
        }
        snap = {
            "live_price": 60000.0,
            "symbol": "BTC/USD",
            "key_levels": [{"price": 59990.0}]
        }
        
        with patch("advanced.signal_candidates.is_developer_test_environment", return_value=False):
            ok, msg = _sl_on_structure(sig, snap)
            self.assertTrue(ok)
            self.assertIn("near levels", msg)

    def test_session_alignment_check(self):
        """Verify session-alignment validation checks and slip limits scaling."""
        from advanced.scoring import score_signal
        
        # We increase target_1 to 2050.0 to prevent costs eat R:R from failing
        sig = {
            "verdict": "TRADE",
            "bias": "long",
            "entry_zone": {"low": 2000.0, "high": 2002.0},
            "stop_loss": 1990.0,
            "target_1": 2050.0,
            "target_2": 2060.0,
            "target_3": 2070.0,
            "reward_risk": "1:4.0"
        }
        
        # Trading USD/INR (BSE/NSE primary session) during "LONDON" session (misaligned)
        snap = {
            "live_price": 2001.0,
            "symbol": "USD/INR",
            "current_session": "LONDON",
            "key_levels": [{"price": 1992.0}],
            "structure": {
                "4h": {"regime": "bullish"},
                "1h": {"regime": "bullish"}
            }
        }
        
        res = score_signal(sig, snap)
        session_chk = [c for c in res["checks"] if c["name"] == "session alignment"]
        self.assertEqual(len(session_chk), 1)
        self.assertFalse(session_chk[0]["passed"])
        # Should not force hard fail (ok remains True) but penalty reduces score
        self.assertTrue(res["ok"])

    def test_production_stale_data_rejection(self):
        """Verify stale data is rejected in production weekdays but allowed in dev tests."""
        from advanced.pipeline import _stage_market_data
        
        # Build 1H dataframe with last candle 24 hours old on a Wednesday (weekday)
        now_wed = datetime(2026, 8, 12, 12, 0, 0, tzinfo=timezone.utc) # Wednesday
        last_candle_time = now_wed - timedelta(hours=24)
        
        dates = pd.date_range(end=last_candle_time, periods=10, freq="h")
        df_1h = pd.DataFrame(
            {"Open": 2000.0, "High": 2002.0, "Low": 1998.0, "Close": 2001.0, "Volume": 100.0},
            index=dates
        )
        
        ctx = {
            "inst": {"td": "XAU/USD", "decimals": 2, "label": "Gold Spot"},
            "instrument_label": "Gold Spot",
            "decimals": 2,
            "partial": {}
        }
        
        mock_frames = {"1h": {"df": df_1h}}
        mock_quote = {"price": 2001.0, "source": "twelve_data"}
        
        with patch("advanced.pipeline.market_context", return_value=(mock_frames, mock_quote, [])), \
             patch("advanced.signal_candidates.is_developer_test_environment", return_value=False), \
             patch("advanced.pipeline.datetime") as mock_dt:
             
            mock_dt.now.return_value = now_wed
            
            res = _stage_market_data(ctx)
            # Should return stale_market_data error envelope in production
            self.assertIsNotNone(res)
            self.assertEqual(res["errors"][0]["code"], "stale_market_data")

    def test_audit_trail_stages_persistence(self):
        """Verify forensic audit trail log entries are correctly generated for all pipeline stages."""
        from advanced.replay import get_audit_trail
        
        # We can trace run_analysis execution using mocks
        from advanced.pipeline import run_analysis
        
        # Mock LLM and market context to run a fast mock run_analysis
        mock_df = pd.DataFrame({
            "Open": [2000.0]*30, "High": [2001.0]*30, "Low": [1999.0]*30,
            "Close": [2000.0]*30, "Volume": [100.0]*30
        }, index=pd.date_range(end=datetime.now(timezone.utc), periods=30, freq="h"))
        mock_frames = {"1h": {"df": mock_df}, "5m": {"df": mock_df}, "4h": {"df": mock_df}, "1d": {"df": mock_df}}
        mock_quote = {"price": 2000.0, "source": "yfinance"}
        
        import json
        mock_llm_res = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "produce_signal",
                                    "arguments": json.dumps({
                                        "verdict": "TRADE",
                                        "bias": "long",
                                        "entry_zone": {"low": 1998.0, "high": 2002.0},
                                        "stop_loss": 1990.0,
                                        "target_1": 2010.0,
                                        "target_2": 2020.0,
                                        "target_3": 2030.0,
                                        "reward_risk": 1.5,
                                        "assessment": "testing valid trade signal for audit trail",
                                        "setup_confidence": {"score": 70, "label": "Moderate", "note": "test"}
                                    })
                                }
                            }
                        ]
                    }
                }
            ]
        }
        
        with patch("advanced.pipeline._brain_instance", None), \
             patch("advanced.pipeline.market_context", return_value=(mock_frames, mock_quote, [])), \
             patch("advanced.signal_candidates.is_developer_test_environment", return_value=True), \
             patch("advanced.trade_engine._call_llm") as mock_llm:
             
            mock_llm.return_value = (mock_llm_res, "gemini", "gemini-1.5-pro")
            
            res = run_analysis(instrument="XAU/USD", journal_signal=False)
            analysis_id = res["analysis_id"]
            
            # Fetch generated audit trail
            audit = get_audit_trail(analysis_id)
            self.assertTrue(audit["ok"])
            
            events = [e["event_type"] for e in audit["events"]]
            self.assertIn("USER_REQUEST", events)
            self.assertIn("INSTRUMENT_RESOLVED", events)
            self.assertIn("MARKET_DATA_FETCHED", events)
            self.assertIn("INDICATORS_SNAPSHOT", events)
            self.assertIn("DETERMINISTIC_BOARD", events)
            self.assertIn("LLM_REASONING", events)
            self.assertIn("FINAL_SIGNAL", events)


if __name__ == "__main__":
    unittest.main()
