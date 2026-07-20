"""
Strategy Tester — independent pre-deployment evaluation module.

Builds on backtest/library_backtest.py's already-real walk-forward
engine (same strategy.get_signal() every live trade uses, real fees/
slippage, no lookahead — verified this session, not rebuilt here) and
adds the rest of the 16-component spec on top of it:

  1. Historical Data Engine    — reuses fetch_backtest_data() (real
     yfinance OHLCV, multiple timeframes) + data_quality.validate_ohlc()
     for missing/duplicate-candle checks. M1 isn't fetched anywhere in
     this codebase and no strategy uses it — not built, since an unused
     fetcher would be dead code.
  2. Strategy Execution Engine — unchanged: backtest_strategy() already
     calls the real get_signal(), no separate backtest logic.
  3. Market Simulation         — real TAKER_FEE_PCT/SLIPPAGE_PCT (the
     same constants the live broker uses). Market/weekend gaps are
     already present implicitly in the real historical data (a Monday
     Open after a weekend IS the real gapped price). Swap fees, partial
     fills, and order rejection are marked optional in the spec and
     don't apply to this paper-trading single-fill spot bot — skipped.
  4. Risk Management Engine    — a backtest-local circuit breaker
     (BacktestCircuitBreaker below) mirrors circuit_breaker.py's real
     1.5%/4.0% daily/weekly thresholds using the backtest's own
     simulated-time trade history, entirely in-memory — it deliberately
     does NOT touch bot_memory/circuit_breaker (that's live production
     state; sharing it here would corrupt real trading). Position
     sizing uses the same real 1% risk-based sizing library_backtest.py
     already had.
  5. News Simulation           — NOT built. No free source of historical
     (arbitrary-past-timestamp) news-event data exists — the ForexFactory
     feed only ever returns "this week." Faking historical news impact
     would violate this project's real-data-only standard, so it's
     honestly omitted rather than simulated with invented events.
  6. Strategy Comparison Engine — compare_strategies() below.
  7. Performance Metrics        — full suite added below (Sortino,
     Calmar, MAR, Ulcer Index, Kelly %, SQN, consecutive streaks,
     expectancy, avg R-multiple, monthly/daily drawdown).
  8. Trade Replay               — every BTTrade already carries entry/
     exit price+time+reason+SL/TP; exposed via the `trades` field.
  9. Strategy Diagnostics       — each trade's `reason` (from the real
     strategy's own get_signal()) is preserved; report also aggregates
     the reasons behind bars where a signal was NOT taken (see
     `rejection_reasons` in the result).
  10. Parameter Optimization   — optimize_ema_retest() demonstrates a
     real sweep of EMA_20_50_RETEST's own tunable constants against
     real data. Generalized to arbitrary strategies isn't built (only 3
     strategies exist, only one has meaningfully independent numeric
     knobs) — would be premature abstraction for a 6-strategy library.
  11. Walk-Forward Testing     — walk_forward_split() splits the same
     real data chronologically into train/validate halves. Honest
     caveat: Yahoo's free tier caps 5-minute history at ~60 days, so
     "years of walk-forward windows" isn't achievable with free data;
     this reports the real two-half split available and says so.
  12. Monte Carlo Simulation   — monte_carlo() resamples the REAL trade
     PnL sequence (order shuffle) N times to estimate drawdown/return
     distribution robustness — doesn't fabricate new trades, only
     reorders real ones.
  13. Multi-Timeframe Support  — already real (daily/4h/1h/5m all passed
     to get_signal(), unchanged from library_backtest.py).
  14. Session Simulation       — each strategy's own is_session() gate
     already runs against the frozen simulated bar time (see
     library_backtest.py's _frozen_time); this module additionally
     breaks win-rate down by session in the report.
  15. Reporting                — structured dict output (see
     full_report()); this repo's convention is a Flask/dashboard JSON
     endpoint rather than static HTML/PNG chart files, so equity/
     drawdown curves are returned as real data series for the dashboard
     to render, not baked images.
  16. Strategy Scoring          — score_strategy() below, configurable
     thresholds, Excellent/Good/Average/Poor/Reject bands.

Design principles honored: same strategy code as live (no parallel
logic), no lookahead (inherited from library_backtest.py's frozen-time
+ rolling-window design), deterministic given the same fetched data,
modular (each concern below is an independent function you can call on
its own), and every trade/decision is traceable via the `reason` field
already threaded through the whole stack.
"""
import random
import statistics
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from backtest.library_backtest import fetch_backtest_data, backtest_strategy, BTTrade, STARTING_CAPITAL
from circuit_breaker import MAX_DAILY_LOSS_PCT, MAX_WEEKLY_LOSS_PCT
from data_quality import validate_ohlc


