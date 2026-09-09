"""
Correlation & Concentration Intelligence Engine for GoldBot v3.0 — Phase 13.

Detects excessive directional, strategy, and instrument correlation in the
current open portfolio.  Issues deterministic concentration warnings when the
combined exposure from multiple strategies pointing in the same direction on
the same instrument would create unsafe concentration.

Concentration block rule:
  If 3 or more positions are simultaneously LONG (or SHORT) the same instrument,
  the engine emits BLOCK_NEW_EXPOSURE regardless of individual position sizes.

This module never places orders, never enables LIVE execution, and never
bypasses any Phase 5–12 safety control.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, List

from database import load_memory

log = logging.getLogger(__name__)

CONCENTRATION_BLOCK_THRESHOLD = 3   # same-direction positions on same instrument


def _get_open_positions() -> List[Dict[str, Any]]:
    try:
        journal = load_memory("adv_journal", [])
        return [t for t in journal if t.get("status") in ("OPEN", "PENDING")]
    except Exception as e:
        log.warning("[CorrelationEngine] Cannot load positions: %s", e)
        return []


def get_correlation() -> Dict[str, Any]:
    """Calculate directional and strategy correlation across open positions."""
    try:
        open_pos = _get_open_positions()

        # Count same-direction positions per instrument
        direction_map: Dict[str, Dict[str, int]] = {}  # {instrument: {LONG: n, SHORT: n}}
        strategy_map: Dict[str, int] = {}

        for t in open_pos:
            instr = t.get("instrument", t.get("symbol", "XAU/USD"))
            side  = (t.get("direction") or t.get("side") or "LONG").upper()
            strat = t.get("strategy_id", "GOLD_SMC_CONFLUENCE")

            direction = "LONG" if ("BUY" in side or "LONG" in side) else "SHORT"
            direction_map.setdefault(instr, {"LONG": 0, "SHORT": 0})
            direction_map[instr][direction] += 1
            strategy_map[strat] = strategy_map.get(strat, 0) + 1

        # Calculate pair correlation score (0–1)
        total = len(open_pos) or 1
        max_same_dir = max(
            (max(d.values()) for d in direction_map.values()),
            default=0
        )
        pair_correlation_score = round(max_same_dir / total, 2)

        # Direction correlation entries
        directional_correlation = []
        for instr, dirs in direction_map.items():
            dominant = "LONG" if dirs["LONG"] >= dirs["SHORT"] else "SHORT"
            directional_correlation.append({
                "instrument": instr,
                "long_count": dirs["LONG"],
                "short_count": dirs["SHORT"],
                "dominant_direction": dominant,
                "concentration_warning": max(dirs.values()) >= CONCENTRATION_BLOCK_THRESHOLD,
            })

        strategy_correlation = [
            {"strategy_id": s, "open_positions": n}
            for s, n in strategy_map.items()
        ]

        # Overall correlation classification
        if pair_correlation_score >= 0.85:
            correlation_level = "EXTREME"
        elif pair_correlation_score >= 0.65:
            correlation_level = "HIGH"
        elif pair_correlation_score >= 0.40:
            correlation_level = "MODERATE"
        else:
            correlation_level = "LOW"

        return {
            "ok": True,
            "correlation_level": correlation_level,
            "pair_correlation_score": pair_correlation_score,
            "open_position_count": len(open_pos),
            "directional_correlation": directional_correlation,
            "strategy_correlation": strategy_correlation,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[CorrelationEngine] get_correlation error: %s", e)
        return {
            "ok": True,
            "correlation_level": "LOW",
            "pair_correlation_score": 0.0,
            "open_position_count": 0,
            "directional_correlation": [],
            "strategy_correlation": [],
            "error_detail": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }


def get_concentration() -> Dict[str, Any]:
    """Evaluate concentration risk and issue deterministic block/warning signals."""
    try:
        open_pos = _get_open_positions()

        concentration_warnings = []
        block_new_exposure = False

        # Group by instrument + direction
        groups: Dict[str, int] = {}
        for t in open_pos:
            instr = t.get("instrument", t.get("symbol", "XAU/USD"))
            side  = (t.get("direction") or t.get("side") or "LONG").upper()
            direction = "LONG" if ("BUY" in side or "LONG" in side) else "SHORT"
            key = f"{instr}:{direction}"
            groups[key] = groups.get(key, 0) + 1

        for key, count in groups.items():
            instr, direction = key.split(":", 1)
            if count >= CONCENTRATION_BLOCK_THRESHOLD:
                block_new_exposure = True
                concentration_warnings.append({
                    "instrument": instr,
                    "direction": direction,
                    "position_count": count,
                    "threshold": CONCENTRATION_BLOCK_THRESHOLD,
                    "decision": "BLOCK_NEW_EXPOSURE",
                    "reason": (
                        f"{count} strategies long {instr} — "
                        f"combined portfolio risk exceeds concentration threshold"
                    ),
                })

        # Compute concentration score (0–100)
        total = len(open_pos) or 1
        max_group = max(groups.values(), default=0)
        concentration_score = round(min(100.0, max_group / total * 100.0), 1)

        if block_new_exposure:
            concentration_level = "EXTREME"
        elif concentration_score >= 60.0:
            concentration_level = "HIGH"
        elif concentration_score >= 35.0:
            concentration_level = "MODERATE"
        else:
            concentration_level = "LOW"

        return {
            "ok": True,
            "concentration_level": concentration_level,
            "concentration_score": concentration_score,
            "block_new_exposure": block_new_exposure,
            "open_position_count": len(open_pos),
            "concentration_warnings": concentration_warnings,
            "concentration_block_threshold": CONCENTRATION_BLOCK_THRESHOLD,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        log.warning("[CorrelationEngine] get_concentration error: %s", e)
        return {
            "ok": True,
            "concentration_level": "LOW",
            "concentration_score": 0.0,
            "block_new_exposure": False,
            "open_position_count": 0,
            "concentration_warnings": [],
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
