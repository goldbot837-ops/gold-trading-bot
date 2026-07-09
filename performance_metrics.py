"""
Performance Metrics
Read-only analytics over real closed-trade history — not a strategy or
agent, just the standard risk-adjusted numbers every professional
trading system tracks (win rate and raw P&L alone can't tell you
whether a change actually helped). Computed directly from the trades
table via database.get_all_trades().
"""
import math
from database import get_all_trades
from config import STARTING_CAPITAL_USD


def _clean(x):
    if x is None:
        return None
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return round(x, 3)


def compute_metrics(starting_capital: float = STARTING_CAPITAL_USD) -> dict:
    trades = get_all_trades()
    closed = [t for t in trades if t.get("pnl") is not None]
    closed.sort(key=lambda t: t.get("close_time") or "")

    n = len(closed)
    if n == 0:
        return {"trades": 0, "note": "No closed trades yet"}

    pnls = [float(t["pnl"]) for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    win_rate = len(wins) / n
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    expectancy = sum(pnls) / n

    # Per-trade return relative to starting capital, used as the return
    # series. Sharpe/Sortino here are per-trade ratios (mean/std of trade
    # returns) — deliberately NOT annualized, since trade frequency isn't
    # constant and there's no honest periods-per-year to scale by without
    # assuming one. Reported as a relative "reward per unit of risk across
    # trades" figure, comparable run-to-run, not to textbook annual Sharpe.
    returns = [p / starting_capital for p in pnls]
    mean_r = sum(returns) / n
    variance = sum((r - mean_r) ** 2 for r in returns) / n
    std_r = math.sqrt(variance)
    sharpe = (mean_r / std_r) if std_r > 0 else 0.0

    downside = [r for r in returns if r < 0]
    if downside:
        downside_var = sum(r ** 2 for r in downside) / n
        downside_dev = math.sqrt(downside_var)
        sortino = (mean_r / downside_dev) if downside_dev > 0 else 0.0
    else:
        sortino = float("inf") if mean_r > 0 else 0.0

    equity = [starting_capital]
    for p in pnls:
        equity.append(equity[-1] + p)
    peak = equity[0]
    max_dd = 0.0
    for e in equity:
        if e > peak:
            peak = e
        dd = (peak - e) / peak if peak > 0 else 0
        max_dd = max(max_dd, dd)
    net_profit = equity[-1] - equity[0]
    recovery_factor = (net_profit / (max_dd * starting_capital)) if max_dd > 0 else (float("inf") if net_profit > 0 else 0.0)

    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0

    return {
        "trades": n,
        "win_rate": round(win_rate * 100, 1),
        "expectancy": round(expectancy, 2),
        "profit_factor": _clean(profit_factor),
        "sharpe_per_trade": _clean(sharpe),
        "sortino_per_trade": _clean(sortino),
        "max_drawdown_pct": round(max_dd * 100, 2),
        "recovery_factor": _clean(recovery_factor),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "net_profit": round(net_profit, 2),
    }