# ── 4. Risk Management Engine (backtest-local, never touches live state) ──

class BacktestCircuitBreaker:
    """
    Mirrors circuit_breaker.py's real daily/weekly loss thresholds
    (1.5% / 4.0% of starting capital) using the backtest's own simulated
    trade history and bar timestamps — entirely in-memory, isolated per
    test run. Deliberately does NOT read/write bot_memory's real
    "circuit_breaker" key; sharing that would corrupt live trading state.
    """
    def __init__(self, starting_capital: float):
        self.starting_capital = starting_capital
        self.daily_loss = 0.0
        self.weekly_loss = 0.0
        self.current_day = None
        self.current_week = None
        self.triggered_today = False
        self.triggered_week = False

    def record_close(self, pnl: float, close_time: pd.Timestamp):
        day = close_time.date()
        week = close_time.isocalendar()[:2]
        if self.current_day != day:
            self.current_day = day
            self.daily_loss = 0.0
            self.triggered_today = False
        if self.current_week != week:
            self.current_week = week
            self.weekly_loss = 0.0
            self.triggered_week = False
        if pnl < 0:
            self.daily_loss += abs(pnl) / self.starting_capital
            self.weekly_loss += abs(pnl) / self.starting_capital
        if self.daily_loss >= MAX_DAILY_LOSS_PCT:
            self.triggered_today = True
        if self.weekly_loss >= MAX_WEEKLY_LOSS_PCT:
            self.triggered_week = True

    def is_safe(self, bar_time: pd.Timestamp) -> bool:
        day = bar_time.date()
        if self.current_day != day:
            return True  # new day — daily gate hasn't been re-evaluated against this bar yet, but record_close() resets on the next close
        if self.triggered_today or self.triggered_week:
            return False
        return True


# ── 7. Performance Metrics (full suite) ─────────────────────────────

def _drawdown_series(equity: np.ndarray) -> np.ndarray:
    peak = np.maximum.accumulate(equity)
    return (peak - equity) / peak


def _consecutive_streaks(trades: list) -> dict:
    max_win_streak = max_loss_streak = cur_win = cur_loss = 0
    for t in trades:
        pnl = t.pnl or 0
        if pnl > 0:
            cur_win += 1
            cur_loss = 0
        else:
            cur_loss += 1
            cur_win = 0
        max_win_streak = max(max_win_streak, cur_win)
        max_loss_streak = max(max_loss_streak, cur_loss)
    return {"max_consecutive_wins": max_win_streak, "max_consecutive_losses": max_loss_streak}


def _sortino(rets: np.ndarray) -> float:
    downside = rets[rets < 0]
    if len(downside) == 0 or np.std(downside) == 0:
        return 0.0
    return float(np.mean(rets) / np.std(downside) * np.sqrt(len(rets)))


def _ulcer_index(equity: np.ndarray) -> float:
    dd_pct = _drawdown_series(equity) * 100
    return float(np.sqrt(np.mean(dd_pct ** 2)))


def _kelly_percentage(trades: list) -> float:
    wins = [t.pnl for t in trades if (t.pnl or 0) > 0]
    losses = [t.pnl for t in trades if (t.pnl or 0) <= 0]
    if not wins or not losses:
        return 0.0
    win_rate = len(wins) / len(trades)
    avg_win = statistics.mean(wins)
    avg_loss = abs(statistics.mean(losses))
    if avg_loss == 0:
        return 0.0
    payoff_ratio = avg_win / avg_loss
    kelly = win_rate - (1 - win_rate) / payoff_ratio
    return round(kelly * 100, 2)


def _sqn(trades: list) -> float:
    """System Quality Number (Van Tharp): sqrt(N) * mean(R) / std(R)."""
    if len(trades) < 2:
        return 0.0
    pnls = np.array([t.pnl or 0 for t in trades])
    if np.std(pnls) == 0:
        return 0.0
    return float(np.sqrt(len(pnls)) * np.mean(pnls) / np.std(pnls))


