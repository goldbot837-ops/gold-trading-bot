"""
Walk-forward backtester for the live 37-strategy institutional library
(strategies/strategy_library.py).

Unlike backtest/backtester.py (an old crypto/gold prototype tester that
imports modules which no longer exist in this codebase), this one calls
each strategy's REAL get_signal(df_1h, df_5m, df_4h, df_daily) exactly as
the live Orchestrator/SMC_AGENT does, bar-by-bar over real historical
gold data, with no lookahead and no synthetic-data fallback — if real
data can't be fetched, it reports that honestly instead of faking a
result.

Data reality (Yahoo Finance limits, not a choice made here): 5-minute
bars are only available for ~60 days back. That caps every strategy's
backtest window at ~60 days regardless of how much 1H/4H/daily history
is pulled, because every strategy's signal function requires df_5m.
That's still hundreds to low-thousands of real bars — a fast, honest
first pass — but small trade counts for infrequent strategies should be
read as directional, not statistically conclusive. Sample size is
reported alongside every result for exactly that reason.

A second, hidden issue this backtester had to work around: many
strategies gate entries on datetime.now(timezone.utc) directly (London
Killzone hours, COMEX open, Silver Bullet, etc.) rather than on the bar
being evaluated. That's correct for live trading but would silently
break a walk-forward replay — every bar would be judged against
wall-clock "now" instead of the bar's own historical time. This module
freezes datetime.now() to each simulated bar's timestamp while that
bar is evaluated (see _frozen_time below) so session-gated strategies
get tested against the session they actually occurred in.
"""
import os
import sys
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import TAKER_FEE_PCT, SLIPPAGE_PCT

RISK_PCT          = 0.01     # 1% of capital risked per trade, same convention as backtest_new.py
STARTING_CAPITAL  = 10000.0
ROLLING_5M_BARS   = 300      # trailing window fed to get_signal() — plenty for every strategy's own lookback
ROLLING_1H_BARS   = 250
ROLLING_4H_BARS   = 250
ROLLING_DAILY_BARS = 400

MIN_TRADES_FOR_VERDICT = 10   # below this, we report the numbers but refuse to call PASS/FAIL


# ── Real historical data (no synthetic fallback — honesty over completeness) ──

