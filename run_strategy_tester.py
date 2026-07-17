"""
CLI entrypoint for the Strategy Tester module (backtest/strategy_tester.py).

Usage:
  python run_strategy_tester.py                  # all 3 strategies, full suite
  python run_strategy_tester.py --fast            # skip Monte Carlo + optimization sweep
  python run_strategy_tester.py EMA_20_50_RETEST   # just this one strategy

This is real compute (a full walk-forward backtest + 500-run Monte Carlo
+ a parameter sweep, per strategy) — on the order of 1-2 minutes for all
3 strategies, which is why it's a CLI script rather than something the
dashboard runs synchronously per page load. Results are saved to
bot_memory (Postgres, shared across the worker and web Railway services)
under the key "strategy_tester_report", so the dashboard's
/strategy-tester-report endpoint can read the latest run regardless of
which container actually executed this script.
"""
import sys
import os
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest.strategy_tester import full_report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("strategies", nargs="*", help="Strategy names to test (default: all)")
    parser.add_argument("--fast", action="store_true", help="Skip Monte Carlo and parameter optimization for a quicker run")
    args = parser.parse_args()

    print("\n" + "=" * 60)
    print("  STRATEGY TESTER — full pre-deployment evaluation")
    print("  Real GC=F data, real get_signal() calls, real fees/slippage")
    print("=" * 60)

    report = full_report(
        strategy_names=args.strategies or None,
        run_monte_carlo=not args.fast,
        run_optimization=not args.fast,
    )

    if "error" in report:
        print(f"\n  ABORTED: {report['error']}")
        return

    print(f"\n  Data quality: {report['data_quality']['issues_5m']} issue(s) in 5m data, "
          f"{report['data_quality']['issues_1h']} in 1h data")

    print("\n  ── Strategy Comparison (ranked by Sharpe) ──")
    for row in report["comparison"]:
        print(f"    {row['strategy']:28s} grade={row['grade']:9s} "
              f"net=${row['net_profit']:+.2f} win_rate={row['win_rate_pct']}% "
              f"max_dd={row['max_drawdown_pct']}% sharpe={row['sharpe_ratio']}")

    for name, r in report["results"].items():
        if not r or "error" in r:
            print(f"\n  {name}: ERROR — {r.get('error') if r else 'no result'}")
            continue
        m = r["metrics"]
        print(f"\n  ── {name} ──")
        print(f"    Window          : {r['window']}")
        print(f"    Grade           : {r['score']['grade']} ({r['score']['reason']})")
        print(f"    Trades          : {m['trade_stats']['total_trades']} "
              f"(win {m['trade_stats']['win_rate_pct']}%, "
              f"streaks +{m['trade_stats']['max_consecutive_wins']}/-{m['trade_stats']['max_consecutive_losses']})")
        print(f"    Net profit      : ${m['profit_metrics']['net_profit']:+.2f} "
              f"(PF={m['profit_metrics']['profit_factor']}, expectancy={m['profit_metrics']['expectancy']})")
        print(f"    Max drawdown    : {m['risk_metrics']['max_drawdown_pct']}% "
              f"(recovery factor {m['risk_metrics']['recovery_factor']})")
        print(f"    Sharpe/Sortino  : {m['advanced_metrics']['sharpe_ratio']} / {m['advanced_metrics']['sortino_ratio']}")
        print(f"    Calmar/Ulcer    : {m['advanced_metrics']['calmar_ratio']} / {m['advanced_metrics']['ulcer_index']}")
        print(f"    Kelly % / SQN   : {m['advanced_metrics']['kelly_pct']}% / {m['advanced_metrics']['sqn']}")
        if r.get("monte_carlo") and r["monte_carlo"].get("runs"):
            mc = r["monte_carlo"]
            print(f"    Monte Carlo     : final equity p5=${mc['final_equity_p5']} p50=${mc['final_equity_p50']} "
                  f"p95=${mc['final_equity_p95']} | max_dd p50={mc['max_drawdown_p50_pct']}% p95={mc['max_drawdown_p95_pct']}%")
        wf = r.get("walk_forward", {})
        if wf.get("train") and wf.get("validate"):
            print(f"    Walk-forward    : train sharpe={wf['train']['sharpe']} ({wf['train']['trades']} trades) "
                  f"-> validate sharpe={wf['validate']['sharpe']} ({wf['validate']['trades']} trades)")

    if report.get("optimization_demo") and report["optimization_demo"].get("ranked"):
        print("\n  ── Parameter Optimization Demo (EMA_20_50_RETEST) ──")
        for row in report["optimization_demo"]["ranked"][:5]:
            print(f"    SL_BUFFER=${row['sl_buffer_usd']} ZONE_TOL={row['zone_tolerance_atr_mult']} -> "
                  f"trades={row['trades']} win_rate={row['win_rate_pct']}% sharpe={row['sharpe']}")

    try:
        from database import save_memory
        save_memory("strategy_tester_report", report)
        print("\n  Saved to bot_memory['strategy_tester_report'] — readable from the dashboard on any service.")
    except Exception as e:
        print(f"\n  Could not save to bot_memory: {e}")


if __name__ == "__main__":
    main()