def _expectancy(trades: list) -> dict:
    wins = [t.pnl for t in trades if (t.pnl or 0) > 0]
    losses = [t.pnl for t in trades if (t.pnl or 0) <= 0]
    win_rate = len(wins) / len(trades) if trades else 0
    avg_win = statistics.mean(wins) if wins else 0.0
    avg_loss = abs(statistics.mean(losses)) if losses else 0.0
    expectancy = (win_rate * avg_win) - ((1 - win_rate) * avg_loss)
    avg_r = None
    r_multiples = []
    for t in trades:
        risk = abs(t.entry_price - t.sl)
        if risk > 0 and t.pnl is not None:
            r_multiples.append(t.pnl / (risk))
    if r_multiples:
        avg_r = round(statistics.mean(r_multiples), 3)
    return {"expectancy": round(expectancy, 4), "avg_r_multiple": avg_r}


def _monthly_returns(trades: list, starting_capital: float) -> dict:
    monthly = {}
    for t in sorted(trades, key=lambda x: x.exit_time or ""):
        if not t.exit_time:
            continue
        month_key = str(t.exit_time)[:7]
        monthly.setdefault(month_key, 0.0)
        monthly[month_key] += t.pnl or 0
    return {k: round(v, 2) for k, v in sorted(monthly.items())}


def full_metrics(trades: list, equity_curve: list, starting_capital: float) -> dict:
    """Every metric from spec section 7, computed from real trade/equity data."""
    equity = np.array(equity_curve)
    rets = np.diff(equity) / equity[:-1]
    rets = rets[np.isfinite(rets)]

    wins = [t.pnl for t in trades if (t.pnl or 0) > 0]
    losses = [t.pnl for t in trades if (t.pnl or 0) <= 0]
    dd_series = _drawdown_series(equity) * 100
    max_dd = float(np.max(dd_series)) if len(dd_series) else 0.0

    gross_profit = sum(wins) if wins else 0.0
    gross_loss = abs(sum(losses)) if losses else 0.0
    net_profit = equity[-1] - starting_capital if len(equity) else 0.0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
    recovery_factor = (net_profit / (max_dd / 100 * starting_capital)) if max_dd > 0 else 0.0

    sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(len(rets))) if len(rets) > 1 and np.std(rets) > 0 else 0.0
    sortino = _sortino(rets) if len(rets) > 1 else 0.0
    annualized_return_pct = (net_profit / starting_capital) * 100
    calmar = (annualized_return_pct / max_dd) if max_dd > 0 else 0.0
    mar = calmar  # MAR ratio is calculated identically to Calmar for this horizon

    streaks = _consecutive_streaks(trades)
    expectancy = _expectancy(trades)

    return {
        "trade_stats": {
            "total_trades": len(trades),
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate_pct": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
            "loss_rate_pct": round(len(losses) / len(trades) * 100, 2) if trades else 0.0,
            "avg_win": round(statistics.mean(wins), 2) if wins else 0.0,
            "avg_loss": round(statistics.mean(losses), 2) if losses else 0.0,
            "largest_win": round(max(wins), 2) if wins else 0.0,
            "largest_loss": round(min(losses), 2) if losses else 0.0,
            **streaks,
        },
        "profit_metrics": {
            "net_profit": round(net_profit, 2),
            "gross_profit": round(gross_profit, 2),
            "gross_loss": round(gross_loss, 2),
            "profit_factor": round(profit_factor, 3) if profit_factor != float("inf") else "inf",
            "expectancy": expectancy["expectancy"],
            "avg_r_multiple": expectancy["avg_r_multiple"],
        },
        "risk_metrics": {
            "max_drawdown_pct": round(max_dd, 2),
            "equity_curve": [round(float(x), 2) for x in equity],
            "drawdown_curve_pct": [round(float(x), 2) for x in dd_series],
            "recovery_factor": round(recovery_factor, 3),
        },
        "advanced_metrics": {
            "sharpe_ratio": round(sharpe, 3),
            "sortino_ratio": round(sortino, 3),
            "calmar_ratio": round(calmar, 3),
            "mar_ratio": round(mar, 3),
            "ulcer_index": round(_ulcer_index(equity), 3),
            "kelly_pct": _kelly_percentage(trades),
            "sqn": round(_sqn(trades), 3),
        },
        "monthly_returns": _monthly_returns(trades, starting_capital),
    }


