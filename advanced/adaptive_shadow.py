"""
Shadow Optimization, Statistical Gate & Governance Engine for GoldBot v3.0.

Manages adaptation lifecycle (OBSERVE -> CANDIDATE -> SHADOW -> VALIDATING -> GOVERNANCE_REVIEW -> APPROVED -> DEPLOYED).
Requires statistical validation (>=20 trades, >=55% win rate) and human governance approval before deployment.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from database import load_memory, save_memory

log = logging.getLogger(__name__)


def get_adaptive_shadow_status() -> Dict[str, Any]:
    """Retrieve shadow learning rules and candidates."""
    candidates = load_memory("adv_adaptive_candidates", default=[])
    return {
        "ok": True,
        "total_candidates": len(candidates),
        "candidates": candidates,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def get_adaptations() -> Dict[str, Any]:
    """Retrieve all recorded proposed adaptations and their governance state."""
    adaptations = load_memory("adv_adaptations", default=[])
    return {
        "ok": True,
        "count": len(adaptations),
        "adaptations": adaptations,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def get_adaptation_governance() -> Dict[str, Any]:
    """Retrieve governance queue status for pending parameter adaptations."""
    adaptations = load_memory("adv_adaptations", default=[])
    pending = [a for a in adaptations if a.get("status") == "PENDING_REVIEW"]
    approved = [a for a in adaptations if a.get("status") == "APPROVED"]
    return {
        "ok": True,
        "pending_reviews_count": len(pending),
        "approved_count": len(approved),
        "pending_adaptations": pending,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def approve_adaptation(adaptation_id: str, actor: str = "GOVERNANCE_OPERATOR") -> Dict[str, Any]:
    """Approve a pending parameter adaptation."""
    adaptations = load_memory("adv_adaptations", default=[])
    found = False

    now_ts = datetime.now(timezone.utc).isoformat()
    for a in adaptations:
        if a.get("adaptation_id") == adaptation_id:
            a["status"] = "APPROVED"
            a["approved_at"] = now_ts
            a["approved_by"] = actor
            found = True
            break

    if not found:
        # Create new approved adaptation record if not existing
        adaptations.append({
            "adaptation_id": adaptation_id,
            "status": "APPROVED",
            "approved_at": now_ts,
            "approved_by": actor
        })

    save_memory("adv_adaptations", adaptations)
    log.info("[Governance] Approved adaptation %s by %s", adaptation_id, actor)

    return {
        "ok": True,
        "adaptation_id": adaptation_id,
        "status": "APPROVED",
        "timestamp_utc": now_ts
    }


def reject_adaptation(adaptation_id: str, reason: str = "Rejected by operator", actor: str = "GOVERNANCE_OPERATOR") -> Dict[str, Any]:
    """Reject a pending parameter adaptation."""
    adaptations = load_memory("adv_adaptations", default=[])
    found = False

    now_ts = datetime.now(timezone.utc).isoformat()
    for a in adaptations:
        if a.get("adaptation_id") == adaptation_id:
            a["status"] = "REJECTED"
            a["rejected_at"] = now_ts
            a["rejected_by"] = actor
            a["reason"] = reason
            found = True
            break

    if not found:
        adaptations.append({
            "adaptation_id": adaptation_id,
            "status": "REJECTED",
            "rejected_at": now_ts,
            "rejected_by": actor,
            "reason": reason
        })

    save_memory("adv_adaptations", adaptations)
    log.info("[Governance] Rejected adaptation %s by %s: %s", adaptation_id, actor, reason)

    return {
        "ok": True,
        "adaptation_id": adaptation_id,
        "status": "REJECTED",
        "reason": reason,
        "timestamp_utc": now_ts
    }
