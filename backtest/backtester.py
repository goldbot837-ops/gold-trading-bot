import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import pandas as pd
from dataclasses import dataclass
from config import TAKER_FEE_PCT, SLIPPAGE_PCT

PASS_MIN_RETURN   = 0.0
PASS_MIN_SHARPE   = 0.5
PASS_MAX_DRAWDOWN = 0.30

@dataclass
class BacktestResult:
    strategy_name:   str
    symbol:          str
    period:          str
    n_bars:          int
    n_trades:        int
    total_return:    float
    sharpe:          float
    max_drawdown:    float
    win_rate:        float
    avg_win:         float
    avg_loss:        float
    total_fees_paid: float
    passed:          bool
    fail_reasons:    list

    def summary(self):
        verdict = "PASS" if self.passed else "FAIL"
        lines = [
            f"  Strategy     : {self.strategy_name}",
            f"  Symbol       : {self.symbol}  |  Period: {self.period}",
            f"  Trades       : {self.n_trades}",
            f"  Total return : {self.total_return*100:+.2f}%",
            f"  Sharpe ratio : {self.sharpe:.3f}",
            f"  Max drawdown : {self.max_drawdown*100:.2f}%",
            f"  Win rate     : {self.win_rate*100:.1f}%",
            f"  Avg win      : ${self.avg_win:.2f}  |  Avg loss: ${self.avg_loss:.2f}",
            f"  Fees paid    : ${self.total_fees_paid:.2f}",
            f"  Verdict      : {verdict}",
        ]
        if not self.passed:
            lines.append(f"  Fail reasons : {'; '.join(self.fail_reasons)}")
        return "\n".join(lines)

def _fetch_history(symbol, period="1y"):
    try:
        import yfinance as yf
        df = yf.download(symbol, period=period, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if not df.empty:
            return df, "real"
    except Exception as e:
        print(f"  [Backtest] yfinance error for {symbol}: {e}")
    return None, None

def _make_synthetic(symbol, seed_price, n_bars=365):
    print(f"  [Backtest] Using synthetic data for {symbol} anchored at ${seed_price:,.2f}")
    np.random.seed(42)
    sigma   = 0.030
    returns = np.random.normal(-0.5*sigma**2, sigma, n_bars)
    prices  = seed_price * np.exp(np.cumsum(returns))
    dates   = pd.date_range(end=pd.Timestamp.today(), periods=n_bars, freq="B")
    daily_range = prices * 0.02
    return pd.DataFrame({
        "Open":   prices * (1 + np.random.uniform(-0.01, 0.01, n_bars)),
        "High":   prices + daily_range * np.random.uniform(0.3, 1.0, n_bars),
        "Low":    prices - daily_range * np.random.uniform(0.3, 1.0, n_bars),
        "Close":  prices,
        "Volume": np.random.randint(1_000_000, 50_000_000, n_bars).astype(float),
    }, index=dates), "synthetic"

SEED_PRICES = {"BTC-USD": 62934.0, "ETH-USD": 1695.20, "SOL-USD": 68.46}

def run_backtest(strategy, symbol, period="1y"):
    print(f"\n  Running {strategy.name} on {symbol}...")
    df, label = _fetch_history(symbol, period)
    if df is None:
        df, label = _make_synthetic(symbol, SEED_PRICES.get(symbol, 1000.0))

    if len(df) < strategy.min_periods + 10:
        print(f"  Not enough data.")
        return None

    signals  = strategy.generate_signals(df)
    close    = df["Close"]
    capital  = 10000.0
    position = 0.0
    entry_price = 0.0
    trades   = []
    portfolio_values = [capital]
    total_fees = 0.0

    for i in range(strategy.min_periods, len(df)):
        sig = signals.iloc[i]
        px  = float(close.iloc[i])
        if sig == 1 and position == 0:
            notional = capital * 0.90
            px_buy   = px * (1 + SLIPPAGE_PCT)
            fee      = notional * TAKER_FEE_PCT
            units    = (notional - fee) / px_buy
            capital -= notional
            position = units
            entry_price = px_buy
            total_fees += fee
        elif sig == -1 and position > 0:
            px_sell = px * (1 - SLIPPAGE_PCT)
            gross   = position * px_sell
            fee     = gross * TAKER_FEE_PCT
            net     = gross - fee
            pnl     = net - (position * entry_price) - fee
            trades.append(pnl)
            capital  += net
            position  = 0.0
            total_fees += fee
        mtm = capital + (position * float(close.iloc[i]) if position > 0 else 0)
        portfolio_values.append(mtm)

    if position > 0:
        px_sell = float(close.iloc[-1]) * (1 - SLIPPAGE_PCT)
        gross   = position * px_sell
        fee     = gross * TAKER_FEE_PCT
        net     = gross - fee
        pnl     = net - (position * entry_price) - fee
        trades.append(pnl)
        capital += net
        total_fees += fee

    pv           = np.array(portfolio_values)
    daily_rets   = np.diff(pv) / pv[:-1]
    total_return = (pv[-1] - 10000.0) / 10000.0
    sharpe       = (np.mean(daily_rets) / np.std(daily_rets) * np.sqrt(252)
                    if np.std(daily_rets) > 0 else 0.0)
    peak         = np.maximum.accumulate(pv)
    max_dd       = float(np.max((peak - pv) / peak))
    wins         = [t for t in trades if t > 0]
    losses       = [t for t in trades if t <= 0]
    win_rate     = len(wins) / len(trades) if trades else 0.0
    avg_win      = float(np.mean(wins))   if wins   else 0.0
    avg_loss     = float(np.mean(losses)) if losses else 0.0

    fail_reasons = []
    if total_return <= PASS_MIN_RETURN:
        fail_reasons.append(f"return {total_return*100:.2f}% is not positive")
    if sharpe <= PASS_MIN_SHARPE:
        fail_reasons.append(f"Sharpe {sharpe:.3f} below 0.5")
    if max_dd >= PASS_MAX_DRAWDOWN:
        fail_reasons.append(f"drawdown {max_dd*100:.1f}% exceeds 30%")

    return BacktestResult(
        strategy_name=strategy.name, symbol=symbol,
        period=f"{period} ({label})", n_bars=len(df),
        n_trades=len(trades), total_return=total_return,
        sharpe=sharpe, max_drawdown=max_dd, win_rate=win_rate,
        avg_win=avg_win, avg_loss=avg_loss, total_fees_paid=total_fees,
        passed=len(fail_reasons)==0, fail_reasons=fail_reasons)