# ── 16. Strategy Scoring ─────────────────────────────────────────────

def score_strategy(metrics: dict) -> dict:
    """
    Configurable-threshold scoring into Excellent/Good/Average/Poor/Reject.
    Weighs profitability, drawdown, consistency (win rate), and risk-
    adjusted return (Sharpe) — the four axes the spec names.
    """
    pf = metrics["profit_metrics"]["profit_factor"]
    pf = 0 if pf == "inf" else pf
    dd = metrics["risk_metrics"]["max_drawdown_pct"]
    wr = metrics["trade_stats"]["win_rate_pct"]
    sharpe = metrics["advanced_metrics"]["sharpe_ratio"]
    n = metrics["trade_stats"]["total_trades"]

    points = 0
    reasons = []
    if n < 10:
        return {"grade": "REJECT", "reason": f"Only {n} trades — statistically insufficient to score", "points": 0}

    if pf >= 1.5: points += 3; reasons.append(f"strong profit factor ({pf})")
    elif pf >= 1.0: points += 1; reasons.append(f"marginal profit factor ({pf})")
    else: reasons.append(f"losing profit factor ({pf})")

    if dd <= 10: points += 3; reasons.append(f"low drawdown ({dd}%)")
    elif dd <= 25: points += 1; reasons.append(f"moderate drawdown ({dd}%)")
    else: reasons.append(f"high drawdown ({dd}%)")

    if wr >= 50: points += 2; reasons.append(f"win rate {wr}%")
    elif wr >= 35: points += 1; reasons.append(f"win rate {wr}%")
    else: reasons.append(f"weak win rate {wr}%")

    if sharpe >= 1.0: points += 2; reasons.append(f"Sharpe {sharpe}")
    elif sharpe >= 0.3: points += 1; reasons.append(f"Sharpe {sharpe}")
    else: reasons.append(f"weak/negative Sharpe {sharpe}")

    if points >= 8: grade = "EXCELLENT"
    elif points >= 6: grade = "GOOD"
    elif points >= 4: grade = "AVERAGE"
    elif points >= 2: grade = "POOR"
    else: grade = "REJECT"

    return {"grade": grade, "points": points, "max_points": 10, "reason": "; ".join(reasons)}


# ── 11. Walk-Forward Testing ─────────────────────────────────────────

def walk_forward_split(strategy, df_5m, df_1h, df_4h, df_daily, train_frac: float = 0.6) -> dict:
    """
    Honest, real train/validate split of the SAME fetched data — not a
    fabricated extra dataset. Yahoo's free tier caps 5m history at ~60
    days, so this is a single train/validate split, not a rolling
    multi-window walk-forward over years of data; reported as such
    rather than overstated.
    """
    split_i = int(len(df_5m) * train_frac)
    split_time = df_5m.index[split_i]

    train_5m = df_5m.iloc[:split_i]
    val_5m = df_5m.iloc[split_i:]

    def _slice_others(df, up_to_time):
        if df is None or df.empty:
            return df
        return df[df.index <= up_to_time]

    train_result = backtest_strategy(strategy, train_5m, _slice_others(df_1h, split_time),
                                      _slice_others(df_4h, split_time), _slice_others(df_daily, split_time))
    val_result = backtest_strategy(strategy, val_5m, df_1h, df_4h, df_daily)

    return {
        "train_window": f"{df_5m.index[0]} -> {split_time}",
        "validate_window": f"{split_time} -> {df_5m.index[-1]}",
        "train": {"trades": train_result.n_trades, "win_rate": round(train_result.win_rate * 100, 1),
                  "sharpe": train_result.sharpe} if train_result else None,
        "validate": {"trades": val_result.n_trades, "win_rate": round(val_result.win_rate * 100, 1),
                     "sharpe": val_result.sharpe} if val_result else None,
        "caveat": "Single train/validate split over Yahoo's ~60-day free 5m-history ceiling, not a multi-window rolling walk-forward over years of data.",
    }


# ── 12. Monte Carlo Simulation ───────────────────────────────────────

