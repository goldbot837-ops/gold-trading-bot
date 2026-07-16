"""
CLI entrypoint for the walk-forward backtester against the live
39-strategy library (strategies/strategy_library.py).

Usage:
  python run_library_backtest.py                  # all 37 strategies
  python run_library_backtest.py LONDON_KILLZONE HTF_SWEEP   # just these

This replays real historical GC=F data through each strategy's actual
get_signal() function bar-by-bar (no lookahead), using the same fee and
slippage assumptions the live broker charges. Yahoo Finance only serves
~60 days of 5-minute history, so treat results as a fast directional
first pass, not a statistically final verdict — the printed trade count
and INSUFFICIENT_SAMPLE verdict make that limit explicit per strategy.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest.library_backtest import run_all


def main():
    names = sys.argv[1:] or None
    print("\n" + "=" * 60)
    print("  STRATEGY LIBRARY WALK-FORWARD BACKTEST")
    print("  Real GC=F data, real get_signal() calls, real fees/slippage")
    print("=" * 60)
    run_all(strategy_names=names, save_json_path="data/backtest_results.json")


if __name__ == "__main__":
    main()
