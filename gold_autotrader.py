import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.gold_strategies import GoldSMACrossover, GoldTrendFilter
from strategies.htf_strategy import HTFStrategy
from strategies.poc_strategy import POCStrategy
from news_guard import safe_to_trade, get_upcoming_high_impact
from brain import BotBrain
from database import init_db, get_all_trades
import yfinance as yf
import pandas as pd
from datetime import datetime

init_db()
brain  = BotBrain()
strat1 = GoldSMACrossover()
strat2 = GoldTrendFilter()
htf    = HTFStrategy()
poc    = POCStrategy()
CHECK_INTERVAL = 60 * 60 * 4
POC_BUFFER     = 15.0
GOLD_TICKER    = "GOLD"
START_CAPITAL  = 10000.0

def get_regime():
    """
    Detects market regime using ADX + price vs EMAs on D1.
    Returns: TRENDING_UP, TRENDING_DOWN, RANGING, CHOPPY, UNKNOWN
    """
    try:
        from regime_detector import detect_regime
        result = detect_regime()
        return result["regime"]
    except Exception as e:
        print(f"  [Regime] Error: {e} — defaulting to UNKNOWN")
        return "UNKNOWN"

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

def run_once():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"\n{'='*55}")
    print(f"[{now}] Gold Auto-Trader v3.0")
    print(f"  Gen: {brain.params['generation']} | Episode: {brain.params['episode']}")

    # ── News check ────────────────────────────────────────────
    safe, reason = safe_to_trade()
    if not safe:
        print(f"  ⛔ NOT SAFE: {reason}")
        return

    upcoming = get_upcoming_high_impact()
    if upcoming:
        for e in upcoming:
            print(f"  ⚠️  Upcoming: {e['title']} at {e['time']}")

    # ── Regime detection ──────────────────────────────────────
    regime = get_regime()
    print(f"\n  [Regime] Current market: {regime}")

    # Decide which strategies to run
    run_d1   = regime in ["TRENDING_UP", "UNKNOWN"]
    run_htf_long  = regime in ["TRENDING_UP", "UNKNOWN"]
    run_htf_short = regime in ["TRENDING_DOWN", "UNKNOWN"]
    skip_all = regime in ["RANGING", "CHOPPY"]

    if skip_all:
        print(f"  [Regime] Market is {regime} — running POC mean reversion.")
        try:
            df_h1 = get_gold_history_h1()
            if not df_h1.empty:
                from strategies.poc_strategy import POCStrategy
                poc_s   = POCStrategy()
                levels  = poc_s.get_levels(df_h1)
                signals = poc_s.generate_signals(df_h1)
                latest  = signals.iloc[-1]
                price   = float(df_h1["Close"].iloc[-1])
                if levels:
                    print(f"  [POC] POC=${levels['poc']:,.2f} VAH=${levels['vah']:,.2f} VAL=${levels['val']:,.2f}")
                print(f"  [POC] Signal: {'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")
                if latest == 1 and not has_open_position(GOLD_TICKER, "LONG"):
                    sl_pct = POC_BUFFER / price
                    tp_pct = abs(levels["vah"] - price) / price if levels else 0.004
                    pos = broker.open_position(GOLD_TICKER, "LONG", 0.005, sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "strategy": "POC"},
                    })
                    print(f"  [POC] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
                    print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
                elif latest == -1 and not has_open_position(GOLD_TICKER, "SHORT"):
                    sl_pct = POC_BUFFER / price
                    tp_pct = abs(price - levels["val"]) / price if levels else 0.004
                    pos = broker.open_position(GOLD_TICKER, "SHORT", 0.005, sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "strategy": "POC"},
                    })
                    print(f"  [POC] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
                    print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
                else:
                    stopped = broker.check_stops()
                    for c in stopped:
                        tag = "PROFIT" if c.pnl > 0 else "LOSS"
                        print(f"  [POC] → Stop hit | PnL: ${c.pnl:+.2f} ({tag})")
                    if not stopped:
                        print(f"  [POC] → HOLD. Price not at POC level.")
        except Exception as e:
            print(f"  [POC] Error: {e}")
        report = broker.status_report()
        print(f"\n  Portfolio: ${report['portfolio_value']:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")
        print(f"\n  Next check in 4 hours...")
        return

    print(f"  [Regime] D1 strategies: {'✅ Active' if run_d1 else '❌ Off'}")
    print(f"  [Regime] HTF LONG: {'✅ Active' if run_htf_long else '❌ Off'}")
    print(f"  [Regime] HTF SHORT: {'✅ Active' if run_htf_short else '❌ Off'}")

    try:
        all_trades    = get_all_trades()
        recent_pnls   = [t.get("pnl",0) for t in all_trades[-20:] if t.get("pnl") is not None]
        tick          = feed.get_price(GOLD_TICKER)
        price         = tick["price"]
        position_size = brain.get_position_size(price, recent_pnls)

        # ── D1 Strategies (LONG only) ─────────────────────────
        if run_d1:
            df_d1 = get_gold_history_daily()
            if not df_d1.empty:
                sig1 = strat1.generate_signals(df_d1).iloc[-1]
                sig2 = strat2.generate_signals(df_d1).iloc[-1]

                print(f"\n  [D1] Gold: ${price:,.2f}")
                print(f"  [D1] SMA9/EMA30   : {'BUY' if sig1==1 else 'SELL' if sig1==-1 else 'HOLD'}")
                print(f"  [D1] TrendFilter  : {'BUY' if sig2==1 else 'SELL' if sig2==-1 else 'HOLD'}")

                combined = 1 if (sig1==1 and sig2==1) else -1 if (sig1==-1 or sig2==-1) else 0

                if combined == 1 and not has_open_position(GOLD_TICKER, "LONG"):
                    print(f"  [D1] → BOTH agree: BUY. Opening LONG ({position_size*100:.1f}%)")
                    pos = broker.open_position(GOLD_TICKER, "LONG", position_size,
                                               brain.params["stop_loss_pct"],
                                               brain.params["take_profit_pct"])
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "price": price},
                    })
                    print(f"  [D1] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
                    print(f"         Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")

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
                        "market_conditions": {"regime": regime},
                    })
                    print(f"  [D1] → Closed LONG | PnL: ${closed.pnl:+.2f} ({tag})")
                else:
                    stopped = broker.check_stops()
                    for c in stopped:
                        tag = "PROFIT" if c.pnl > 0 else "LOSS"
                        print(f"  [D1] → Stop hit | PnL: ${c.pnl:+.2f} ({tag})")
                    if not stopped:
                        print(f"  [D1] → HOLD.")

        # ── HTF Strategy (LONG + SHORT based on regime) ───────
        if run_htf_long or run_htf_short:
            df_h1 = get_gold_history_h1()
            if not df_h1.empty:
                print(f"\n  [HTF] Checking H1 signals...")
                htf_signals = htf.generate_signals(df_h1)
                htf_latest  = htf_signals.iloc[-1]
                htf_price   = float(df_h1["Close"].iloc[-1])
                atr = float((df_h1["High"]-df_h1["Low"]).rolling(14).mean().iloc[-1])
                sl_pct = atr * 1.5 / htf_price
                tp_pct = atr * 3.0 / htf_price

                print(f"  [HTF] Signal: {'SELL' if htf_latest==-1 else 'BUY' if htf_latest==1 else 'HOLD'}")

                if htf_latest == -1 and run_htf_short and not has_open_position(GOLD_TICKER, "SHORT"):
                    print(f"  [HTF] → SHORT signal in TRENDING_DOWN market. Opening SHORT...")
                    pos = broker.open_position(GOLD_TICKER, "SHORT",
                                               brain.params["position_size"],
                                               sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "price": htf_price, "atr": atr},
                    })
                    print(f"  [HTF] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
                    print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")

                elif htf_latest == 1 and run_htf_long and not has_open_position(GOLD_TICKER, "LONG"):
                    print(f"  [HTF] → LONG signal. Opening LONG...")
                    pos = broker.open_position(GOLD_TICKER, "LONG",
                                               brain.params["position_size"],
                                               sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "price": htf_price},
                    })
                    print(f"  [HTF] → Opened LONG at ${pos.open_fill.price_final:,.2f}")

                elif has_open_position(GOLD_TICKER, "SHORT"):
                    stopped = broker.check_stops()
                    for c in stopped:
                        if c.side == "SHORT":
                            tag = "PROFIT" if c.pnl > 0 else "LOSS"
                            print(f"  [HTF] → SHORT stop hit | PnL: ${c.pnl:+.2f} ({tag})")
                    if not stopped:
                        print(f"  [HTF] → SHORT position open. Monitoring.")
                else:
                    print(f"  [HTF] → HOLD.")

        # ── Episode check ─────────────────────────────────────
        report    = broker.status_report()
        portfolio = report["portfolio_value"]
        ended, reason = brain.check_episode_end(portfolio, START_CAPITAL)
        if ended:
            brain.end_episode(portfolio, START_CAPITAL, reason)

        print(f"\n  Portfolio: ${portfolio:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()

def loop():
    poc_counter = 0
    while True:
        # POC checks every 30 minutes
        time.sleep(60 * 30)
        poc_counter += 1

        # Run POC check every 30 minutes
        regime = get_regime()
        if regime in ["RANGING", "CHOPPY"]:
            print(f"\n[POC Check] {datetime.now().strftime('%H:%M')} — CHOPPY market, running POC...")
            try:
                df_h1 = get_gold_history_h1()
                if not df_h1.empty:
                    from strategies.poc_strategy import POCStrategy
                    poc_s   = POCStrategy()
                    levels  = poc_s.get_levels(df_h1)
                    signals = poc_s.generate_signals(df_h1)
                    latest  = signals.iloc[-1]
                    price   = float(df_h1["Close"].iloc[-1])
                    if levels:
                        print(f"  [POC] POC=${levels['poc']:,.2f} VAH=${levels['vah']:,.2f} VAL=${levels['val']:,.2f}")
                    print(f"  [POC] Signal: {'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")
                    if latest == 1 and not has_open_position(GOLD_TICKER, "LONG"):
                        sl_pct = POC_BUFFER / price
                        tp_pct = abs(levels["vah"] - price) / price if levels else 0.004
                        pos = broker.open_position(GOLD_TICKER, "LONG", 0.02, sl_pct, tp_pct)
                        brain.record_trade({
                            "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                            "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                            "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                            "market_conditions": {"regime": regime, "strategy": "POC"},
                        })
                        print(f"  [POC] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
                    elif latest == -1 and not has_open_position(GOLD_TICKER, "SHORT"):
                        sl_pct = POC_BUFFER / price
                        tp_pct = abs(price - levels["val"]) / price if levels else 0.004
                        pos = broker.open_position(GOLD_TICKER, "SHORT", 0.02, sl_pct, tp_pct)
                        brain.record_trade({
                            "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                            "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                            "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                            "market_conditions": {"regime": regime, "strategy": "POC"},
                        })
                        print(f"  [POC] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
                    else:
                        stopped = broker.check_stops()
                        for c in stopped:
                            tag = "PROFIT" if c.pnl > 0 else "LOSS"
                            print(f"  [POC] → Stop hit | PnL: ${c.pnl:+.2f} ({tag})")
                            brain.record_trade({
                                "trade_id": c.id, "symbol": c.symbol,
                                "side": c.side,
                                "open_price": c.open_fill.price_final,
                                "close_price": c.close_fill.price_final,
                                "quantity": c.quantity, "pnl": c.pnl,
                                "fees": c.open_fill.fee_amt + c.close_fill.fee_amt,
                                "open_time": c.open_time,
                                "close_time": c.close_time,
                                "close_reason": c.close_reason,
                                "duration_hrs": 0,
                                "market_conditions": {"strategy": "POC"},
                            })
                            # Clear open position from DB
                            try:
                                from database import save_memory
                                save_memory("open_positions", {})
                            except Exception:
                                pass
                        if not stopped:
                            print(f"  [POC] → HOLD.")
            except Exception as e:
                print(f"  [POC] Error: {e}")

        # Full strategy check every 4 hours (8 × 30min)
        if poc_counter >= 8:
            poc_counter = 0
            run_once()

if __name__ == "__main__":
    print("\n" + "="*55)
    print("  GOLD AUTO-TRADER v3.0")
    print("  Regime-aware: runs right strategies for market conditions")
    print("  TRENDING_UP   → D1 LONG + HTF LONG (all 3 active)")
    print("  TRENDING_DOWN → HTF SHORT only")
    print("  RANGING/CHOPPY→ No trades")
    print("  UNKNOWN       → All 3 active (safe fallback)")
    print("="*55)
    run_once()
    loop()
