"""
Professional Signal Synthesis Engine for GoldBot v3.0 — Phase 15.
Generates the canonical best professional signal across the strategy competition winner.
"""
import uuid
from datetime import datetime, timezone
from typing import Dict, Any

from .strategy_competition import rank_strategy_candidates
from .confluence_engine import get_confluence_report
from .signal_quality import get_signal_quality
from .trade_levels import get_trade_levels
from .signal_explanation import get_signal_explanation

def get_best_signal(instrument: str = "XAU/USD") -> Dict[str, Any]:
    """Compile the single best active opportunity signal for the given instrument."""
    try:
        comp_res = rank_strategy_candidates(instrument)
        if not comp_res.get("ok") or not comp_res.get("winner"):
            return {
                "ok": False,
                "reason": "No active setup candidates found",
                "instrument": instrument,
                "timestamp_utc": datetime.now(timezone.utc).isoformat()
            }

        winner = comp_res["winner"]
        cand_id = winner["candidate_id"]

        # Pull associated metrics
        conf_res = get_confluence_report(cand_id)
        qual_res = get_signal_quality(cand_id)
        levels_res = get_trade_levels(cand_id)
        exp_res = get_signal_explanation(cand_id)

        signal_trace_id = f"sig_{uuid.uuid4().hex[:8]}"

        return {
            "ok": True,
            "signal_trace_id": signal_trace_id,
            "instrument": instrument,
            "direction": winner["direction"],
            "setup": winner["reason"],
            "entry_zone": levels_res.get("entry_zone", {}),
            "stop_loss": levels_res.get("stop_loss", winner["stop_loss"]),
            "targets": levels_res.get("targets", [winner["target_price"]]),
            "risk_reward": levels_res.get("risk_reward", 1.5),
            "confidence_pct": winner["confidence_pct"],
            "setup_grade": qual_res.get("setup_grade", "A"),
            "market_regime": comp_res.get("current_regime", "RANGING"),
            "session": conf_res.get("checklist", {}).get("SESSION_CONFLUENCE", True),
            "strategy": winner["strategy_id"],
            "confluence_score_pct": conf_res.get("confluence_score_pct", 80.0),
            "invalidation_desc": exp_res.get("invalidation_desc", "Close beyond structural boundary"),
            "explanation": exp_res.get("explanation", []),
            "competing_setups": exp_res.get("competing_setups", []),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "instrument": instrument,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
