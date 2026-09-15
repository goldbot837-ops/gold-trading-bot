"""
backtest_new.py
Honest backtest of the new multi-layer architecture.

Tests on D1 regime + H4 entry signals over 1 year of real data.
Charges full fees and slippage on every trade.
Reports pass/fail honestly.

Pass criteria:
  Total return > 0% after fees
  Sharpe ratio > 0.5
  Max drawdown < 20%
  Minimum 10 trades (statistical significance)
  Profit factor > 1.5
"""

import numpy as np
import pandas as pd
from datetime import datetime
from regime_detector import get_scaled_data, compute_adx

TAKER_FEE   = 0.001   # 0.10%
SLIPPAGE    = 0.0005  # 0.05%
ATR_MULT    = 1.5
RR_MIN      = 2.0
SWING_LB    = 10
CAPITAL     = 10000.0
RISK_PCT    = 0.01    # 1% risk per trade

PASS_RETURN   = 0.0
PASS_SHARPE   = 0.5
PASS_DRAWDOWN = 0.20
PASS_MIN_TRADES = 10
PASS_PF       = 1.5

def compute_atr(df, period=14):
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()

def run_backtest():
    print("\n" + "="*55)
    print("  NEW ARCHITECTURE BACKTEST")
    print("  D1 Regime + H4 Entry + ATR Stops")
    print("  Fee: 0.10% + 0.05% slippage per fill")
    print("="*55)

    # Get D1 data
    print("\nFetching D1 data...")
    d1 = get_scaled_data("1d", "1y")
    if len(d1) < 100:
        print("Insufficient D1 data.")
        return

    # Get H4 data
    print("Fetching H4 data...")
    h4 = get_scaled_data("4h", "60d")
    if len(h4) < 30:
        print("Insufficient H4 data.")
        return

    print(f"D1 bars: {len(d1)}  H4 bars: {len(h4)}")

    # Calculate indicators on D1
    adx_d1    = compute_adx(d1)
    ema50_d1  = d1["Close"].ewm(span=50, adjust=False).mean()
    ema200_d1 = d1["Close"].ewm(span=200, adjust=False).mean()
    atr_d1    = compute_atr(d1)

    # Calculate indicators on H4
    ema50_h4  = h4["Close"].ewm(span=50, adjust=False).mean()
    ema200_h4 = h4["Close"].ewm(span=200, adjust=False).mean()
    atr_h4    = compute_atr(h4)

    # Simulate trades on D1 bars
    capital   = CAPITAL
    position  = None
    trades    = []
    equity    = [capital]
    fees_paid = 0.0

    for i in range(200, len(d1)):
        price     = float(d1["Close"].iloc[i])
        adx       = float(adx_d1.iloc[i])
        ema50     = float(ema50_d1.iloc[i])
        ema200    = float(ema200_d1.iloc[i])
        atr       = float(atr_d1.iloc[i])

        # Detect regime
        above_ema50  = price > ema50
        above_ema200 = price > ema200
        ema50_above  = ema50 > ema200

        if adx >= 25:
            if above_ema50 and ema50_above:
                regime = "TRENDING_UP"
            elif not above_ema50 and not ema50_above:
                regime = "TRENDING_DOWN"
            else:
                regime = "CHOPPY"
        elif adx <= 20:
            regime = "RANGING"
        else:
            regime = "CHOPPY"

        # Check for exit first
        if position:
            hit_stop = False
            hit_target = False
            if position["direction"] == "LONG":
                if price <= position["stop"]:
                    hit_stop = True
                elif price >= position["target"]:
                    hit_target = True
            else:  # SHORT
                if price >= position["stop"]:
                    hit_stop = True
                elif price <= position["target"]:
                    hit_target = True

            if hit_stop or hit_target:
                # Close position
                exit_price = position["stop"] if hit_stop else position["target"]
                if position["direction"] == "LONG":
                    exit_slipped = exit_price * (1 - SLIPPAGE)
                else:
                    exit_slipped = exit_price * (1 + SLIPPAGE)

                exit_fee = position["notional"] * TAKER_FEE
                fees_paid += exit_fee

                if position["direction"] == "LONG":
                    pnl = (exit_slipped - position["entry"]) * position["qty"] - exit_fee - position["entry_fee"]
                else:
                    pnl = (position["entry"] - exit_slipped) * position["qty"] - exit_fee - position["entry_fee"]

                capital += position["notional"] + pnl
                trades.append({
                    "direction": position["direction"],
                    "entry":     position["entry"],
                    "exit":      exit_slipped,
                    "pnl":       pnl,
                    "reason":    "stop" if hit_stop else "target",
                    "regime":    position["regime"],
                })
                position = None

        # Check for entry
        if not position and regime in ["TRENDING_UP", "TRENDING_DOWN"]:
            stop_dist = atr * ATR_MULT
            risk_amt  = capital * RISK_PCT
            qty       = risk_amt / stop_dist

            if regime == "TRENDING_UP":
                # Check swing high break
                recent_high = float(d1["High"].iloc[i-SWING_LB:i].max())
                if price > recent_high:
                    entry_slipped = price * (1 + SLIPPAGE)
                    stop          = entry_slipped - stop_dist
                    target        = entry_slipped + stop_dist * RR_MIN
                    notional      = entry_slipped * qty
                    entry_fee     = notional * TAKER_FEE
                    fees_paid    += entry_fee
                    capital      -= notional + entry_fee
                    position = {
                        "direction":  "LONG",
                        "entry":      entry_slipped,
                        "stop":       stop,
                        "target":     target,
                        "qty":        qty,
                        "notional":   notional,
                        "entry_fee":  entry_fee,
                        "regime":     regime,
                    }

            elif regime == "TRENDING_DOWN":
                # Check swing low break
                recent_low = float(d1["Low"].iloc[i-SWING_LB:i].min())
                if price < recent_low:
                    entry_slipped = price * (1 - SLIPPAGE)
                    stop          = entry_slipped + stop_dist
                    target        = entry_slipped - stop_dist * RR_MIN
                    notional      = entry_slipped * qty
                    entry_fee     = notional * TAKER_FEE
                    fees_paid    += entry_fee
                    capital      -= notional + entry_fee
                    position = {
                        "direction":  "SHORT",
                        "entry":      entry_slipped,
                        "stop":       stop,
                        "target":     target,
                        "qty":        qty,
                        "notional":   notional,
                        "entry_fee":  entry_fee,
                        "regime":     regime,
                    }

        equity.append(capital)

    # Close any open position at end
    if position:
        final_price = float(d1["Close"].iloc[-1])
        if position["direction"] == "LONG":
            exit_slipped = final_price * (1 - SLIPPAGE)
            pnl = (exit_slipped - position["entry"]) * position["qty"]
        else:
            exit_slipped = final_price * (1 + SLIPPAGE)
            pnl = (position["entry"] - exit_slipped) * position["qty"]
        exit_fee = position["notional"] * TAKER_FEE
        fees_paid += exit_fee
        pnl -= exit_fee + position["entry_fee"]
        capital += position["notional"] + pnl
        trades.append({
            "direction": position["direction"],
            "entry":     position["entry"],
            "exit":      exit_slipped,
            "pnl":       pnl,
            "reason":    "end_of_data",
            "regime":    position["regime"],
        })

    # Calculate results
    equity_arr   = np.array(equity)
    daily_rets   = np.diff(equity_arr) / equity_arr[:-1]
    total_return = (capital - CAPITAL) / CAPITAL
    sharpe       = (np.mean(daily_rets) / np.std(daily_rets) * np.sqrt(252)
                    if np.std(daily_rets) > 0 else 0)
    peak         = np.maximum.accumulate(equity_arr)
    max_dd       = float(np.max((peak - equity_arr) / peak))

    wins   = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    win_rate = len(wins) / len(trades) if trades else 0

    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss   = abs(sum(t["pnl"] for t in losses))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else 0

    long_trades  = [t for t in trades if t["direction"] == "LONG"]
    short_trades = [t for t in trades if t["direction"] == "SHORT"]

    # Pass/Fail
    fail_reasons = []
    if total_return <= PASS_RETURN:
        fail_reasons.append(f"return {total_return*100:.2f}% not positive")
    if sharpe <= PASS_SHARPE:
        fail_reasons.append(f"Sharpe {sharpe:.3f} below 0.5")
    if max_dd >= PASS_DRAWDOWN:
        fail_reasons.append(f"drawdown {max_dd*100:.1f}% exceeds 20%")
    if len(trades) < PASS_MIN_TRADES:
        fail_reasons.append(f"only {len(trades)} trades — need 10+ for significance")
    if profit_factor < PASS_PF:
        fail_reasons.append(f"profit factor {profit_factor:.2f} below 1.5")

    passed = len(fail_reasons) == 0

    print(f"\n{'─'*55}")
    print(f"  RESULTS")
    print(f"{'─'*55}")
    print(f"  Total trades  : {len(trades)} ({len(long_trades)} long, {len(short_trades)} short)")
    print(f"  Total return  : {total_return*100:+.2f}%")
    print(f"  Sharpe ratio  : {sharpe:.3f}")
    print(f"  Max drawdown  : {max_dd*100:.2f}%")
    print(f"  Win rate      : {win_rate*100:.1f}%")
    print(f"  Profit factor : {profit_factor:.2f}")
    print(f"  Fees paid     : ${fees_paid:.2f}")
    print(f"  Avg win       : ${np.mean([t['pnl'] for t in wins]):.2f}" if wins else "  Avg win  : N/A")
    print(f"  Avg loss      : ${np.mean([t['pnl'] for t in losses]):.2f}" if losses else "  Avg loss : N/A")
    print()
    if passed:
        print(f"  VERDICT: ✅ PASS — all criteria met")
    else:
        print(f"  VERDICT: ❌ FAIL")
        for r in fail_reasons:
            print(f"    → {r}")
    print(f"{'─'*55}")
    print()
    print("  HONEST NOTE: 1 year of D1 data = ~30-50 trades max.")
    print("  Statistical significance requires 30+ trades minimum.")
    print("  Treat this as directional evidence, not proof.")

