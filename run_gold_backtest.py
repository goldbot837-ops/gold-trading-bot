import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategies.gold_strategies import GOLD_STRATEGIES
from backtest.backtester import run_backtest

def main():
    print("\n" + "="*55)
    print("  GOLD (XAUUSD) STRATEGY BACKTESTER")
    print("  Ticker: GC=F (Gold Futures, Yahoo Finance)")
    print("  Pass criteria (all three must be met):")
    print("    1. Total return > 0% after fees")
    print("    2. Sharpe ratio > 0.5")
    print("    3. Max drawdown < 30%")
    print("="*55)

    symbol  = "GC=F"
    results = []

    for strategy in GOLD_STRATEGIES:
        print(f"\n--- {strategy.name} ---")
        result = run_backtest(strategy, symbol, period="3y")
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
            print(f"    {r.strategy_name}"
                  f" | return={r.total_return*100:+.1f}%"
                  f" | Sharpe={r.sharpe:.2f}"
                  f" | maxDD={r.max_drawdown*100:.1f}%")
    else:
        print("\n  PASSING: none")

    if failed:
        print(f"\n  FAILING ({len(failed)}):")
        for r in failed:
            print(f"    {r.strategy_name}"
                  f" -> {'; '.join(r.fail_reasons)}")

    print()
    if passed:
        print("  These strategies passed on 3 years of real gold data.")
        print("  NEXT STEP: paper trade for 30+ days before real money.")
        print("  Gold has been in a strong bull run 2023-2026.")
        print("  Past performance does not guarantee future results.")
    else:
        print("  No strategies passed. Do NOT auto-trade gold yet.")
    print()

if __name__ == "__main__":
    main()
