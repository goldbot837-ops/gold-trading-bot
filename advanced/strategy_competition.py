"""
Strategy Competition Engine for GoldBot v3.0 — Phase 15.
Compares and ranks competing strategy setups to find the strongest available setup.
"""
from datetime import datetime, timezone
from typing import Dict, Any, List

from .signal_candidates import get_signal_candidates
from .strategy_fitness import evaluate_strategy_fitness
from .regime import detect_market_regime

def rank_strategy_candidates(instrument: str, free_data_only: bool = False) -> Dict[str, Any]:
    """Compete and rank all applicable setup candidates for a given instrument."""
    try:
        # Since candidates are fetched from get_signal_candidates, it already uses free_data_only=True internally.
        cand_res = get_signal_candidates(instrument)
        if not cand_res.get("ok"):
            return {"ok": False, "reason": cand_res.get("reason", "Failed to load candidates")}

        candidates = cand_res.get("candidates", [])
        regime_res = detect_market_regime(instrument, free_data_only=free_data_only)
        current_regime = regime_res.get("regime", "RANGING")

        ranked_list = []
        for cand in candidates:
            # Base score starts with confidence
            score = cand.get("confidence_pct", 70.0)

            # 1. Regime compatibility bonus (+15 points)
            from strategies.strategy_library import STRATEGY_MAP
            strat_obj = STRATEGY_MAP.get(cand["strategy_id"])
            if strat_obj:
                ideal_regimes = getattr(strat_obj, "ideal_conditions", {}).get("regime", [])
                if current_regime in ideal_regimes:
                    score += 15.0

            # 2. Risk/Reward ratio weighting
            # Calculate target 3 distance over stop loss distance
            try:
                entry = cand["entry_zone"]["price"]
                sl = cand["stop_loss"]
                tp3 = cand["targets"][2]
                risk = abs(entry - sl)
                reward = abs(tp3 - entry)
                rr = reward / risk if risk > 0 else 1.0
                if rr >= 2.0:
                    score += 10.0
                elif rr >= 1.5:
                    score += 5.0
            except Exception:
                pass

            # 3. Dynamic confluence bonus
            # If strategy is GOLD_SMC_CONFLUENCE, give it extra preference since it's the premium model
            if cand["strategy_id"] == "GOLD_SMC_CONFLUENCE":
                score += 8.0

            # Cap score at 100
            score = min(score, 100.0)

            ranked_list.append({
                "candidate_id": cand["candidate_id"],
                "strategy_id": cand["strategy_id"],
                "direction": cand["direction"],
                "score": round(score, 1),
                "entry_price": cand["entry_zone"]["price"],
                "stop_loss": cand["stop_loss"],
                "target_price": cand["targets"][2],
                "confidence_pct": cand["confidence_pct"],
                "reason": cand["reason"]
            })

        # Sort by score descending
        ranked_list.sort(key=lambda x: x["score"], reverse=True)

        return {
            "ok": True,
            "instrument": instrument,
            "current_regime": current_regime,
            "competitors": ranked_list,
            "winner": ranked_list[0] if ranked_list else None,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "instrument": instrument,
            "error": str(e),
            "competitors": [],
            "winner": None,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
