import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.gold_strategies import GoldSMACrossover, GoldTrendFilter
from strategies.htf_strategy import HTFStrategy
from news_guard import safe_to_trade, get_upcoming_high_impact
from brain import BotBrain
from database import init_db, get_all_trades
import yfinance as yf
import pandas as pd
from datetime import datetime, timezone

init_db()
brain  = BotBrain()
strat1 = GoldSMACrossover()
strat2 = GoldTrendFilter()
htf    = HTFStrategy()
CHECK_INTERVAL = 60 * 60 * 4
GOLD_TICKER    = "GOLD"
START_CAPITAL  = 10000.0

def get_gold_history_daily():
    df = yf.download("GC=F", period="1y", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df

def get_gold_history_h1():
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df

def has_open_position(symbol, side=None):
    for p in broker.positions.values():
        if p.symbol == symbol:
            if side is None or p.side == side:
                return True
    return False

def get_open_id(symbol, side=None):
    for pid, p in broker.positions.items():
        if p.symbol == symbol:
            if side is None or p.side == side:
                return pid
    return None

def get_market_conditions(df):
    close  = df["Close"]
    sma9   = float(close.rolling(9).mean().iloc[-1])
    ema30  = float(close.ewm(span=30, adjust=False).mean().iloc[-1])
    ema50  = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
    sma200 = float(close.rolling(200).mean().iloc[-1])
    price  = float(close.iloc[-1])
    momentum = float((close.iloc[-1] - close.iloc[-6]) / close.iloc[-6] * 100)
    return {
        "price": price, "sma9": sma9, "ema30": ema30,
        "ema50": ema50, "sma200": sma200, "momentum": momentum,
        "above_200sma": price > sma200, "above_ema50": price > ema50,
    }

def run_once():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"\n{'='*55}")
    print(f"[{now}] Gold Auto-Trader Check")
    print(f"  Generation: {brain.params['generation']} | Episode: {brain.params['episode']}")
    print(f"  SL: {brain.params['stop_loss_pct']*100:.2f}% | TP: {brain.params['take_profit_pct']*100:.2f}%")

    safe, reason = safe_to_trade()
    if not safe:
        print(f"  ⛔ NOT SAFE: {reason}")
        return

    upcoming = get_upcoming_high_impact()
    if upcoming:
        print(f"  ⚠️  Upcoming news:")
        for e in upcoming:
            print(f"     {e['title']} at {e['time']}")

    try:
        # ── Daily strategies (LONG only) ─────────────────────────────────
        df_d1 = get_gold_history_daily()
        if not df_d1.empty:
            sig1 = strat1.generate_signals(df_d1).iloc[-1]
            sig2 = strat2.generate_signals(df_d1).iloc[-1]
            tick = feed.get_price(GOLD_TICKER)
            price = tick["price"]
            conditions = get_market_conditions(df_d1)

            print(f"\n  [D1 Strategies]")
            print(f"  Gold price : ${price:,.2f}")
            print(f"  Signal1 (SMA9/EMA30)  : {'BUY' if sig1==1 else 'SELL' if sig1==-1 else 'HOLD'}")
            print(f"  Signal2 (TrendFilter) : {'BUY' if sig2==1 else 'SELL' if sig2==-1 else 'HOLD'}")

            combined = 1 if (sig1==1 and sig2==1) else -1 if (sig1==-1 or sig2==-1) else 0

            all_trades  = get_all_trades()
            recent_pnls = [t.get("pnl",0) for t in all_trades[-20:] if t.get("pnl") is not None]
            position_size = brain.get_position_size(price, recent_pnls)

            if combined == 1 and not has_open_position(GOLD_TICKER, "LONG"):
                print(f"  → D1 BUY signal. Opening LONG (size: {position_size*100:.1f}%)")
                pos = broker.open_position(GOLD_TICKER, "LONG", position_size,
                                           brain.params["stop_loss_pct"],
                                           brain.params["take_profit_pct"])
                brain.record_trade({
                    "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                    "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                    "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                    "market_conditions": conditions,
                })
                print(f"  → Opened LONG at ${pos.open_fill.price_final:,.2f}")
                print(f"     Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")

            elif combined == -1 and has_open_position(GOLD_TICKER, "LONG"):
                pid = get_open_id(GOLD_TICKER, "LONG")
                closed = broker.close_position(pid, reason="d1_signal")
                tag = "PROFIT" if closed.pnl > 0 else "LOSS"
                brain.record_trade({
                    "trade_id": closed.id, "symbol": GOLD_TICKER, "side": "LONG",
                    "open_price": closed.open_fill.price_final,
                    "close_price": closed.close_fill.price_final,
                    "quantity": closed.quantity, "pnl": closed.pnl,
                    "fees": closed.open_fill.fee_amt + closed.close_fill.fee_amt,
                    "open_time": closed.open_time, "close_time": closed.close_time,
                    "close_reason": closed.close_reason, "duration_hrs": 0,
                    "market_conditions": conditions,
                })
                print(f"  → Closed LONG | PnL: ${closed.pnl:+.2f} ({tag})")
            else:
                stopped = broker.check_stops()
                for c in stopped:
                    tag = "PROFIT" if c.pnl > 0 else "LOSS"
                    print(f"  → Stop hit: ${c.close_fill.price_final:,.2f} | PnL: ${c.pnl:+.2f} ({tag})")
                if not stopped:
                    print("  → D1 HOLD.")

        # ── HTF Strategy (LONG + SHORT) ───────────────────────────────────
        df_h1 = get_gold_history_h1()
        if not df_h1.empty:
            print(f"\n  [HTF Strategy - H1]")
            htf_signals = htf.generate_signals(df_h1)
            htf_latest  = htf_signals.iloc[-1]
            htf_price   = float(df_h1["Close"].iloc[-1])
            atr = float((df_h1["High"]-df_h1["Low"]).rolling(14).mean().iloc[-1])

            print(f"  HTF Signal: {'SELL' if htf_latest==-1 else 'BUY' if htf_latest==1 else 'HOLD'}")

            if htf_latest == -1 and not has_open_position(GOLD_TICKER, "SHORT"):
                sl_pct = atr * 1.5 / htf_price
                tp_pct = atr * 3.0 / htf_price
                print(f"  → HTF SHORT signal. Opening SHORT...")
                pos = broker.open_position(GOLD_TICKER, "SHORT",
                                           brain.params["position_size"],
                                           sl_pct, tp_pct)
                brain.record_trade({
                    "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                    "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                    "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                    "market_conditions": {"price": htf_price, "atr": atr},
                })
                print(f"  → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
                print(f"     Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")

            elif htf_latest == 1 and not has_open_position(GOLD_TICKER, "LONG"):
                sl_pct = atr * 1.5 / htf_price
                tp_pct = atr * 3.0 / htf_price
                print(f"  → HTF LONG signal. Opening LONG...")
                pos = broker.open_position(GOLD_TICKER, "LONG",
                                           brain.params["position_size"],
                                           sl_pct, tp_pct)
                print(f"  → Opened LONG at ${pos.open_fill.price_final:,.2f}")

            elif has_open_position(GOLD_TICKER, "SHORT"):
                stopped = broker.check_stops()
                for c in stopped:
                    if c.side == "SHORT":
                        tag = "PROFIT" if c.pnl > 0 else "LOSS"
                        print(f"  → SHORT stop hit | PnL: ${c.pnl:+.2f} ({tag})")
                if not stopped:
                    print("  → HTF SHORT position open. Monitoring.")
            else:
                print("  → HTF HOLD.")

        # ── Episode check ─────────────────────────────────────────────────
        report    = broker.status_report()
        portfolio = report["portfolio_value"]
        ended, reason = brain.check_episode_end(portfolio, START_CAPITAL)
        if ended:
            brain.end_episode(portfolio, START_CAPITAL, reason)

        print(f"\n  Portfolio : ${portfolio:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()

def loop():
    while True:
        print(f"\n  Next check in 4 hours...")
        time.sleep(CHECK_INTERVAL)
        run_once()

if __name__ == "__main__":
    print("\n" + "="*55)
    print("  GOLD AUTO-TRADER v3.0")
    print("  D1 strategies : SMA9/EMA30 + TrendFilter (LONG)")
    print("  HTF strategy  : Sweep+MSS+FVG+POC (LONG+SHORT)")
    print("  News guard    : Active")
    print("  Learning      : Active")
    print("  Short selling : Active")
    print("="*55)
    run_once()
    loop()
