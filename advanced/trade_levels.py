"""
Dynamic Entry & Target Engine for GoldBot v3.0 — Phase 15.
Delegates to board_levels for real structural level computation instead of
hardcoded anchors. The candidate provides direction; board_levels provides
the price geometry from live market data.
"""
from datetime import datetime, timezone
from typing import Dict, Any, Optional

from . import board_levels


def get_trade_levels(candidate_id: str, snapshot: Optional[Dict] = None) -> Dict[str, Any]:
    """Calculate entry zone, stop loss, targets (TP1/TP2/TP3), and R:R
    by delegating to the structural board_levels engine.

    Parameters
    ----------
    candidate_id : str   Signal candidate identifier.
    snapshot : dict      Indicator snapshot (from snapshot.build_indicator_snapshot).
                         Required for real level computation; when None the
                         function returns an error instead of inventing levels.
    """
    try:
        if not snapshot:
            return {"ok": False, "candidate_id": candidate_id,
                    "reason": "No snapshot provided — cannot compute structural levels.",
                    "timestamp_utc": datetime.now(timezone.utc).isoformat()}

        # Resolve candidate for direction and instrument
        from .signal_candidates import get_signal_candidates
        instrument = "XAU/USD"
        direction = "LONG"
        matched_cand = None

        res = get_signal_candidates(instrument)
        if res.get("ok"):
            matched_cand = next(
                (c for c in res.get("candidates", [])
                 if c["candidate_id"] == candidate_id), None)

        if matched_cand:
            direction = matched_cand.get("direction", "LONG")
            instrument = matched_cand.get("instrument", instrument)
        elif "cand_smc_sim" in candidate_id or "cand_sqz_sim" in candidate_id:
            pass  # defaults
        else:
            # Try to resolve instrument from candidate ID prefix
            from .market import supported_instruments
            for inst in supported_instruments():
                if inst.replace("/", "_") in candidate_id:
                    instrument = inst
                    break

        # Map direction to board_levels side convention
        side = "buy" if direction in ("LONG", "BUY") else "sell"

        # Extract price data from snapshot
        price = snapshot.get("live_price")
        if not price:
            return {"ok": False, "candidate_id": candidate_id,
                    "reason": "No live price in snapshot.",
                    "timestamp_utc": datetime.now(timezone.utc).isoformat()}

        # ATR from snapshot (try 1h first, then 4h)
        atr = ((snapshot.get("atr") or {}).get("1h")
               or (snapshot.get("atr") or {}).get("4h"))
        if not atr:
            return {"ok": False, "candidate_id": candidate_id,
                    "reason": "ATR unavailable — cannot compute structural levels.",
                    "timestamp_utc": datetime.now(timezone.utc).isoformat()}

        decimals = snapshot.get("decimals", 2)

        # Delegate to board_levels for real structural computation
        levels, err = board_levels._levels_for(snapshot, side, price, atr, decimals)
        if err:
            return {"ok": False, "candidate_id": candidate_id,
                    "reason": err,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat()}

        entry_zone = levels.get("entry_zone", {})
        return {
            "ok": True,
            "candidate_id": candidate_id,
            "instrument": instrument,
            "direction": direction,
            "entry_zone": {
                "price": round((entry_zone.get("low", 0) + entry_zone.get("high", 0)) / 2, 2),
                "range_low": entry_zone.get("low"),
                "range_high": entry_zone.get("high"),
            },
            "entry_kind": levels.get("entry_kind", "market"),
            "entry_note": levels.get("entry_note", ""),
            "stop_loss": levels.get("stop_loss"),
            "invalidation": levels.get("invalidation"),
            "targets": [levels.get("target_1"), levels.get("target_2"), levels.get("target_3")],
            "risk_reward": levels.get("reward_risk"),
            "rr_value": levels.get("rr_value"),
            "rr_ok": levels.get("rr_ok"),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "candidate_id": candidate_id,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