def fetch_backtest_data():
    """
    Pulls the deepest real history Yahoo Finance will give us for each
    timeframe GC=F needs. Returns (df_5m, df_1h, df_4h, df_daily, notes).
    Any timeframe that fails to fetch comes back as an empty DataFrame,
    and a note explaining why is added to `notes` — callers must check
    for empty frames rather than assume success.
    """
    import yfinance as yf
    notes = []

    def _dl(period, interval):
        try:
            df = yf.download("GC=F", period=period, interval=interval,
                              auto_adjust=True, progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.dropna()
            # Yahoo returns tz-aware (America/New_York) index for intraday
            # bars but tz-naive for daily bars — normalize everything to
            # tz-naive UTC so slicing/comparisons across timeframes work.
            if df.index.tz is not None:
                df.index = df.index.tz_convert("UTC").tz_localize(None)
            return df
        except Exception as e:
            notes.append(f"{interval} fetch failed: {e}")
            return pd.DataFrame()

    df_5m    = _dl("60d", "5m")     # Yahoo's real ceiling for 5-minute bars
    df_1h    = _dl("730d", "1h")    # Yahoo's real ceiling for hourly bars
    df_daily = _dl("8y", "1d")

    df_4h = pd.DataFrame()
    if not df_1h.empty:
        try:
            df_4h = df_1h.resample("4h").agg({
                "Open": "first", "High": "max", "Low": "min",
                "Close": "last", "Volume": "sum",
            }).dropna()
        except Exception as e:
            notes.append(f"4h resample failed: {e}")

    if df_5m.empty:
        notes.append("No 5-minute data — every strategy in the library requires df_5m, so backtesting cannot proceed without it.")

    return df_5m, df_1h, df_4h, df_daily, notes


@contextmanager
def _frozen_time(as_of: pd.Timestamp):
    """
    Makes datetime.now(timezone.utc) return `as_of` for the duration of
    the block, inside every module a strategy might call datetime.now()
    from. Restores the real datetime class on exit even if the strategy
    raises.
    """
    fixed = as_of.to_pydatetime()
    if fixed.tzinfo is None:
        fixed = fixed.replace(tzinfo=timezone.utc)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz else fixed

    import strategies.strategy_library as _lib
    targets = [_lib]
    try:
        import strategies.smc_agent as _smc
        targets.append(_smc)
    except Exception:
        pass

    originals = {}
    for mod in targets:
        if hasattr(mod, "datetime"):
            originals[mod] = mod.datetime
            mod.datetime = _FrozenDatetime
    try:
        yield
    finally:
        for mod, orig in originals.items():
            mod.datetime = orig


# ── Trade bookkeeping ──────────────────────────────────────────────

@dataclass
class BTTrade:
    direction: str
    entry_time: str
    entry_price: float
    sl: float
    tp: float
    exit_time: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    pnl: Optional[float] = None


@dataclass
class LibraryBacktestResult:
    strategy_name: str
    bars_evaluated: int
    date_range: str
    n_trades: int
    total_return_pct: float
    sharpe: float
    max_drawdown_pct: float
    win_rate: float
    profit_factor: float
    avg_win: float
    avg_loss: float
    total_fees: float
    verdict: str          # "PASS" / "FAIL" / "INSUFFICIENT_SAMPLE"
    trades: list = field(default_factory=list)

    def summary(self) -> str:
        lines = [
            f"  {self.strategy_name}",
            f"    Window        : {self.date_range}  ({self.bars_evaluated} 5m bars)",
            f"    Trades        : {self.n_trades}",
            f"    Total return  : {self.total_return_pct:+.2f}%",
            f"    Sharpe        : {self.sharpe:.2f}",
            f"    Max drawdown  : {self.max_drawdown_pct:.2f}%",
            f"    Win rate      : {self.win_rate*100:.1f}%",
            f"    Profit factor : {self.profit_factor:.2f}",
            f"    Avg win/loss  : ${self.avg_win:.2f} / ${self.avg_loss:.2f}",
            f"    Verdict       : {self.verdict}",
        ]
        return "\n".join(lines)


def _slice_up_to(df: pd.DataFrame, t: pd.Timestamp, n_bars: int) -> pd.DataFrame:
    idx = df.index.searchsorted(t, side="right")
    start = max(0, idx - n_bars)
    return df.iloc[start:idx]


def backtest_strategy(strategy, df_5m, df_1h, df_4h, df_daily) -> Optional[LibraryBacktestResult]:
    if df_5m.empty or len(df_5m) < 60:
        return None

    capital = STARTING_CAPITAL
    equity_curve = [capital]
    open_trade: Optional[BTTrade] = None
    trades: list[BTTrade] = []
    total_fees = 0.0

    warmup = 60
    for i in range(warmup, len(df_5m)):
        t = df_5m.index[i]
        bar = df_5m.iloc[i]
        high, low = float(bar["High"]), float(bar["Low"])

        # 1) manage any open trade against this bar's real range first
        if open_trade is not None:
            hit_sl = (low <= open_trade.sl) if open_trade.direction == "LONG" else (high >= open_trade.sl)
            hit_tp = (high >= open_trade.tp) if open_trade.direction == "LONG" else (low <= open_trade.tp)
            exit_price = None
            reason = None
            if hit_sl and hit_tp:
                # both touched in the same bar — conservative assumption: stop hit first
                exit_price, reason = open_trade.sl, "SL"
            elif hit_sl:
                exit_price, reason = open_trade.sl, "SL"
            elif hit_tp:
                exit_price, reason = open_trade.tp, "TP"

            if exit_price is not None:
                sign = 1 if open_trade.direction == "LONG" else -1
                risk_amount = capital * RISK_PCT
                units = risk_amount / max(abs(open_trade.entry_price - open_trade.sl), 1e-9)
                exit_px_slipped = exit_price * (1 - SLIPPAGE_PCT * sign)
                gross = units * (exit_px_slipped - open_trade.entry_price) * sign
                fee = abs(units * exit_px_slipped) * TAKER_FEE_PCT
                pnl = gross - fee
                capital += pnl
                total_fees += fee
                open_trade.exit_time = str(t)
                open_trade.exit_price = exit_px_slipped
                open_trade.exit_reason = reason
                open_trade.pnl = pnl
                trades.append(open_trade)
                open_trade = None

        equity_curve.append(capital)

        # 2) only look for a new entry when flat
        if open_trade is None:
            df_5m_win = _slice_up_to(df_5m, t, ROLLING_5M_BARS)
            df_1h_win = _slice_up_to(df_1h, t, ROLLING_1H_BARS) if not df_1h.empty else pd.DataFrame()
            df_4h_win = _slice_up_to(df_4h, t, ROLLING_4H_BARS) if not df_4h.empty else pd.DataFrame()
            df_daily_win = _slice_up_to(df_daily, t, ROLLING_DAILY_BARS) if not df_daily.empty else pd.DataFrame()

            try:
                with _frozen_time(t):
                    sig = strategy.get_signal(df_1h_win, df_5m_win, df_4h_win, df_daily_win)
            except Exception:
                sig = {"signal": "NONE"}

            if sig.get("signal") in ("LONG", "SHORT") and sig.get("sl") and sig.get("tp"):
                entry_price = float(sig.get("entry", bar["Close"]))
                sign = 1 if sig["signal"] == "LONG" else -1
                entry_slipped = entry_price * (1 + SLIPPAGE_PCT * sign)
                risk_amount = capital * RISK_PCT
                units = risk_amount / max(abs(entry_slipped - float(sig["sl"])), 1e-9)
                fee = abs(units * entry_slipped) * TAKER_FEE_PCT
                total_fees += fee
                open_trade = BTTrade(
                    direction=sig["signal"], entry_time=str(t),
                    entry_price=entry_slipped, sl=float(sig["sl"]), tp=float(sig["tp"]),
                )

    pv = np.array(equity_curve)
    rets = np.diff(pv) / pv[:-1]
    rets = rets[np.isfinite(rets)]
    total_return_pct = (pv[-1] - STARTING_CAPITAL) / STARTING_CAPITAL * 100
    sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(len(rets))) if len(rets) > 1 and np.std(rets) > 0 else 0.0
    peak = np.maximum.accumulate(pv)
    max_dd_pct = float(np.max((peak - pv) / peak)) * 100 if len(pv) else 0.0

    wins = [tr.pnl for tr in trades if tr.pnl and tr.pnl > 0]
    losses = [tr.pnl for tr in trades if tr.pnl and tr.pnl <= 0]
    win_rate = len(wins) / len(trades) if trades else 0.0
    gross_win = sum(wins) if wins else 0.0
    gross_loss = abs(sum(losses)) if losses else 0.0
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)

    if len(trades) < MIN_TRADES_FOR_VERDICT:
        verdict = "INSUFFICIENT_SAMPLE"
    elif total_return_pct > 0 and sharpe > 0.5 and max_dd_pct < 30:
        verdict = "PASS"
    else:
        verdict = "FAIL"

    return LibraryBacktestResult(
        strategy_name=strategy.name,
        bars_evaluated=len(df_5m) - warmup,
        date_range=f"{df_5m.index[warmup]} → {df_5m.index[-1]}",
        n_trades=len(trades),
        total_return_pct=total_return_pct,
        sharpe=sharpe,
        max_drawdown_pct=max_dd_pct,
        win_rate=win_rate,
        profit_factor=profit_factor,
        avg_win=float(np.mean(wins)) if wins else 0.0,
        avg_loss=float(np.mean(losses)) if losses else 0.0,
        total_fees=total_fees,
        verdict=verdict,
        trades=[vars(tr) for tr in trades],
    )