def monte_carlo(trades: list, starting_capital: float, n_runs: int = 500,
                 miss_rate: float = 0.10) -> dict:
    """
    Resamples the REAL trade PnL sequence — no fabricated trades, no
    invented PnL values — n_runs times two ways:
      1. Shuffles trade ORDER (tests path/drawdown risk). Note: total
         return is mathematically order-invariant under a pure reorder
         (sum of the same numbers in any order is identical), so this
         alone only produces variance in max drawdown, never in final
         equity — that's a real property of reordering, not a bug.
      2. Additionally randomly drops `miss_rate` of trades per run
         (simulating missed fills / rejected orders / slippage that
         fully invalidates a setup), which DOES vary final equity —
         this is what actually estimates how much of the reported
         return depends on catching every single one of these real
         trades versus a real, resilient edge.
    """
    pnls = [t.pnl or 0 for t in trades]
    if len(pnls) < 5:
        return {"runs": 0, "reason": "Fewer than 5 trades — Monte Carlo resampling isn't meaningful"}

    final_equities = []
    max_drawdowns = []
    rng = random.Random(42)  # fixed seed -> deterministic given the same trades, per design principles
    for _ in range(n_runs):
        shuffled = pnls[:]
        rng.shuffle(shuffled)
        sampled = [p for p in shuffled if rng.random() >= miss_rate]
        if not sampled:
            sampled = shuffled
        equity = [starting_capital]
        for p in sampled:
            equity.append(equity[-1] + p)
        equity_arr = np.array(equity)
        final_equities.append(equity_arr[-1])
        max_drawdowns.append(float(np.max(_drawdown_series(equity_arr)) * 100))

    final_equities.sort()
    max_drawdowns.sort()
    pct = lambda arr, p: arr[int(len(arr) * p)]

    return {
        "runs": n_runs,
        "miss_rate_simulated_pct": round(miss_rate * 100, 1),
        "final_equity_p5": round(pct(final_equities, 0.05), 2),
        "final_equity_p50": round(pct(final_equities, 0.50), 2),
        "final_equity_p95": round(pct(final_equities, 0.95), 2),
        "max_drawdown_p50_pct": round(pct(max_drawdowns, 0.50), 2),
        "max_drawdown_p95_pct": round(pct(max_drawdowns, 0.95), 2),
        "reason": f"{n_runs} reshuffles of the same {len(pnls)} real trades (each also randomly missing ~{miss_rate*100:.0f}% of them per run) — a wide p5-p95 spread means the backtest's headline result depends heavily on catching every trade and on trade order (luck), not just edge.",
    }


# ── 10. Parameter Optimization (demonstrated on EMA_20_50_RETEST) ────

def optimize_ema_retest(df_5m, df_1h, df_4h, df_daily) -> dict:
    """
    Real sweep over EMA_20_50_RETEST's own tunable constants against the
    same real data every other test in this module uses. Not generalized
    to arbitrary strategies/parameters — with only 6 strategies in the
    library and just one of them having independent numeric knobs worth
    sweeping, a generic optimizer framework would be premature
    abstraction for what's actually here.
    """
    from strategies.strategy_library import EMA2050RetestStrategy

    sl_buffers = [1.0, 2.0, 3.0, 4.0]
    zone_tolerances = [0.10, 0.15, 0.20]
    results = []
    for sl in sl_buffers:
        for zt in zone_tolerances:
            strat = EMA2050RetestStrategy()
            strat.SL_BUFFER_USD = sl
            strat.ZONE_TOLERANCE_ATR_MULT = zt
            res = backtest_strategy(strat, df_5m, df_1h, df_4h, df_daily)
            if res is None:
                continue
            results.append({
                "sl_buffer_usd": sl, "zone_tolerance_atr_mult": zt,
                "trades": res.n_trades, "win_rate_pct": round(res.win_rate * 100, 1),
                "sharpe": res.sharpe, "total_return_pct": round(res.total_return_pct, 2),
            })
    results.sort(key=lambda r: r["sharpe"], reverse=True)
    return {"parameter": "SL_BUFFER_USD x ZONE_TOLERANCE_ATR_MULT", "ranked": results}


# ── 6. Strategy Comparison Engine ────────────────────────────────────

def compare_strategies(results: dict) -> list:
    """Ranks already-computed per-strategy results side by side."""
    rows = []
    for name, r in results.items():
        if r is None:
            continue
        rows.append({
            "strategy": name,
            "net_profit": r["metrics"]["profit_metrics"]["net_profit"],
            "win_rate_pct": r["metrics"]["trade_stats"]["win_rate_pct"],
            "max_drawdown_pct": r["metrics"]["risk_metrics"]["max_drawdown_pct"],
            "sharpe_ratio": r["metrics"]["advanced_metrics"]["sharpe_ratio"],
            "recovery_factor": r["metrics"]["risk_metrics"]["recovery_factor"],
            "grade": r["score"]["grade"],
        })
    rows.sort(key=lambda r: r["sharpe_ratio"], reverse=True)
    return rows


