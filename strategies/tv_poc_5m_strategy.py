"""
TradingView POC 5min Strategy.

Signal comes from TradingView webhook — uses real Volume Profile POC.
When 5min candle closes:
  - close > POC → BUY on next candle open
  - close < POC → SELL on next candle open

This file handles trade execution after webhook signal is received.
"""

import pandas as pd
import yfinance as yf
from datetime import datetime
from abc import ABC, abstractmethod

# Risk settings
ATR_SL_MULTIPLIER = 1.5   # SL = 1.5 × ATR
ATR_TP_MULTIPLIER = 2.5   # TP = 2.5 × ATR (1.67:1 RR minimum)
POSITION_SIZE     = 0.02  # 2% of balance per trade
GOLD_TICKER       = "GOLD"


def get_atr(period: int = 14) -> float:
    """Get current ATR from 5min gold data."""
    try:
        df = yf.download("GC=F", period="5d", interval="5m",
                         auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if df.empty:
            return 5.0  # fallback $5 ATR
        atr = (df["High"] - df["Low"]).rolling(period).mean().iloc[-1]
        return float(atr)
    except Exception:
        return 5.0


class TVPoc5mStrategy:
    """
    Executes trades based on TradingView webhook signals.
    Does NOT generate signals itself — signals come from TradingView.
    """
    name = "TV_POC_5M"

    def __init__(self, broker, brain, save_memory_fn):
        self.broker = broker
        self.brain = brain
        self.save_memory = save_memory_fn
        self.last_signal = None
        self.last_signal_time = None

    def execute_buy(self, price: float, poc: float, regime: str) -> dict:
        """Open a LONG position based on TradingView POC signal."""
        atr    = get_atr()
        sl_pct = (atr * ATR_SL_MULTIPLIER) / price
        tp_pct = (atr * ATR_TP_MULTIPLIER) / price

        pos = self.broker.open_position(
            GOLD_TICKER, "LONG", POSITION_SIZE, sl_pct, tp_pct
        )
        self.brain.record_trade({
            "trade_id":   pos.id,
            "symbol":     GOLD_TICKER,
            "side":       "LONG",
            "open_price": pos.open_fill.price_final,
            "quantity":   pos.quantity,
            "fees":       pos.open_fill.fee_amt,
            "open_time":  pos.open_time,
            "market_conditions": {
                "regime":   regime,
                "strategy": "TV_POC_5M",
                "poc":      poc,
                "signal":   "close_above_poc",
            },
        })
        self.save_memory("open_positions", {pos.id: {
            "id":         pos.id,
            "symbol":     GOLD_TICKER,
            "side":       "LONG",
            "qty":        pos.quantity,
            "open_price": pos.open_fill.price_final,
            "stop_loss":  pos.stop_loss,
            "take_profit": pos.take_profit,
            "open_time":  pos.open_time,
            "strategy":   "TV_POC_5M",
        }})

        print(f"  [TV_POC] → LONG at ${pos.open_fill.price_final:,.2f} | POC=${poc:,.2f}")
        print(f"             SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
        return {"status": "opened", "side": "LONG", "price": pos.open_fill.price_final}

    def execute_sell(self, price: float, poc: float, regime: str) -> dict:
        """Open a SHORT position based on TradingView POC signal."""
        atr    = get_atr()
        sl_pct = (atr * ATR_SL_MULTIPLIER) / price
        tp_pct = (atr * ATR_TP_MULTIPLIER) / price

        pos = self.broker.open_position(
            GOLD_TICKER, "SHORT", POSITION_SIZE, sl_pct, tp_pct
        )
        self.brain.record_trade({
            "trade_id":   pos.id,
            "symbol":     GOLD_TICKER,
            "side":       "SHORT",
            "open_price": pos.open_fill.price_final,
            "quantity":   pos.quantity,
            "fees":       pos.open_fill.fee_amt,
            "open_time":  pos.open_time,
            "market_conditions": {
                "regime":   regime,
                "strategy": "TV_POC_5M",
                "poc":      poc,
                "signal":   "close_below_poc",
            },
        })
        self.save_memory("open_positions", {pos.id: {
            "id":         pos.id,
            "symbol":     GOLD_TICKER,
            "side":       "SHORT",
            "qty":        pos.quantity,
            "open_price": pos.open_fill.price_final,
            "stop_loss":  pos.stop_loss,
            "take_profit": pos.take_profit,
            "open_time":  pos.open_time,
            "strategy":   "TV_POC_5M",
        }})

        print(f"  [TV_POC] → SHORT at ${pos.open_fill.price_final:,.2f} | POC=${poc:,.2f}")
        print(f"             SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
        return {"status": "opened", "side": "SHORT", "price": pos.open_fill.price_final}