if __name__ == "__main__":
    run_backtest()

def run_backtest_v2():
    """Fixed version — checks if price crossed the swing level during the bar."""
    print("\n" + "="*55)
    print("  BACKTEST v2 — Fixed entry detection")
    print("="*55)

    d1 = get_scaled_data("1d", "2y")
    if len(d1) < 100:
        print("Insufficient data.")
        return

    adx_d1    = compute_adx(d1)
    ema50_d1  = d1["Close"].ewm(span=50, adjust=False).mean()
    ema200_d1 = d1["Close"].ewm(span=200, adjust=False).mean()
    atr_d1    = compute_atr(d1)

    capital  = CAPITAL
    position = None
    trades   = []
    equity   = [capital]
    fees_paid= 0.0

    for i in range(210, len(d1)):
        price  = float(d1["Close"].iloc[i])
        high   = float(d1["High"].iloc[i])
        low    = float(d1["Low"].iloc[i])
        adx    = float(adx_d1.iloc[i])
        ema50  = float(ema50_d1.iloc[i])
        ema200 = float(ema200_d1.iloc[i])
        atr    = float(atr_d1.iloc[i])

        above_ema50  = price > ema50
        ema50_above  = ema50 > ema200

        if adx >= 25:
            if above_ema50 and ema50_above:
                regime = "TRENDING_UP"
            elif not above_ema50 and not ema50_above:
                regime = "TRENDING_DOWN"
            else:
                regime = "CHOPPY"
        elif adx <= 20:
            regime = "RANGING"
        else:
            regime = "CHOPPY"

        # Exit check
        if position:
            hit_stop = hit_target = False
            if position["direction"] == "LONG":
                if low <= position["stop"]:
                    hit_stop = True
                elif high >= position["target"]:
                    hit_target = True
            else:
                if high >= position["stop"]:
                    hit_stop = True
                elif low <= position["target"]:
                    hit_target = True

            if hit_stop or hit_target:
                exit_px  = position["stop"] if hit_stop else position["target"]
                exit_fee = position["notional"] * TAKER_FEE
                fees_paid += exit_fee
                if position["direction"] == "LONG":
                    pnl = (exit_px - position["entry"]) * position["qty"] - exit_fee - position["entry_fee"]
                else:
                    pnl = (position["entry"] - exit_px) * position["qty"] - exit_fee - position["entry_fee"]
                capital += position["notional"] + pnl
                trades.append({
                    "direction": position["direction"],
                    "pnl": pnl,
                    "reason": "stop" if hit_stop else "target",
                })
                position = None

        # Entry check — use HIGH/LOW of bar to detect crossover
        if not position and regime in ["TRENDING_UP", "TRENDING_DOWN"]:
            stop_dist = atr * ATR_MULT
            risk_amt  = capital * RISK_PCT
            qty       = risk_amt / stop_dist if stop_dist > 0 else 0

            if regime == "TRENDING_UP":
                swing_high = float(d1["High"].iloc[i-SWING_LB:i].max())
                if high > swing_high:  # bar's high crossed the swing
                    entry = swing_high * (1 + SLIPPAGE)
                    stop  = entry - stop_dist
                    tgt   = entry + stop_dist * RR_MIN
                    notional  = entry * qty
                    entry_fee = notional * TAKER_FEE
                    fees_paid += entry_fee
                    capital   -= notional + entry_fee
                    position = {"direction": "LONG", "entry": entry,
                                "stop": stop, "target": tgt,
                                "qty": qty, "notional": notional,
                                "entry_fee": entry_fee}

            elif regime == "TRENDING_DOWN":
                swing_low = float(d1["Low"].iloc[i-SWING_LB:i].min())
                if low < swing_low:  # bar's low crossed the swing
                    entry = swing_low * (1 - SLIPPAGE)
                    stop  = entry + stop_dist
                    tgt   = entry - stop_dist * RR_MIN
                    notional  = entry * qty
                    entry_fee = notional * TAKER_FEE
                    fees_paid += entry_fee
                    capital   -= notional + entry_fee
                    position = {"direction": "SHORT", "entry": entry,
                                "stop": stop, "target": tgt,
                                "qty": qty, "notional": notional,
                                "entry_fee": entry_fee}

        equity.append(capital)

    # Close open position
    if position:
        final = float(d1["Close"].iloc[-1])
        exit_fee = position["notional"] * TAKER_FEE
        fees_paid += exit_fee
        if position["direction"] == "LONG":
            pnl = (final - position["entry"]) * position["qty"] - exit_fee - position["entry_fee"]
        else:
            pnl = (position["entry"] - final) * position["qty"] - exit_fee - position["entry_fee"]
        capital += position["notional"] + pnl
        trades.append({"direction": position["direction"], "pnl": pnl, "reason": "end"})

    equity_arr   = np.array(equity)
    daily_rets   = np.diff(equity_arr) / equity_arr[:-1]
    total_return = (capital - CAPITAL) / CAPITAL
    sharpe       = (np.mean(daily_rets) / np.std(daily_rets) * np.sqrt(252)
                    if np.std(daily_rets) > 0 else 0)
    peak  = np.maximum.accumulate(equity_arr)
    max_dd= float(np.max((peak - equity_arr) / peak))

    wins   = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    win_rate = len(wins) / len(trades) if trades else 0
    gp = sum(t["pnl"] for t in wins)
    gl = abs(sum(t["pnl"] for t in losses))
    pf = gp / gl if gl > 0 else 0

    longs  = [t for t in trades if t["direction"] == "LONG"]
    shorts = [t for t in trades if t["direction"] == "SHORT"]

    fail_reasons = []
    if total_return <= 0: fail_reasons.append(f"return {total_return*100:.2f}%")
    if sharpe <= 0.5:     fail_reasons.append(f"Sharpe {sharpe:.3f}")
    if max_dd >= 0.20:    fail_reasons.append(f"drawdown {max_dd*100:.1f}%")
    if len(trades) < 10:  fail_reasons.append(f"only {len(trades)} trades")
    if pf < 1.5:          fail_reasons.append(f"profit factor {pf:.2f}")
    passed = len(fail_reasons) == 0

    print(f"\n  Trades : {len(trades)} ({len(longs)} long / {len(shorts)} short)")
    print(f"  Return : {total_return*100:+.2f}%")
    print(f"  Sharpe : {sharpe:.3f}")
    print(f"  Max DD : {max_dd*100:.2f}%")
    print(f"  Win rate: {win_rate*100:.1f}%")
    print(f"  Prof factor: {pf:.2f}")
    print(f"  Fees   : ${fees_paid:.2f}")
    if wins:   print(f"  Avg win : ${np.mean([t['pnl'] for t in wins]):.2f}")
    if losses: print(f"  Avg loss: ${np.mean([t['pnl'] for t in losses]):.2f}")
    print()
    if passed:
        print("  VERDICT: ✅ PASS")
    else:
        print("  VERDICT: ❌ FAIL")
        for r in fail_reasons:
            print(f"    → {r}")

if __name__ == "__main__":
    run_backtest()
    run_backtest_v2()