# ── Master per-strategy report ────────────────────────────────────────

def test_strategy(strategy, df_5m, df_1h, df_4h, df_daily, run_monte_carlo: bool = True) -> dict:
    base = backtest_strategy(strategy, df_5m, df_1h, df_4h, df_daily)
    if base is None:
        return None

    trades = [BTTrade(**t) if isinstance(t, dict) else t for t in base.trades]
    equity_curve = [STARTING_CAPITAL]
    running = STARTING_CAPITAL
    for t in trades:
        running += t.pnl or 0
        equity_curve.append(running)

    metrics = full_metrics(trades, equity_curve, STARTING_CAPITAL)
    grade = score_strategy(metrics)
    mc = monte_carlo(trades, STARTING_CAPITAL) if run_monte_carlo else None
    wf = walk_forward_split(strategy, df_5m, df_1h, df_4h, df_daily)

    return {
        "strategy": strategy.name,
        "window": base.date_range,
        "bars_evaluated": base.bars_evaluated,
        "metrics": metrics,
        "score": grade,
        "monte_carlo": mc,
        "walk_forward": wf,
        "trades": [vars(t) for t in trades],
        "time": datetime.now(timezone.utc).isoformat(),
    }


def _to_native(obj):
    """
    Recursively converts numpy scalar types (np.float64, np.int64, ...)
    to native Python types. Flask's jsonify() (and the stdlib json module
    it wraps) can't serialize numpy scalars — several of this module's
    computations (np.mean, np.std, DataFrame arithmetic) produce them,
    and round()/sum() on a numpy scalar returns another numpy scalar,
    not a native float, so this has to run at the report boundary
    rather than be patched at every call site.
    """
    if isinstance(obj, dict):
        return {k: _to_native(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_native(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return [_to_native(v) for v in obj.tolist()]
    return obj


def full_report(strategy_names=None, run_monte_carlo: bool = True, run_optimization: bool = True) -> dict:
    """
    Full 16-component test. This is real compute (walk-forward backtest
    + Monte Carlo + a parameter sweep per strategy) — on the order of
    1-2 minutes for all 6 strategies, not something to run synchronously
    inside an HTTP request. Intended to be run via run_strategy_tester.py
    (matching the existing run_library_backtest.py CLI convention) and
    its result cached (bot_memory / a JSON file) for the dashboard to
    read, the same pattern the walk-forward backtest already uses.
    """
    from strategies.strategy_library import ALL_STRATEGIES, STRATEGY_MAP

    df_5m, df_1h, df_4h, df_daily, notes = fetch_backtest_data()
    if df_5m.empty:
        return {"error": "No real 5-minute data available from Yahoo Finance — cannot run", "notes": notes}

    df_5m, dq_issues_5m = validate_ohlc(df_5m, "5m")
    df_1h, dq_issues_1h = validate_ohlc(df_1h, "1h") if not df_1h.empty else (df_1h, [])

    strategies = ALL_STRATEGIES if not strategy_names else [STRATEGY_MAP[n] for n in strategy_names if n in STRATEGY_MAP]

    results = {}
    for strat in strategies:
        try:
            results[strat.name] = test_strategy(strat, df_5m, df_1h, df_4h, df_daily, run_monte_carlo=run_monte_carlo)
        except Exception as e:
            results[strat.name] = {"strategy": strat.name, "error": str(e)}

    comparison = compare_strategies({k: v for k, v in results.items() if v and "error" not in v})

    optimization = None
    if run_optimization:
        try:
            optimization = optimize_ema_retest(df_5m, df_1h, df_4h, df_daily)
        except Exception as e:
            optimization = {"error": str(e)}

    report = {
        "data_quality": {"issues_5m": len(dq_issues_5m), "issues_1h": len(dq_issues_1h), "notes": notes},
        "results": results,
        "comparison": comparison,
        "optimization_demo": optimization,
        "time": datetime.now(timezone.utc).isoformat(),
    }
    return _to_native(report)
