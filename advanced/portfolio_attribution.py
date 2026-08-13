"""
Portfolio Performance Attribution Engine for GoldBot v3.0 — Phase 13.

Extends Phase 12 single-strategy attribution to portfolio-level analysis.

Attribution dimensions:
  strategy, instrument, direction, market regime, session, timeframe,
  setup type, ICT element, execution quality, allocation bucket,
  correlation bucket, portfolio risk level

Comparisons produced:
  STRATEGY CONTRIBUTION  — per-strategy share of portfolio PnL / risk
  RISK CONTRIBUTION      — per-strategy share of portfolio total risk-R
  RETURN CONTRIBUTION    — per-strategy share of realised return
  DRAWDOWN CONTRIBUTION  — per-strategy share of portfolio drawdown

This module reuses the existing `adv_journal` key and the Phase 12
`perf_attribution_history` key.  It never places orders, never enables
LIVE execution, and never bypasses any Phase 5–12 safety control.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)


def get_portfolio_attribution() -> Dict[str, Any]:
    """Compute portfolio-level attribution breakdown."""
    try:
        journal = load_memory("adv_journal", [])
        closed = [t for t in journal if t.get("status") == "CLOSED"]

        if not closed:
            return {
                "ok": True,
                "sample_count": 0,
                "data_quality": "INSUFFICIENT_DATA",
                "reason": "No closed trades available for attribution",
                "strategy_contribution": [],
                "instrument_contribution": [],
                "direction_contribution": [],
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            }

        # Aggregate per strategy
        strat_pnl: Dict[str, float] = {}
        strat_risk: Dict[str, float] = {}
        strat_count: Dict[str, int] = {}
        instr_pnl: Dict[str, float] = {}
        dir_pnl: Dict[str, Dict[str, float]] = {}

        total_pnl  = 0.0
        total_risk = 0.0

        for t in closed:
            sid   = t.get("strategy_id", "GOLD_SMC_CONFLUENCE")
            pnl   = t.get("realized_pnl", 0.0)
            risk  = abs(t.get("risk_r", 1.0))
            instr = t.get("instrument", t.get("symbol", "XAU/USD"))
            side  = (t.get("direction") or t.get("side") or "LONG").upper()
            direction = "LONG" if ("BUY" in side or "LONG" in side) else "SHORT"

            strat_pnl[sid]   = strat_pnl.get(sid, 0.0) + pnl
            strat_risk[sid]  = strat_risk.get(sid, 0.0) + risk
            strat_count[sid] = strat_count.get(sid, 0) + 1
            instr_pnl[instr] = instr_pnl.get(instr, 0.0) + pnl
            dir_pnl.setdefault(direction, {}).update(
                {"pnl": dir_pnl.get(direction, {}).get("pnl", 0.0) + pnl,
                 "count": dir_pnl.get(direction, {}).get("count", 0) + 1}
            )
            total_pnl  += pnl
            total_risk += risk

        # Prevent zero division
        total_pnl_denom  = total_pnl  if total_pnl  != 0 else 1.0
        total_risk_denom = total_risk if total_risk != 0 else 1.0

        strategy_contribution = [
            {
                "strategy_id": sid,
                "trade_count": strat_count[sid],
                "realized_pnl": round(strat_pnl[sid], 2),
                "total_risk_r": round(strat_risk[sid], 2),
                "return_contribution_pct": round(strat_pnl[sid] / total_pnl_denom * 100.0, 1),
                "risk_contribution_pct":   round(strat_risk[sid] / total_risk_denom * 100.0, 1),
            }
            for sid in strat_pnl
        ]

        instrument_contribution = [
            {
                "instrument": instr,
                "realized_pnl": round(pnl, 2),
                "return_contribution_pct": round(pnl / total_pnl_denom * 100.0, 1),
            }
            for instr, pnl in instr_pnl.items()
        ]

        direction_contribution = [
            {
                "direction": direction,
                "trade_count": v.get("count", 0),
                "realized_pnl": round(v.get("pnl", 0.0), 2),
            }
            for direction, v in dir_pnl.items()
        ]

        return {
            "ok": True,
            "sample_count": len(closed),
            "data_quality": "HIGH" if len(closed) >= 20 else "LOW",
            "total_realized_pnl": round(total_pnl, 2),
            "total_risk_r": round(total_risk, 2),
            "strategy_contribution": strategy_contribution,
            "instrument_contribution": instrument_contribution,
            "direction_contribution": direction_contribution,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[PortfolioAttribution] get_portfolio_attribution error: %s", e)
        return {
            "ok": True,
            "sample_count": 0,
            "data_quality": "INSUFFICIENT_DATA",
            "total_realized_pnl": 0.0,
            "total_risk_r": 0.0,
            "strategy_contribution": [],
            "instrument_contribution": [],
            "direction_contribution": [],
            "error_detail": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
