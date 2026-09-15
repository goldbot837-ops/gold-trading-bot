import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategies.strategies import ALL_STRATEGIES
from backtest.backtester import run_backtest

def main():
    print("\n" + "="*55)
    print("  STRATEGY BACKTESTER - HONEST SCORING")
    print("  Pass criteria (all three must be met):")
    print("    1. Total return > 0% after fees")
    print("    2. Sharpe ratio > 0.5")
    print("    3. Max drawdown < 30%")
    print("="*55)

    symbols = ["BTC-USD", "ETH-USD"]
    results = []

    for strategy in ALL_STRATEGIES:
        print(f"\n--- {strategy.name} ---")
        for sym in symbols:
            result = run_backtest(strategy, sym, period="2y")
            if result:
                results.append(result)
                print(result.summary())

    print("\n" + "="*55)
    print("  SUMMARY")
    print("="*55)

    passed = [r for r in results if r.passed]
    failed = [r for r in results if not r.passed]

    if passed:
        print(f"\n  PASSING ({len(passed)}):")
        for r in passed:
            print(f"    {r.strategy_name} on {r.symbol.split(' ')[0]}"
                  f" | return={r.total_return*100:+.1f}%"
                  f" | Sharpe={r.sharpe:.2f}"
                  f" | maxDD={r.max_drawdown*100:.1f}%")
    else:
        print("\n  PASSING: none")

    if failed:
        print(f"\n  FAILING ({len(failed)}):")
        for r in failed:
            print(f"    {r.strategy_name} on {r.symbol.split(' ')[0]}"
                  f" -> {'; '.join(r.fail_reasons)}")

    print()
    if not passed:
        print("  HONEST VERDICT: No strategy passes on real data right now.")
        print("  The market has been in a downtrend for the past year.")
        print("  Trend-following strategies need a bull market to work.")
        print("  Do NOT auto-trade until at least one strategy passes.")
    else:
        print("  Strategies above passed. Still paper trade 30+ days first.")
    print()

if __name__ == "__main__":
    main()
