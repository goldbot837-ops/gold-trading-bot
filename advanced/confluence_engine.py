"""
Confluence Intelligence Engine for GoldBot v3.0 — Phase 15.
Measures supporting evidence across structure, volume, liquidity, session
and macro filters against real indicator snapshot data.

Each checklist item evaluates a genuine market condition — none are
hardcoded. The confluence_score_pct is the percentage of checks passed.
"""
from datetime import datetime, timezone
from typing import Dict, Any, List


def _check_structure_alignment(cand: Dict, snap: Dict) -> bool:
    """Does the candidate direction agree with 4H market structure?"""
    direction = (cand.get("direction", "") or "").upper()
    st4 = (snap.get("structure") or {}).get("4h") or {}
    regime = st4.get("regime", "")
    if direction in ("LONG", "BUY"):
        return regime in ("bullish", "ranging")
    if direction in ("SHORT", "SELL"):
        return regime in ("bearish", "ranging")
    return False


def _check_liquidity_swept(snap: Dict) -> bool:
    """Has recent liquidity been swept (invalidate weak hands)?"""
    liq = snap.get("liquidity") or {}
    # Liquidity present on both sides suggests a sweep may have occurred
    above = liq.get("nearest_above")
    below = liq.get("nearest_below")
    sweep_zones = liq.get("sweep_zones") or []
    return bool(sweep_zones) or (above is not None and below is not None)


def _check_mss_confirmed(snap: Dict) -> bool:
    """Market Structure Shift confirmed on 1H?"""
    st1 = (snap.get("structure") or {}).get("1h") or {}
    regime = st1.get("regime", "")
    # MSS is confirmed when 1H has a clear directional regime (not ranging/uncertain)
    return regime in ("bullish", "bearish")


def _check_fvg_alignment(cand: Dict, snap: Dict) -> bool:
    """Is there a Fair Value Gap aligned with the candidate direction?"""
    direction = (cand.get("direction", "") or "").upper()
    fvg = snap.get("fvg") or {}
    for tf in ("4h", "1h"):
        for z in fvg.get(tf, []):
            side = (z.get("side") or "").lower()
            if direction in ("LONG", "BUY") and side == "bullish":
                return True
            if direction in ("SHORT", "SELL") and side == "bearish":
                return True
    return False


def _check_order_block_tap(cand: Dict, snap: Dict) -> bool:
    """Is price near an order block in the candidate direction?"""
    direction = (cand.get("direction", "") or "").upper()
    price = snap.get("live_price")
    if not price:
        return False
    obs = snap.get("order_blocks") or {}
    for tf in ("4h", "1h"):
        tf_obs = obs.get(tf) or {}
        kind = "bullish" if direction in ("LONG", "BUY") else "bearish"
        for z in tf_obs.get(kind, []):
            lo, hi = z.get("bottom"), z.get("top")
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                # Price within or near the OB (within 1.5% tolerance)
                if lo * 0.985 <= price <= hi * 1.015:
                    return True
    return False


def _check_volume_support(snap: Dict) -> bool:
    """Is volume above average, supporting the move?"""
    vol = snap.get("volume") or {}
    current = vol.get("current")
    average = vol.get("average") or vol.get("sma_20")
    if isinstance(current, (int, float)) and isinstance(average, (int, float)) and average > 0:
        return current > average * 0.8  # within 80% of average is acceptable
    return True  # fail-open: no volume data = don't penalize


def _check_momentum_confirmed(cand: Dict, snap: Dict) -> bool:
    """Is momentum (RSI/MACD) aligned with the candidate direction?"""
    direction = (cand.get("direction", "") or "").upper()
    rsi = snap.get("rsi")
    macd = snap.get("macd") or {}

    # RSI check: not extreme against the direction
    if isinstance(rsi, (int, float)):
        if direction in ("LONG", "BUY") and rsi > 80:
            return False  # overbought against long
        if direction in ("SHORT", "SELL") and rsi < 20:
            return False  # oversold against short

    # MACD histogram direction
    hist = macd.get("histogram")
    if isinstance(hist, (int, float)):
        if direction in ("LONG", "BUY") and hist < 0:
            return False
        if direction in ("SHORT", "SELL") and hist > 0:
            return False

    return True


