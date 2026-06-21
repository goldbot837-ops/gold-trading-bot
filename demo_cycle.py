import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engine.price_feed import get_feed
from engine.broker import HonestBroker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
import time

def print_fill(label, fill):
    print(f"  {label}:")
    print(f"    Raw price from feed : ${fill.price_raw:>12,.2f}")
    print(f"    Slippage applied    : ${fill.slippage_amt:>12.4f}")
    print(f"    Final fill price    : ${fill.price_final:>12,.2f}")
    print(f"    Quantity            :  {fill.quantity:>12.8f}")
    print(f"    Notional            : ${fill.notional:>12,.2f}")
    print(f"    Fee (0.10%)         : ${fill.fee_amt:>12.4f}")
    print(f"    Source              : {fill.source}")

def main():
    print("\n" + "="*55)
    print("  PAPER TRADING BOT - HONEST CYCLE")
    print("="*55)

    feed   = get_feed()
    broker = HonestBroker(feed, starting_capital=10000.0)
    print(f"\n  Starting capital: ${broker.starting_capital:,.2f}")

    print("\n--- Current Prices ---")
    for sym in ["BTC", "ETH", "SOL"]:
        tick = feed.get_price(sym)
        tag  = "LIVE" if tick["is_live"] else "SIMULATED"
        print(f"  {sym}: ${tick['price']:>10,.2f}  [{tag}]")

    print("\n--- Opening BTC position (5% of capital) ---")
    pos_btc = broker.open_position("BTC", "LONG", 0.05, STOP_LOSS_PCT, TAKE_PROFIT_PCT)
    print_fill("BTC Open", pos_btc.open_fill)
    print(f"  Stop-loss  : ${pos_btc.stop_loss:,.2f}")
    print(f"  Take-profit: ${pos_btc.take_profit:,.2f}")
    print(f"  Cash left  : ${broker.cash:,.2f}")

    print("\n--- Opening ETH position (3% of capital) ---")
    pos_eth = broker.open_position("ETH", "LONG", 0.03, STOP_LOSS_PCT, TAKE_PROFIT_PCT)
    print_fill("ETH Open", pos_eth.open_fill)
    print(f"  Cash left  : ${broker.cash:,.2f}")

    print("\n--- Portfolio snapshot ---")
    s = broker.status_report()
    print(f"  Cash          : ${s['cash']:,.2f}")
    print(f"  Portfolio val : ${s['portfolio_value']:,.2f}")
    for op in s["open_positions"]:
        direction = "UP" if op["unrealized"] >= 0 else "DOWN"
        print(f"  [{op['id']}] {op['symbol']} unrealized PnL = ${op['unrealized']:+.2f} ({direction})")

    print("\n--- Checking stops (5 ticks) ---")
    for i in range(5):
        time.sleep(0.2)
        closed = broker.check_stops()
        for c in closed:
            tag = "PROFIT" if c.pnl > 0 else "LOSS"
            print(f"  Tick {i+1}: {c.symbol} closed by {c.close_reason} | PnL: ${c.pnl:+.4f} ({tag})")

    print("\n--- Closing remaining positions ---")
    for pid in list(broker.positions.keys()):
        pos = broker.positions[pid]
        c   = broker.close_position(pid, reason="demo_end")
        tag = "PROFIT" if c.pnl > 0 else "LOSS"
        print_fill(f"{pos.symbol} Close", c.close_fill)
        print(f"  PnL: ${c.pnl:+.4f} ({tag})")

    print("\n" + "="*55)
    print("  FINAL HONEST REPORT")
    print("="*55)
    s = broker.status_report()
    print(f"  Starting capital : ${s['starting_capital']:,.2f}")
    print(f"  Final value      : ${s['portfolio_value']:,.2f}")
    print(f"  Total PnL        : ${s['total_pnl']:+.2f}")
    print(f"  Return           : {s['return_pct']:+.3f}%")
    print(f"  Trades           : {s['total_trades']}  (wins: {s['wins']}  losses: {s['losses']})")
    print(f"  Win rate         : {s['win_rate_pct']:.1f}%")
    print(f"  Max drawdown     : {s['drawdown_pct']:.3f}%")
    print("\n  Every number above came from the feed. Nothing was faked.")

if __name__ == "__main__":
    main()
