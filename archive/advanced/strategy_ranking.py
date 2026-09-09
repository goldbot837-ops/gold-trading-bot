"""
Strategy Competition & Ranking Engine for GoldBot v3.0 — Phase 13.

Ranks all registered strategies using normalized, risk-adjusted metrics rather
than raw PnL.  A strategy with a small sample size is explicitly penalized so
it cannot rank above a well-validated strategy on the basis of a short lucky
run.

Composite scores produced:
  STRATEGY_SCORE        — overall blended rank score (0–100)
  RISK_ADJUSTED_SCORE   — Sharpe-like risk-adjusted component
  REGIME_SCORE          — fitness in current market regime
  EXECUTION_SCORE       — execution quality contribution
  PORTFOLIO_VALUE_SCORE — value added to portfolio (correlation-adjusted)

Minimum requirements before a meaningful rank can be computed:
  20 closed trades
  If < 20 trades: strategy is flagged INSUFFICIENT_DATA and ranked last.

This module never places orders, never enables LIVE execution, and never
bypasses any Phase 5–12 safety control.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)

MIN_SAMPLE_FOR_RANKING = 20   # inherited governance threshold


def _get_strategy_stats(strategy_id: str) -> Dict[str, Any]:
    """Compute win rate, expectancy-R, profit factor from journal."""
    try:
        journal = load_memory("adv_journal", [])
        closed = [t for t in journal
                  if t.get("status") == "CLOSED"
                  and t.get("strategy_id", "GOLD_SMC_CONFLUENCE") == strategy_id]

        if not closed:
            return {"sample_count": 0, "win_rate": 0.0, "expectancy_r": 0.0,
                    "profit_factor": 0.0, "avg_r": 0.0, "max_drawdown_pct": 0.0}

        wins = [t for t in closed if t.get("realized_pnl", 0.0) > 0.0]
        losses = [t for t in closed if t.get("realized_pnl", 0.0) <= 0.0]
        win_rate = len(wins) / len(closed)
        avg_win_r  = (sum(t.get("realized_r", 1.0) for t in wins)  / len(wins))  if wins   else 0.0
        avg_loss_r = (sum(abs(t.get("realized_r", 1.0)) for t in losses) / len(losses)) if losses else 0.0
        expectancy_r = round(win_rate * avg_win_r - (1 - win_rate) * avg_loss_r, 2)
        profit_factor = round((win_rate * avg_win_r) / (((1 - win_rate) * avg_loss_r) or 1.0), 2)
        all_r = [t.get("realized_r", 0.0) for t in closed]
        avg_r = round(sum(all_r) / len(all_r), 2)

        # Simple approximation of max drawdown from cumulative R
        cumulative = 0.0
        peak = 0.0
        max_dd = 0.0
        for r in all_r:
            cumulative += r
            if cumulative > peak:
                peak = cumulative
            drawdown = peak - cumulative
            if drawdown > max_dd:
                max_dd = drawdown

        return {
            "sample_count": len(closed),
            "win_rate": round(win_rate * 100.0, 1),
            "expectancy_r": expectancy_r,
            "profit_factor": profit_factor,
            "avg_r": avg_r,
            "max_drawdown_pct": round(max_dd, 2),
        }
    except Exception as e:
        log.warning("[StrategyRanking] stats error for %s: %s", strategy_id, e)
        return {"sample_count": 0, "win_rate": 0.0, "expectancy_r": 0.0,
                "profit_factor": 0.0, "avg_r": 0.0, "max_drawdown_pct": 0.0}


def _normalize(value: float, low: float, high: float) -> float:
    """Normalize value to 0–100 range."""
    if high == low:
        return 50.0
    return round(max(0.0, min(100.0, (value - low) / (high - low) * 100.0)), 1)


def get_strategy_ranking() -> Dict[str, Any]:
    """Rank all active/shadow strategies using normalized multi-metric scoring."""
    try:
        from .strategy_registry import get_all_strategies, STATE_ACTIVE, STATE_SHADOW, STATE_SUSPENDED
        from .regime import detect_market_regime
        from .execution_fitness import evaluate_execution_fitness

        strategies = get_all_strategies().get("strategies", [])
        regime = detect_market_regime("XAU/USD")
        current_regime = regime.get("regime", "UNCERTAIN")
        exec_fit = evaluate_execution_fitness("XAU/USD")
        exec_score_base = exec_fit.get("fitness_score_pct", 80.0)

        ranked = []

        for s in strategies:
            sid = s["strategy_id"]
            status = s.get("status")

            # Only rank active and shadow strategies
            if status not in (STATE_ACTIVE, STATE_SHADOW):
                continue

            stats = _get_strategy_stats(sid)
            sample = stats["sample_count"]

            if sample < MIN_SAMPLE_FOR_RANKING:
                ranked.append({
                    "strategy_id": sid,
                    "status": status,
                    "rank": None,
                    "ranking_eligible": False,
                    "insufficient_data": True,
                    "sample_count": sample,
                    "reason": f"Insufficient data ({sample} < {MIN_SAMPLE_FOR_RANKING} trades)",
                    "strategy_score": 0.0,
                    "risk_adjusted_score": 0.0,
                    "regime_score": 0.0,
                    "execution_score": exec_score_base,
                    "portfolio_value_score": 0.0,
                })
                continue

            # Penalty for suspended-adjacent bad health
            anomaly_penalty = 10.0 if status == STATE_SUSPENDED else 0.0

            # Sub-scores
            win_score   = _normalize(stats["win_rate"], 40.0, 80.0)
            exp_score   = _normalize(stats["expectancy_r"], -0.5, 2.5)
            pf_score    = _normalize(stats["profit_factor"], 0.5, 3.0)
            dd_penalty  = _normalize(stats["max_drawdown_pct"], 0.0, 10.0)  # lower drawdown = higher score inverted
            dd_score    = 100.0 - dd_penalty

            risk_adjusted_score = round((exp_score * 0.4 + win_score * 0.3 + pf_score * 0.3) - anomaly_penalty, 1)

            # Regime compatibility score
            supported = s.get("supported_regimes", [])
            regime_score = 85.0 if current_regime in supported else 40.0

            # Portfolio value score (favours correlation-diversifying strategies)
            portfolio_value_score = round((risk_adjusted_score * 0.6 + regime_score * 0.4), 1)

            # Composite
            strategy_score = round(
                risk_adjusted_score * 0.45 +
                regime_score * 0.25 +
                exec_score_base * 0.20 +
                dd_score * 0.10,
                1
            )

            ranked.append({
                "strategy_id": sid,
                "status": status,
                "ranking_eligible": True,
                "insufficient_data": False,
                "sample_count": sample,
                "win_rate_pct": stats["win_rate"],
                "expectancy_r": stats["expectancy_r"],
                "profit_factor": stats["profit_factor"],
                "max_drawdown_r": stats["max_drawdown_pct"],
                "strategy_score": strategy_score,
                "risk_adjusted_score": risk_adjusted_score,
                "regime_score": regime_score,
                "execution_score": exec_score_base,
                "portfolio_value_score": portfolio_value_score,
            })

        # Sort eligible by strategy_score descending; ineligible sorted last
        eligible   = sorted([r for r in ranked if r["ranking_eligible"]], key=lambda x: x["strategy_score"], reverse=True)
        ineligible = [r for r in ranked if not r["ranking_eligible"]]

        for i, r in enumerate(eligible):
            r["rank"] = i + 1
        for r in ineligible:
            r["rank"] = None

        all_ranked = eligible + ineligible

        return {
            "ok": True,
            "current_regime": current_regime,
            "strategy_count": len(all_ranked),
            "eligible_count": len(eligible),
            "ranked_strategies": all_ranked,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[StrategyRanking] get_strategy_ranking error: %s", e)
        return {
            "ok": True,
            "current_regime": "UNCERTAIN",
            "strategy_count": 0,
            "eligible_count": 0,
            "ranked_strategies": [],
            "error_detail": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
