import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.gold_strategies import GoldSMACrossover, GoldTrendFilter
from strategies.htf_strategy import HTFStrategy
from strategies.poc_strategy import POCStrategy
from strategies.london_killzone_strategy import LondonKillzoneStrategy  # ← EDIT 1
from news_guard import safe_to_trade, get_upcoming_high_impact
from brain import BotBrain
from database import init_db, get_all_trades, save_memory, load_memory
import yfinance as yf
import pandas as pd
from datetime import datetime

init_db()
brain  = BotBrain()
strat1 = GoldSMACrossover()
strat2 = GoldTrendFilter()
htf    = HTFStrategy()
london = LondonKillzoneStrategy()  # ← EDIT 2

CHECK_INTERVAL  = 60 * 60 * 4  # 4 hours for trend strategies
POC_INTERVAL    = 60 * 5       # 5 minutes for POC
POC_BUFFER      = 15.0         # $15 stop buffer
POC_SIZE        = 0.02         # 2% position size for POC
GOLD_TICKER     = "GOLD"
START_CAPITAL   = 10000.0


def save_record(c):
    """Save any closed trade to database."""
    try:
        brain.record_trade({
            "trade_id":    c.id,
            "symbol":      c.symbol,
            "side":        c.side,
            "open_price":  c.open_fill.price_final,
            "close_price": c.close_fill.price_final,
            "quantity":    c.quantity,
            "pnl":         c.pnl,
            "fees":        c.open_fill.fee_amt + c.close_fill.fee_amt,
            "open_time":   c.open_time,
            "close_time":  c.close_time,
            "close_reason":c.close_reason,
            "duration_hrs":0,
            "market_conditions": {"strategy": c.close_reason},
        })
        save_memory("open_positions", {})
    except Exception as e:
        print(f"  [Save] Error: {e}")


def get_regime():
    try:
        from regime_detector import detect_regime
        return detect_regime()["regime"]
    except Exception as e:
        print(f"  [Regime] Error: {e}")
        return "UNKNOWN"


def get_daily():
    df = yf.download("GC=F", period="1y", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def get_h1():
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def get_15m():
    df = yf.download("GC=F", period="30d", interval="15m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def has_pos(side=None):
    for p in broker.positions.values():
        if p.symbol == GOLD_TICKER:
            if side is None or p.side == side:
                return True
    return False


def db_has_pos(side=None):
    """Check database for open positions — survives restarts."""
    try:
        db_open = load_memory("open_positions", {})
        if not db_open:
            return False
        if side is None:
            return len(db_open) > 0
        return any(p.get("side") == side for p in db_open.values())
    except Exception:
        return False


def get_open_id(side=None):
    for pid, p in broker.positions.items():
        if p.symbol == GOLD_TICKER:
            if side is None or p.side == side:
                return pid
    return None


def check_and_save_stops():
    """Check stops and save any closed trades to database."""
    stopped = broker.check_stops()
    for c in stopped:
        tag = "PROFIT" if c.pnl > 0 else "LOSS"
        print(f"  → Stop/Target hit | {c.side} | PnL: ${c.pnl:+.2f} ({tag})")
        save_record(c)
    return stopped


def run_poc(regime):
    """Run POC mean reversion check."""
    print(f"\n[POC] {datetime.now().strftime('%H:%M')} — {regime} market")
    try:
        df = get_h1()
        if df.empty:
            return
        poc_s   = POCStrategy()
        levels  = poc_s.get_levels(df)
        signals = poc_s.generate_signals(df)
        latest  = signals.iloc[-1]
        price   = float(df["Close"].iloc[-1])

        if levels:
            print(f"  [POC] POC=${levels['poc']:,.2f} VAH=${levels['vah']:,.2f} VAL=${levels['val']:,.2f}")
        print(f"  [POC] Price=${price:,.2f} Signal={'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")

        # Always check stops first
        stopped = check_and_save_stops()
        if stopped:
            return

        # Check if position already open (in memory or DB)
        long_open  = has_pos("LONG")  or db_has_pos("LONG")
        short_open = has_pos("SHORT") or db_has_pos("SHORT")

        if latest == 1 and not long_open:
            sl_pct = POC_BUFFER / price
            tp_pct = abs(levels["vah"] - price) / price if levels else 0.004
            pos = broker.open_position(GOLD_TICKER, "LONG", POC_SIZE, sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "POC"},
            })
            # Save to DB for persistence
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [POC] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
            print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")

        elif latest == -1 and not short_open:
            sl_pct = POC_BUFFER / price
            tp_pct = abs(price - levels["val"]) / price if levels else 0.004
            pos = broker.open_position(GOLD_TICKER, "SHORT", POC_SIZE, sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "POC"},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [POC] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
            print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
        else:
            print(f"  [POC] → HOLD. No signal or position already open.")

    except Exception as e:
        import traceback
        print(f"  [POC] Error: {e}")
        traceback.print_exc()


