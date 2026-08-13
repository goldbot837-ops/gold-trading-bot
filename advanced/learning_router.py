"""
Statistical Self-Evolution Gate & Learning Feedback Router for GoldBot.

Prevents small trade samples (< 20 trades) from automatically rewriting live
strategy weights or agent parameters. Enforces an auditable 4-stage lifecycle:

    CANDIDATE  -->  VALIDATING  -->  APPROVED  -->  ACTIVE
                                       |
                                       v
                                    REJECTED

Only ACTIVE validated rules can alter live Signal Orchestrator or Agent Adapter parameters.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory, save_memory

log = logging.getLogger(__name__)

MIN_SAMPLE_SIZE_GATE = 20        # Minimum resolved trades required before rule activation
MIN_WINRATE_EDGE_PCT = 55.0      # Minimum win rate required to activate candidate rule


def get_learning_router_status() -> Dict[str, Any]:
    """Retrieve active learning rules, pending candidates, and gate status."""
    try:
        rules = load_memory("adv_learning_rules", [])
    except Exception:
        rules = []

    active_rules = [r for r in rules if r.get("state") == "ACTIVE"]
    validating_rules = [r for r in rules if r.get("state") in ("CANDIDATE", "VALIDATING")]

    return {
        "status": "ACTIVE" if active_rules else ("VALIDATING" if validating_rules else "IDLE"),
        "min_sample_size_required": MIN_SAMPLE_SIZE_GATE,
        "active_rules_count": len(active_rules),
        "validating_candidates_count": len(validating_rules),
        "active_rules": active_rules,
        "candidates": validating_rules,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


def submit_learning_candidate(proposed_rule: str, category: str, sample_size: int, win_rate_pct: float, details: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    Evaluate a candidate self-evolution rule against the statistical sample-size gate.
    """
    now_str = datetime.now(timezone.utc).isoformat()
    rule_id = f"rule_{int(datetime.now(timezone.utc).timestamp())}"

    # Evaluate gate condition
    if sample_size < MIN_SAMPLE_SIZE_GATE:
        state = "VALIDATING"
        stage = "SHADOW" if sample_size >= 10 else "OBSERVE"
        reason = f"Sample size ({sample_size}) below required gate floor ({MIN_SAMPLE_SIZE_GATE} trades). Kept in VALIDATING ({stage}) state."
        is_active = False
    elif win_rate_pct < MIN_WINRATE_EDGE_PCT:
        state = "REJECTED"
        stage = "REJECTED"
        reason = f"Win rate ({win_rate_pct:.1f}%) below minimum edge floor ({MIN_WINRATE_EDGE_PCT}%)."
        is_active = False
    else:
        state = "ACTIVE"
        stage = "ACTIVE"
        reason = f"Statistically validated with sample size {sample_size} >= {MIN_SAMPLE_SIZE_GATE} and win rate {win_rate_pct:.1f}% >= {MIN_WINRATE_EDGE_PCT}%."
        is_active = True

    record = {
        "rule_id": rule_id,
        "rule": proposed_rule,
        "category": category,
        "sample_size": sample_size,
        "win_rate_pct": win_rate_pct,
        "state": state,
        "stage": stage,
        "reason": reason,
        "is_active": is_active,
        "submitted_at": now_str,
        "details": details or {}
    }

    try:
        rules = load_memory("adv_learning_rules", [])
        rules.append(record)
        save_memory("adv_learning_rules", rules)
    except Exception as e:
        log.error("[LearningRouter] Failed to persist learning rule candidate: %s", e)

    log.info("[LearningRouter] Submitted candidate %s | State: %s | Reason: %s", rule_id, state, reason)
    return record
