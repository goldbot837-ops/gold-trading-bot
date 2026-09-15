"""
Unit test suite for Operation LegionShield:
LegionFunding $5K Prop Challenge Engine & Guardian Risk Vault.
"""

import unittest
from datetime import datetime, timezone

from engine.portfolio_state import (
    get_active_cycle,
    restart_funding_account,
    evaluate_guardian_circuit_breaker,
    record_cycle_trade_pnl,
    request_master_payout,
    LEGION_PHASE_1_TARGET,
    LEGION_PHASE_2_TARGET,
    GUARDIAN_MAX_RISK_PER_TRADE,
    GUARDIAN_MAX_DAILY_TRADES,
    GUARDIAN_DAILY_LOSS_LIMIT,
    LEGION_QUALIFYING_DAY_PROFIT,
    _in_memory_cycles,
    _in_memory_qualifying_days
)

class TestLegionShield(unittest.TestCase):

    def setUp(self):
        # Reset in-memory test state before each test
        _in_memory_cycles.clear()
        _in_memory_qualifying_days.clear()
        restart_funding_account(target_stage="PHASE_1", reason="TEST_SETUP", force_close_active=True)

    def test_legion_constants_and_defaults(self):
        self.assertEqual(LEGION_PHASE_1_TARGET, 5400.0)
        self.assertEqual(LEGION_PHASE_2_TARGET, 5250.0)
        self.assertEqual(GUARDIAN_MAX_RISK_PER_TRADE, 25.0)
        self.assertEqual(GUARDIAN_MAX_DAILY_TRADES, 3)
        self.assertEqual(GUARDIAN_DAILY_LOSS_LIMIT, 75.0)
        self.assertEqual(LEGION_QUALIFYING_DAY_PROFIT, 25.0)

    def test_active_cycle_initialization(self):
        cycle = get_active_cycle()
        self.assertIsNotNone(cycle)
        self.assertEqual(cycle["stage"], "PHASE_1")
        self.assertEqual(cycle["status"], "ACTIVE")
        self.assertEqual(cycle["starting_capital"], 5000.0)
        self.assertEqual(cycle["current_equity"], 5000.0)
        self.assertEqual(cycle["target_equity"], 5400.0)
        self.assertEqual(cycle["target_profit"], 400.0)
        self.assertEqual(cycle["qualifying_days"], 0)
        self.assertEqual(cycle["required_qualifying_days"], 3)
        self.assertEqual(cycle["today_trade_count"], 0)
        self.assertEqual(cycle["today_realized_pnl"], 0.0)

    def test_qualifying_days_evaluation(self):
        # Trade 1: +$30 profit today -> meets +$25 qualifying threshold
        cycle = record_cycle_trade_pnl(30.0, is_win=True)
        self.assertEqual(cycle["current_equity"], 5030.0)
        self.assertEqual(cycle["qualifying_days"], 1)

        # Trade 2: +$10 today -> already qualified today, stays 1
        cycle = record_cycle_trade_pnl(10.0, is_win=True)
        self.assertEqual(cycle["current_equity"], 5040.0)
        self.assertEqual(cycle["qualifying_days"], 1)

    def test_guardian_max_trades_circuit_breaker(self):
        # Take 3 trades
        record_cycle_trade_pnl(10.0, is_win=True)
        record_cycle_trade_pnl(-5.0, is_win=False)
        record_cycle_trade_pnl(15.0, is_win=True)

        gate = evaluate_guardian_circuit_breaker()
        self.assertFalse(gate["allowed"])
        self.assertIn("Daily trade quota reached (3/3)", gate["reason"])

    def test_guardian_daily_loss_circuit_breaker(self):
        # 3 losses totaling -$75.00
        record_cycle_trade_pnl(-25.0, is_win=False)
        record_cycle_trade_pnl(-25.0, is_win=False)
        record_cycle_trade_pnl(-25.0, is_win=False)

        gate = evaluate_guardian_circuit_breaker()
        self.assertFalse(gate["allowed"])
        self.assertIn("Guardian daily loss limit reached", gate["reason"])

    def test_restart_funding_account_safe_archive(self):
        # Make some profit in Cycle 1
        record_cycle_trade_pnl(30.0, is_win=True)
        cycle1 = get_active_cycle()
        self.assertEqual(cycle1["current_equity"], 5030.0)
        old_cycle_id = cycle1["cycle_id"]

        # User restarts and promotes to Phase 2
        res = restart_funding_account(target_stage="PHASE_2", reason="PASSED_PHASE_1")
        self.assertTrue(res["success"])

        # Active cycle is now Cycle 2 with fresh $5,000.00
        cycle2 = get_active_cycle()
        self.assertNotEqual(cycle2["cycle_id"], old_cycle_id)
        self.assertEqual(cycle2["stage"], "PHASE_2")
        self.assertEqual(cycle2["starting_capital"], 5000.0)
        self.assertEqual(cycle2["current_equity"], 5000.0)
        self.assertEqual(cycle2["target_equity"], 5250.0)
        self.assertEqual(cycle2["qualifying_days"], 0)

        # Verify old cycle was preserved in history
        history = res["archived_cycle"]
        self.assertEqual(history["cycle_id"], old_cycle_id)
        self.assertEqual(history["current_equity"], 5030.0)
        self.assertEqual(history["status"], "ARCHIVED_RESTARTED")

    def test_master_account_payout_simulation(self):
        # Initialize Master stage
        restart_funding_account(target_stage="MASTER_FUNDED", reason="PROMOTED_TO_MASTER")
        cycle = get_active_cycle()
        self.assertEqual(cycle["stage"], "MASTER_FUNDED")

        # Simulate +$300 profit and 5 completed qualifying days
        record_cycle_trade_pnl(300.0, is_win=True)
        cycle = get_active_cycle()
        cycle["qualifying_days"] = 5
        self.assertEqual(cycle["current_equity"], 5300.0)

        # Request payout
        payout = request_master_payout()
        self.assertTrue(payout["success"])
        self.assertEqual(payout["requested_profit"], 300.0)
        self.assertEqual(payout["trader_share_80_pct"], 240.0)
        self.assertEqual(payout["firm_share_20_pct"], 60.0)

        # Active balance returns to $5,000.00
        cycle_after_payout = get_active_cycle()
        self.assertEqual(cycle_after_payout["current_equity"], 5000.0)

if __name__ == "__main__":
    unittest.main()