def run_london(regime):
    """
    London Killzone: one high-quality trade per day.
    Runs on 15m data. Fires only 07:00-10:30 UTC.
    Locks out for rest of UTC day after first trade.
    Skips if any position already open.
    Respects news guard.
    Runs in ALL regimes — sweeps happen in trending markets too.
    """
    print(f"\n[LONDON] {datetime.now().strftime('%H:%M')} — Killzone check")
    try:
        # News guard check inside London too
        safe, reason = safe_to_trade()
        if not safe:
            print(f"  [LONDON] ⛔ NOT SAFE: {reason}")
            return

        df = get_15m()
        if df.empty:
            return

        signals  = london.generate_signals(df)
        latest   = signals.iloc[-1]
        info     = london.get_setup_info(df)
        price    = float(df["Close"].iloc[-1])

        print(f"  [LONDON] In killzone : {info.get('in_killzone', False)}")
        print(f"  [LONDON] Traded today: {info.get('traded_today', False)}")
        if info.get('asian_high'):
            print(f"  [LONDON] Asian range : ${info['asian_low']:,.2f} – ${info['asian_high']:,.2f}")
        if info.get('poc'):
            print(f"  [LONDON] POC         : ${info['poc']:,.2f}")
        print(f"  [LONDON] Price       : ${price:,.2f}")
        print(f"  [LONDON] Signal      : {'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")

        # Always check stops first
        stopped = check_and_save_stops()
        if stopped:
            return

        # Skip if ANY position is open — prevent conflicting trades
        any_open = has_pos() or db_has_pos()
        if any_open:
            print(f"  [LONDON] → SKIP. Position already open — no conflicting trade.")
            return

        atr    = float((df["High"] - df["Low"]).rolling(14).mean().iloc[-1])
        sl_pct = (atr * 1.5) / price
        tp_pct = (atr * 2.5) / price   # 2.5:1 RR minimum

        if latest == 1:
            pos = broker.open_position(GOLD_TICKER, "LONG", POC_SIZE, sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "LONDON_KILLZONE"},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [LONDON] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
            print(f"             Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")

        elif latest == -1:
            pos = broker.open_position(GOLD_TICKER, "SHORT", POC_SIZE, sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "LONDON_KILLZONE"},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [LONDON] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
            print(f"             Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
        else:
            print(f"  [LONDON] → HOLD. No sweep setup or position open.")

    except Exception as e:
        import traceback
        print(f"  [LONDON] Error: {e}")
        traceback.print_exc()


def run_once():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"\n{'='*55}")
    print(f"[{now}] Gold Auto-Trader v3.0")
    print(f"  Gen: {brain.params['generation']} | Episode: {brain.params['episode']}")

    safe, reason = safe_to_trade()
    if not safe:
        print(f"  ⛔ NOT SAFE: {reason}")
        return

    upcoming = get_upcoming_high_impact()
    for e in upcoming:
        print(f"  ⚠️  Upcoming: {e['title']} at {e['time']}")

    regime = get_regime()
    print(f"\n  [Regime] Current market: {regime}")

    # RANGING/CHOPPY → POC + London Killzone
    if regime in ["RANGING", "CHOPPY"]:
        run_poc(regime)
        run_london(regime)
        report = broker.status_report()
        print(f"\n  Portfolio: ${report['portfolio_value']:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")
        return

    run_d1        = regime in ["TRENDING_UP", "UNKNOWN"]
    run_htf_long  = regime in ["TRENDING_UP", "UNKNOWN"]
    run_htf_short = regime in ["TRENDING_DOWN", "UNKNOWN"]

    print(f"  D1: {'✅' if run_d1 else '❌'} | HTF LONG: {'✅' if run_htf_long else '❌'} | HTF SHORT: {'✅' if run_htf_short else '❌'}")

    try:
        all_trades    = get_all_trades()
        recent_pnls   = [t.get("pnl",0) for t in all_trades[-20:] if t.get("pnl") is not None]
        tick          = feed.get_price(GOLD_TICKER)
        price         = tick["price"]
        position_size = brain.get_position_size(price, recent_pnls)

        # D1 strategies
        if run_d1:
            df_d1 = get_daily()
            if not df_d1.empty:
                sig1 = strat1.generate_signals(df_d1).iloc[-1]
                sig2 = strat2.generate_signals(df_d1).iloc[-1]
                print(f"\n  [D1] Gold: ${price:,.2f}")
                print(f"  [D1] SMA9/EMA30  : {'BUY' if sig1==1 else 'SELL' if sig1==-1 else 'HOLD'}")
                print(f"  [D1] TrendFilter : {'BUY' if sig2==1 else 'SELL' if sig2==-1 else 'HOLD'}")
                combined = 1 if (sig1==1 and sig2==1) else -1 if (sig1==-1 or sig2==-1) else 0

                if combined == 1 and not has_pos("LONG"):
                    pos = broker.open_position(GOLD_TICKER, "LONG", position_size,
                                               brain.params["stop_loss_pct"],
                                               brain.params["take_profit_pct"])
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "price": price},
                    })
                    save_memory("open_positions", {pos.id: {
                        "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                        "open_time": pos.open_time,
                    }})
                    print(f"  [D1] → Opened LONG at ${pos.open_fill.price_final:,.2f}")

                elif combined == -1 and has_pos("LONG"):
                    pid = get_open_id("LONG")
                    closed = broker.close_position(pid, reason="d1_signal")
                    save_record(closed)
                    print(f"  [D1] → Closed LONG | PnL: ${closed.pnl:+.2f}")
                else:
                    stopped = check_and_save_stops()
                    if not stopped:
                        print(f"  [D1] → HOLD.")

        # HTF strategy
        if run_htf_long or run_htf_short:
            df_h1 = get_h1()
            if not df_h1.empty:
                htf_signals = htf.generate_signals(df_h1)
                htf_latest  = htf_signals.iloc[-1]
                htf_price   = float(df_h1["Close"].iloc[-1])
                atr = float((df_h1["High"]-df_h1["Low"]).rolling(14).mean().iloc[-1])
                sl_pct = atr * 1.5 / htf_price
                tp_pct = atr * 3.0 / htf_price
                print(f"\n  [HTF] Signal: {'SELL' if htf_latest==-1 else 'BUY' if htf_latest==1 else 'HOLD'}")

                if htf_latest == -1 and run_htf_short and not has_pos("SHORT"):
                    pos = broker.open_position(GOLD_TICKER, "SHORT",
                                               brain.params["position_size"], sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime},
                    })
                    save_memory("open_positions", {pos.id: {
                        "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                        "open_time": pos.open_time,
                    }})
                    print(f"  [HTF] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")

                elif htf_latest == 1 and run_htf_long and not has_pos("LONG"):
                    pos = broker.open_position(GOLD_TICKER, "LONG",
                                               brain.params["position_size"], sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime},
                    })
                    save_memory("open_positions", {pos.id: {
                        "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                        "open_time": pos.open_time,
                    }})
                    print(f"  [HTF] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
                else:
                    stopped = check_and_save_stops()
                    if not stopped:
                        print(f"  [HTF] → HOLD.")

        report    = broker.status_report()
        portfolio = report["portfolio_value"]
        ended, reason = brain.check_episode_end(portfolio, START_CAPITAL)
        if ended:
            brain.end_episode(portfolio, START_CAPITAL, reason)

        # London runs in ALL regimes — trending days have best sweeps
        run_london(regime)

        print(f"\n  Portfolio: ${portfolio:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()


def loop():
    poc_counter = 0
    while True:
        time.sleep(POC_INTERVAL)
        poc_counter += 1

        regime = get_regime()

        # POC check every 5 minutes in choppy/ranging markets
        if regime in ["RANGING", "CHOPPY"]:
            run_poc(regime)

        # Always check stops every 5 minutes regardless of regime
        else:
            stopped = check_and_save_stops()
            for c in stopped:
                print(f"  → Closed {c.side} | PnL: ${c.pnl:+.2f}")

        # London runs every 5 minutes in ALL regimes
        # (has its own killzone time gate + news guard inside)
        run_london(regime)
        run_poc_5m(regime)

        # Full strategy check every 4 hours (48 × 5min)
        if poc_counter >= 48:
            poc_counter = 0
            run_once()


if __name__ == "__main__":
    print("\n" + "="*55)
    print("  GOLD AUTO-TRADER v4.0 — ALL FIXES APPLIED")
    print("  TRENDING_UP    → D1 LONG + HTF LONG + London")
    print("  TRENDING_DOWN  → HTF SHORT + London")
    print("  RANGING/CHOPPY → POC + London Killzone")
    print("  London: 15m candles, 12:30-16:00 IST, 1 trade/day")
    print("  All trades saved to PostgreSQL")
    print("  Stops checked every 5 minutes")
    print("="*55)
    run_once()
    loop()


# ─────────────────────────────────────────────
#  POC 5min Candle Strategy runner
# ─────────────────────────────────────────────
from strategies.poc_5m_candle_strategy import POC5mCandleStrategy, fetch_5m_data

poc_5m = POC5mCandleStrategy()

def run_poc_5m(regime):
    """Run POC 5min candle crossover check."""
    print(f"\n[POC_5M] {datetime.now().strftime('%H:%M')} — {regime} market")
    try:
        df = fetch_5m_data()
        if df.empty or len(df) < poc_5m.min_periods:
            print(f"  [POC_5M] Not enough data ({len(df)} bars)")
            return

        signal, price, poc = poc_5m.get_current_signal(df)
        sl_pct, tp_pct     = poc_5m.get_sl_tp(df, price)

        print(f"  [POC_5M] Price=${price:,.2f} | POC=${poc:,.2f} | Signal={'BUY' if signal==1 else 'SELL' if signal==-1 else 'HOLD'}")

        # Always check stops first
        stopped = check_and_save_stops()
        if stopped:
            return

        # Skip if position already open
        any_open = has_pos() or db_has_pos()
        if any_open:
            print(f"  [POC_5M] → SKIP. Position already open.")
            return

        # News guard
        safe, reason = safe_to_trade()
        if not safe:
            print(f"  [POC_5M] ⛔ {reason}")
            return

        if signal == 1:
            pos = broker.open_position(GOLD_TICKER, "LONG", POSITION_SIZE, sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "POC_5M", "poc": poc},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "POC_5M",
            }})
            print(f"  [POC_5M] → LONG at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")

        elif signal == -1:
            pos = broker.open_position(GOLD_TICKER, "SHORT", POSITION_SIZE, sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "POC_5M", "poc": poc},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "POC_5M",
            }})
            print(f"  [POC_5M] → SHORT at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
        else:
            print(f"  [POC_5M] → HOLD.")

    except Exception as e:
        import traceback
        print(f"  [POC_5M] Error: {e}")
        traceback.print_exc()
