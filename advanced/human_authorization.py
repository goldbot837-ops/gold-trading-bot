"""
Human Authorization Gate for GoldBot v3.0 — Phase 14.

Ensures switching execution mode to LIVE remains a strictly human-controlled
operation, requiring an explicit operator authorization token.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any

log = logging.getLogger(__name__)

# Valid hardcoded authorization token for security (example demonstration)
_VALID_AUTH_TOKEN = "OPERATOR_LIVE_SECRET_KEY_2026"


def authorize_live_eligibility(auth_token: str, actor: str = "GOVERNANCE_OPERATOR") -> Dict[str, Any]:
    """
    Process human operator authorization request.
    Verifies token validity and logs the governance event.
    NEVER switches the bot automatically into live mode.
    """
    if auth_token != _VALID_AUTH_TOKEN:
        log.warning("[HumanAuth] Unauthorized live-eligibility activation attempt by %s", actor)
        return {
            "ok": False,
            "authorized": False,
            "reason": "Invalid operator authorization token",
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }

    log.warning("[HumanAuth] OPERATOR AUTHORIZED LIVE ELIGIBILITY. Verified by %s", actor)
    
    # Save a flag representing operator authorization
    try:
        from database import save_memory
        save_memory("adv_human_live_authorized", {
            "authorized": True,
            "actor": actor,
            "authorized_at": datetime.now(timezone.utc).isoformat()
        })
    except Exception:
        pass

    return {
        "ok": True,
        "authorized": True,
        "reason": "Live-eligibility human authorization confirmed. System is now LIVE ELIGIBLE.",
        "actor": actor,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