def run_all(strategy_names=None, save_json_path=None):
    from strategies.strategy_library import ALL_STRATEGIES, STRATEGY_MAP

    df_5m, df_1h, df_4h, df_daily, notes = fetch_backtest_data()
    for n in notes:
        print(f"  [Backtest] NOTE: {n}")
    if df_5m.empty:
        print("  [Backtest] Aborting — no real 5-minute data available.")
        return []

    strategies = ALL_STRATEGIES if not strategy_names else [STRATEGY_MAP[n] for n in strategy_names if n in STRATEGY_MAP]

    results = []
    for strat in strategies:
        print(f"\n  Backtesting {strat.name}...")
        try:
            res = backtest_strategy(strat, df_5m, df_1h, df_4h, df_daily)
        except Exception as e:
            print(f"    ERROR: {e}")
            continue
        if res is None:
            print("    Skipped — not enough data.")
            continue
        print(res.summary())
        results.append(res)

    passed = [r for r in results if r.verdict == "PASS"]
    failed = [r for r in results if r.verdict == "FAIL"]
    insufficient = [r for r in results if r.verdict == "INSUFFICIENT_SAMPLE"]

    print("\n" + "=" * 60)
    print("  SUMMARY")
    print("=" * 60)
    print(f"  PASS: {len(passed)}  |  FAIL: {len(failed)}  |  INSUFFICIENT_SAMPLE (<{MIN_TRADES_FOR_VERDICT} trades): {len(insufficient)}")
    if passed:
        print("\n  Passing strategies:")
        for r in sorted(passed, key=lambda r: -r.sharpe):
            print(f"    {r.strategy_name}: return={r.total_return_pct:+.1f}% sharpe={r.sharpe:.2f} trades={r.n_trades}")

    if save_json_path:
        with open(save_json_path, "w") as f:
            json.dump([vars(r) for r in results], f, indent=2, default=str)
        print(f"\n  Full results saved to {save_json_path}")

    return results