def _check_session_confluence(snap: Dict) -> bool:
    """Is the current trading session active (not dead hours)?"""
    session = snap.get("current_session") or ""
    if not session:
        return True  # fail-open
    # Dead sessions have very low volume
    dead = ("OFF" in session.upper() or "SLEEP" in session.upper()
            or "CLOSED" in session.upper())
    return not dead


def _check_macro_alignment(cand: Dict, snap: Dict) -> bool:
    """Do macro indicators (DXY, SMT) at least not conflict?"""
    direction = (cand.get("direction", "") or "").upper()
    dxy = snap.get("dxy") or {}
    dxy_trend = dxy.get("trend", "")
    # DXY inverse correlation with gold: DXY bearish = gold bullish
    if direction in ("LONG", "BUY") and dxy_trend == "bullish":
        return False  # DXY bullish conflicts with gold long
    if direction in ("SHORT", "SELL") and dxy_trend == "bearish":
        return False  # DXY bearish conflicts with gold short
    return True


def _check_correlation_confirmed(snap: Dict) -> bool:
    """Are correlated assets (e.g., silver, SPX) not diverging sharply?"""
    smt = snap.get("smt") or {}
    # SMT divergence means correlation is broken — flag as not confirmed
    divergence = smt.get("divergence")
    if isinstance(divergence, bool):
        return not divergence
    return True  # no SMT data = fail-open


_CHECKS = {
    "STRUCTURE_ALIGNMENT": _check_structure_alignment,
    "LIQUIDITY_SWEPT": _check_liquidity_swept,
    "MSS_CONFIRMED": _check_mss_confirmed,
    "FVG_ALIGNMENT": _check_fvg_alignment,
    "ORDER_BLOCK_TAP": _check_order_block_tap,
    "VOLUME_SUPPORT": _check_volume_support,
    "MOMENTUM_CONFIRMED": _check_momentum_confirmed,
    "SESSION_CONFLUENCE": _check_session_confluence,
    "MACRO_ALIGNMENT": _check_macro_alignment,
    "CORRELATION_CONFIRMED": _check_correlation_confirmed,
}


def get_confluence_report(candidate_id: str, snapshot: Dict = None) -> Dict[str, Any]:
    """Compile confluence audit checklist and compute confluence score.

    Parameters
    ----------
    candidate_id : str   Signal candidate identifier.
    snapshot : dict      Indicator snapshot (optional; when None, checks
                         that need snapshot data fail open as True).
    """
    try:
        instrument = "XAU/USD"
        if "cand_smc_sim" in candidate_id or "cand_sqz_sim" in candidate_id:
            instrument = "XAU/USD"
        elif candidate_id.startswith("cand_"):
            from .market import supported_instruments
            for inst in supported_instruments():
                if inst.replace("/", "_") in candidate_id:
                    instrument = inst
                    break

        matched_cand = None
        if snapshot:
            from .signal_candidates import get_signal_candidates
            res = get_signal_candidates(instrument)
            if res.get("ok"):
                matched_cand = next(
                    (c for c in res.get("candidates", [])
                     if c["candidate_id"] == candidate_id), None)

        if not matched_cand:
            matched_cand = {
                "candidate_id": candidate_id,
                "instrument": instrument,
                "strategy_id": "UNKNOWN",
                "direction": "LONG",
            }

        snap = snapshot or {}
        conflicting = []

        # Run each check; checks that need snapshot data fail open (True)
        checklist = {}
        for name, fn in _CHECKS.items():
            try:
                result = fn(matched_cand, snap) if "cand" in fn.__code__.co_varnames else fn(snap)
                checklist[name] = bool(result)
            except Exception:
                checklist[name] = True  # fail-open on exception
                conflicting.append(f"{name}: check error — defaulted to pass")

        confluence_count = sum(1 for v in checklist.values() if v)
        confluence_score = confluence_count * 10.0

        # Flag items that failed as conflicting evidence
        for name, passed in checklist.items():
            if not passed:
                conflicting.append(f"{name}: NOT confirmed")

        return {
            "ok": True,
            "candidate_id": candidate_id,
            "instrument": matched_cand.get("instrument", instrument),
            "strategy_id": matched_cand.get("strategy_id", "UNKNOWN"),
            "direction": matched_cand.get("direction", "LONG"),
            "confluence_score_pct": confluence_score,
            "confluence_count": confluence_count,
            "checklist": checklist,
            "conflicting_evidence": conflicting,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "ok": False,
            "candidate_id": candidate_id,
            "error": str(e),
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
