"""
autotrader.py
Runs SMA Crossover (20/50) on BTC automatically.
Checks every 4 hours. Only trades BTC. Only the strategy that passed.
"""
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine.price_feed import get_feed
from engine.broker import HonestBroker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.strategies import SMACrossover
import yfinance as yf
import pandas as pd
from datetime import datetime

feed     = get_feed()
broker   = HonestBroker(feed)
strategy = SMACrossover()
CHECK_INTERVAL = 60 * 60 * 4   # every 4 hours

def get_recent_history():
    df = yf.download("BTC-USD", period="6mo", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df

def has_open_btc():
    return any(p.symbol == "BTC" for p in broker.positions.values())

def run_once():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"\n[{now}] Checking SMA signal on BTC...")

    try:
        df      = get_recent_history()
        signals = strategy.generate_signals(df)
        latest  = signals.iloc[-1]
        price   = df["Close"].iloc[-1]
        fast    = df["Close"].rolling(20).mean().iloc[-1]
        slow    = df["Close"].rolling(50).mean().iloc[-1]

        print(f"  BTC price : ${float(price):,.2f}")
        print(f"  SMA20     : ${float(fast):,.2f}")
        print(f"  SMA50     : ${float(slow):,.2f}")
        print(f"  Signal    : {'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")

        if latest == 1 and not has_open_btc():
            print("  → Opening BTC position (5% of capital)")
            pos = broker.open_position("BTC","LONG",0.05,STOP_LOSS_PCT,TAKE_PROFIT_PCT)
            print(f"  → Opened at ${pos.open_fill.price_final:,.2f} | "
                  f"stop=${pos.stop_loss:,.2f} | target=${pos.take_profit:,.2f}")

        elif latest == -1 and has_open_btc():
            for pid, pos in list(broker.positions.items()):
                if pos.symbol == "BTC":
                    closed = broker.close_position(pid, reason="sma_signal")
                    tag = "PROFIT" if closed.pnl > 0 else "LOSS"
                    print(f"  → Closed at ${closed.close_fill.price_final:,.2f} | "
                          f"PnL: ${closed.pnl:+.2f} ({tag})")

        else:
            if has_open_btc():
                # check stops
                closed = broker.check_stops()
                for c in closed:
                    tag = "PROFIT" if c.pnl > 0 else "LOSS"
                    print(f"  → Stop hit: closed at ${c.close_fill.price_final:,.2f} | "
                          f"PnL: ${c.pnl:+.2f} ({tag})")
            print("  → No action taken.")

        s = broker.status_report()
        print(f"  Portfolio: ${s['portfolio_value']:,.2f} | "
              f"PnL: ${s['total_pnl']:+.2f} | "
              f"Trades: {s['total_trades']}")

    except Exception as e:
        print(f"  ERROR: {e}")

def loop():
    while True:
        run_once()
        print(f"  Next check in 4 hours...")
        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    print("\n" + "="*50)
    print("  AUTO-TRADER: SMA Crossover (20/50) on BTC")
    print("  Only strategy that passed the backtest.")
    print("  Checks every 4 hours. Saves all trades.")
    print("  Press Ctrl+C to stop.")
    print("="*50)
    run_once()
    loop()
