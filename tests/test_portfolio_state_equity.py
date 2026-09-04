"""
Unit tests for engine/portfolio_state.py
Verifies dynamic portfolio equity, starting capital configuration, and dollar position sizing.
"""

import unittest
from engine.portfolio_state import (
    set_starting_capital,
    get_portfolio_state,
    record_realized_trade_pnl,
    calculate_signal_dollar_values
)

class TestPortfolioStateEquity(unittest.TestCase):

    def setUp(self):
        set_starting_capital(1000000.0, account_id="TEST_VAULT")

    def test_starting_capital_initialization(self):
        state = get_portfolio_state(account_id="TEST_VAULT")
        self.assertEqual(state["starting_capital"], 1000000.0)
        self.assertEqual(state["current_equity"], 1000000.0)
        self.assertEqual(state["total_pnl"], 0.0)
        self.assertEqual(state["total_trades"], 0)

    def test_dollar_level_calculations(self):
        vals = calculate_signal_dollar_values(
            entry_price=2865.0,
            stop_loss=2855.0,
            tp1=2875.0,
            tp2=2886.0,
            tp3=2907.0,
            side="BUY",
            equity=1000000.0,
            risk_pct=0.01
        )
        self.assertEqual(vals["account_equity"], 1000000.0)
        self.assertEqual(vals["sl_dollar"], -10000.0)
        self.assertEqual(vals["sl_dollar_formatted"], "-$10,000.00")
        self.assertEqual(vals["tp1_dollar"], 10000.0)
        self.assertEqual(vals["tp1_dollar_formatted"], "+$10,000.00")
        self.assertEqual(vals["tp2_dollar"], 21000.0)
        self.assertEqual(vals["tp2_dollar_formatted"], "+$21,000.00")
        self.assertEqual(vals["tp3_dollar"], 42000.0)
        self.assertEqual(vals["tp3_dollar_formatted"], "+$42,000.00")
        self.assertEqual(vals["lots"], 10.0)

    def test_realized_loss_updates_equity(self):
        state_after_loss = record_realized_trade_pnl(-10000.0, is_win=False, account_id="TEST_VAULT")
        self.assertEqual(state_after_loss["current_equity"], 990000.0)
        self.assertEqual(state_after_loss["total_pnl"], -10000.0)
        self.assertEqual(state_after_loss["losses"], 1)
        self.assertEqual(state_after_loss["wins"], 0)
        self.assertEqual(state_after_loss["total_trades"], 1)
        self.assertEqual(state_after_loss["drawdown_pct"], 1.0)

    def test_realized_win_updates_equity(self):
        record_realized_trade_pnl(-10000.0, is_win=False, account_id="TEST_VAULT")
        state_after_win = record_realized_trade_pnl(21000.0, is_win=True, account_id="TEST_VAULT")
        self.assertEqual(state_after_win["current_equity"], 1011000.0)
        self.assertEqual(state_after_win["total_pnl"], 11000.0)
        self.assertEqual(state_after_win["wins"], 1)
        self.assertEqual(state_after_win["losses"], 1)
        self.assertEqual(state_after_win["total_trades"], 2)
        self.assertEqual(state_after_win["win_rate_pct"], 50.0)

if __name__ == "__main__":
    unittest.main()
