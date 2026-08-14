"""
Phase 19 Reality Verification Tests — GoldBot v3.0

Verifies Twelve Data isolation, API governance plugs, and live operator authorization checks.
"""
import sys
import os
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
from datetime import datetime, timezone


class TestPhase19Reality(unittest.TestCase):

    def test_regime_detection_governance(self):
        """Verifies detect_market_regime propagates free_data_only to fetch_interval."""
        import advanced.regime as reg

        with patch("advanced.market.fetch_interval") as mock_fetch, \
             patch("advanced.market.get_live_price", return_value={"price": 2000.0}):
            
            # Setup mock return value for fetch_interval
            fake_df = pd.DataFrame({"Close": [2000.0]*30, "Open": [1999.0]*30, "High": [2001.0]*30, "Low": [1998.0]*30, "Volume": [100]*30})
            mock_fetch.return_value = (fake_df, "yfinance")

            reg.detect_market_regime("XAU/USD", free_data_only=True)
            mock_fetch.assert_called_with("1h", outputsize=50, symbol="XAU/USD", free_data_only=True)

            reg.detect_market_regime("XAU/USD", free_data_only=False)
            mock_fetch.assert_called_with("1h", outputsize=50, symbol="XAU/USD", free_data_only=False)

    def test_strategy_competition_governance(self):
        """Verifies rank_strategy_candidates propagates free_data_only to detect_market_regime."""
        import advanced.strategy_competition as sc

        with patch("advanced.strategy_competition.get_signal_candidates", return_value={"ok": True, "candidates": []}), \
             patch("advanced.strategy_competition.detect_market_regime") as mock_detect:
            
            mock_detect.return_value = {"regime": "RANGING"}

            sc.rank_strategy_candidates("XAU/USD", free_data_only=True)
            mock_detect.assert_called_with("XAU/USD", free_data_only=True)

            sc.rank_strategy_candidates("XAU/USD", free_data_only=False)
            mock_detect.assert_called_with("XAU/USD", free_data_only=False)

    def test_market_opportunities_governance(self):
        """Verifies get_market_opportunities calls rank_strategy_candidates with free_data_only=True."""
        import advanced.market_opportunities as mo

        with patch("advanced.market_opportunities.rank_strategy_candidates") as mock_rank:
            mock_rank.return_value = {"ok": True, "winner": None}

            mo.get_market_opportunities()
            # Assert rank_strategy_candidates was called with free_data_only=True for supported instruments
            mock_rank.assert_any_call("XAU/USD", free_data_only=True)

    def test_market_intelligence_governance(self):
        """Verifies get_market_intelligence calls fetch_interval and detect_market_regime with free_data_only=True."""
        import advanced.market_intelligence as mi

        with patch("advanced.market_intelligence.fetch_interval") as mock_fetch, \
             patch("advanced.market_intelligence.detect_market_regime") as mock_regime, \
             patch("advanced.market_intelligence.get_execution_conditions", return_value={"condition": "NORMAL"}):
            
            fake_df = pd.DataFrame({"Close": [2000.0], "Volume": [100]})
            mock_fetch.return_value = (fake_df, "yfinance")
            mock_regime.return_value = {"regime": "RANGING"}

            res = mi.get_market_intelligence("XAU/USD")
            self.assertTrue(res["ok"], f"get_market_intelligence failed: {res}")
            mock_fetch.assert_called_with("1h", symbol="XAU/USD", free_data_only=True)
            mock_regime.assert_called_with("XAU/USD", free_data_only=True)

    def test_market_context_governance(self):
        """Verifies get_market_context and market_context signatures and propagation."""
        import advanced.market as mkt

        with patch("advanced.market.fetch_interval") as mock_fetch, \
             patch("advanced.market.get_live_price", return_value={"price": 2000.0}), \
             patch("advanced.market.load_memory", return_value={}):
            
            fake_df = pd.DataFrame({"Close": [2000.0], "Open": [1999.0], "High": [2001.0], "Low": [1998.0], "Volume": [100]})
            fake_df.index = [pd.Timestamp(datetime.now(timezone.utc))]
            mock_fetch.return_value = (fake_df, "yfinance")

            mkt.market_context("XAU/USD", free_data_only=True)
            mock_fetch.assert_any_call("1h", outputsize=200, symbol="XAU/USD", free_data_only=True)

    def test_risk_certifier_operator_authorization(self):
        """Verifies risk certifier Check 3 behavior under LIVE execution mode depending on operator approval."""
        import advanced.risk_certifier as rc

        # Scenario A: Mode is LIVE, but no operator authorization is set -> Should FAIL Check 3
        with patch("advanced.adv_executor.get_execution_mode", return_value="LIVE"), \
             patch("database.load_memory", return_value=False), \
             patch("advanced.circuit_breaker.get_circuit_breaker_status", return_value={"is_execution_allowed": True}), \
             patch("advanced.kill_switch.get_kill_switch_status", return_value={"is_execution_allowed": True}), \
             patch("advanced.failure_injection.get_active_failures", return_value=[]):
            
            res = rc.run_risk_certification_audit()
            self.assertFalse(res["is_certified"])
            self.assertIn("Execution mode is set to LIVE without explicit operator authorization", res["failed_audits"])

        # Scenario B: Mode is LIVE, and operator authorization IS set -> Should PASS Check 3
        with patch("advanced.adv_executor.get_execution_mode", return_value="LIVE"), \
             patch("database.load_memory", return_value=True), \
             patch("advanced.circuit_breaker.get_circuit_breaker_status", return_value={"is_execution_allowed": True}), \
             patch("advanced.kill_switch.get_kill_switch_status", return_value={"is_execution_allowed": True}), \
             patch("advanced.failure_injection.get_active_failures", return_value=[]):
            
            res = rc.run_risk_certification_audit()
            self.assertTrue(res["is_certified"])
            self.assertIn("Execution mode is set to LIVE with explicit operator authorization", res["passed_audits"])
