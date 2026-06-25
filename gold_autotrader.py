"""
gold_autotrader.py
Uses shared_state.py — same broker as dashboard.
All trades visible in dashboard instantly.
"""
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.gold_strategies import GoldSMACrossover, GoldTrendFilter
import yfinance as yf
import pandas as pd
from datetime import datetime

strat1 = GoldSMACrossover()
strat2 = GoldTrendFilter()
CHECK_INTERVAL = 60 * 60 * 4
GOLD_TICKER = "GOLD"

def get_gold_history():
    df = yf.download("GLD", period="1y", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    # scale GLD to real gold price
    df["Close"] = df["Close"] * 10.0
    df["High"]  = df["High"]  * 10.0
    df["Low"]   = df["Low"]   * 10.0
    df["Open"]  = df["Open"]  * 10.0
    return df

def has_open_gold():
    return any(p.symbol == GOLD_TICKER for p in broker.positions.values())

def run_once():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"\n[{now}] Checking gold strategies...")
    try:
        df = get_gold_history()
        if df.empty:
            print("  Could not fetch gold history.")
            return

        sig1  = strat1.generate_signals(df).iloc[-1]
        sig2  = strat2.generate_signals(df).iloc[-1]
        tick  = feed.get_price(GOLD_TICKER)
        price = tick["price"]

        sma9   = float(df["Close"].rolling(9).mean().iloc[-1])
        ema30  = float(df["Close"].ewm(span=30, adjust=False).mean().iloc[-1])
        ema50  = float(df["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
        sma200 = float(df["Close"].rolling(200).mean().iloc[-1])

        print(f"  Gold price : ${price:,.2f}  (live from gold-api.com)")
        print(f"  SMA9={sma9:,.2f}  EMA30={ema30:,.2f}  EMA50={ema50:,.2f}  SMA200={sma200:,.2f}")
        print(f"  Signal1 (SMA9/EMA30)  : {'BUY' if sig1==1 else 'SELL' if sig1==-1 else 'HOLD'}")
        print(f"  Signal2 (TrendFilter) : {'BUY' if sig2==1 else 'SELL' if sig2==-1 else 'HOLD'}")

        combined = 1 if (sig1==1 and sig2==1) else -1 if (sig1==-1 or sig2==-1) else 0

        if combined == 1 and not has_open_gold():
            print("  → BOTH say BUY. Opening gold position (5% of capital).")
            pos = broker.open_position(
                GOLD_TICKER, "LONG", 0.05, STOP_LOSS_PCT, TAKE_PROFIT_PCT
            )
            print(f"  → Opened at ${pos.open_fill.price_final:,.2f}")
            print(f"     Stop loss  : ${pos.stop_loss:,.2f}")
            print(f"     Take profit: ${pos.take_profit:,.2f}")

        elif combined == -1 and has_open_gold():
            for pid, pos in list(broker.positions.items()):
                if pos.symbol == GOLD_TICKER:
                    closed = broker.close_position(pid, reason="strategy_signal")
                    tag = "PROFIT" if closed.pnl > 0 else "LOSS"
                    print(f"  → Closed at ${closed.close_fill.price_final:,.2f} | "
                          f"PnL: ${closed.pnl:+.2f} ({tag})")
        else:
            closed = broker.check_stops()
            for c in closed:
                tag = "PROFIT" if c.pnl > 0 else "LOSS"
                print(f"  → Stop hit: ${c.close_fill.price_final:,.2f} | "
                      f"PnL: ${c.pnl:+.2f} ({tag})")
            if not closed:
                print("  → HOLD. No action.")

        s = broker.status_report()
        print(f"  Portfolio : ${s['portfolio_value']:,.2f} | "
              f"PnL: ${s['total_pnl']:+.2f} | "
              f"Trades: {s['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()

def start():
    run_once()
    while True:
        print(f"\n  Next check in 4 hours...")
        time.sleep(CHECK_INTERVAL)
        run_once()

if __name__ == "__main__":
    print("\n" + "="*55)
    print("  GOLD AUTO-TRADER")
    print("  Shares broker with dashboard — all trades visible")
    print("  Checks every 4 hours")
    print("="*55)
    start()


# ── HTF Strategy integration ─────────────────────────────────────────────────
def run_htf_check():
    """Runs HTF strategy check on H1 data separately from main strategies."""
    try:
        import yfinance as yf
        from strategies.htf_strategy import HTFStrategy
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        print(f"\n[{now}] HTF Strategy Check...")
        df = yf.download("GC=F", period="60d", interval="1h",
                         auto_adjust=True, progress=False)
        if isinstance(df.columns, __import__('pandas').MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if df.empty:
            print("  HTF: No H1 data.")
            return
        strat   = HTFStrategy()
        signals = strat.generate_signals(df)
        latest  = signals.iloc[-1]
        price   = float(df["Close"].iloc[-1])
        print(f"  HTF Signal: {'SELL' if latest==-1 else 'BUY' if latest==1 else 'HOLD'}")
        print(f"  HTF Price : ${price:,.2f}")
        if latest == -1:
            print("  HTF → SHORT signal fired. Manual review recommended.")
        elif latest == 1:
            print("  HTF → LONG signal fired. Manual review recommended.")
    except Exception as e:
        print(f"  HTF error: {e}")
