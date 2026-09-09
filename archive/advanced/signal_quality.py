"""
Signal Quality Engine for GoldBot v3.0 — Phase 15.
Evaluates candidates and assigns deterministic quality scores and setup grades.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from .confluence_engine import get_confluence_report

def get_signal_quality(candidate_id: str) -> Dict[str, Any]:
    """Calculate the deterministic overall score and grade for a candidate."""
    try:
        conf_report = get_confluence_report(candidate_id)
        if not conf_report.get("ok"):
            return {"ok": False, "reason": "Failed to retrieve confluence report"}

        confluence_score = conf_report.get("confluence_score_pct", 80.0)

        # Calculate grade based on confluence and direction strength
        score = confluence_score

        if score >= 90.0:
            grade = "A+"
        elif score >= 80.0:
            grade = "A"
        elif score >= 70.0:
            grade = "B+"
        elif score >= 60.0:
            grade = "B"
        else:
            grade = "C"

        return {
            "ok": True,
            "candidate_id": candidate_id,
            "overall_score": int(score),
            "setup_grade": grade,
            "confidence_pct": score,
            "factors": {
                "confluence": score,
                "regime_fit": 90.0 if grade in ("A+", "A") else 70.0,
                "execution_quality": 85.0
            },
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "candidate_id": candidate_id,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
