"""
Additional Geometry Intelligence V2 — quality gate that validates and repairs
signal geometry AFTER the geometry engine builds it.

Detects suspicious patterns (tight SL, blocked TPs, clustered TPs, poor R:R),
repairs using existing structural data, and guarantees complete output.

Runs between geometry_engine.build_geometry() and enrich_signal() in the pipeline.
No LLM calls, no new API calls — deterministic repair from existing market data.
"""
import logging
from .board_levels import (
    _collect_zones,
    _pick_entry,
    _round,
    _round_decimals,
    display_decimals,
)
from .config import INTRADAY_TARGET_ATR, MIN_RR, EXEC_MIN_RR
from .geometry_engine import (
    _SL_BUFFER,
    _SL_NOISE_FLOOR_ATR,
    _SL_NOISE_GAP_ATR,
    _SL_STRUCT_MIN_ATR,
)

log = logging.getLogger("advanced.geometry_intelligence")

# ── Suspicious geometry thresholds (multiples of ATR) ───────────────────────
# Aligned with geometry_engine's noise-aware SL policy: the stop must be the
# tightest STRUCTURALLY DEFENSIBLE stop that survives normal market noise.
_SL_TIGHT_ATR = _SL_NOISE_FLOOR_ATR   # 0.30 — tighter than this cannot survive sweeps
_SL_WIDE_ATR  = 2.50                  # wider than this = excessive risk
_TP_CLUSTER_ATR = 0.30                # TPs closer than this = clustered
_TP_MIN_STEP  = 0.30                  # minimum step between TPs


# ═════════════════════════════════════════════════════════════════════════════
#  Suspicious Pattern Detection
# ═════════════════════════════════════════════════════════════════════════════

def _detect_suspicious_geometry(signal, snapshot, side, atr, decimals):
    """Detect suspicious geometry patterns that need repair.

    Returns list of issue descriptions (empty if geometry looks clean).
    """
    issues = []
    entry_zone = signal.get("entry_zone") or {}
    entry_high = entry_zone.get("high")
    entry_low = entry_zone.get("low")
    sl = signal.get("stop_loss")
    t1 = signal.get("target_1")
    t2 = signal.get("target_2")
    t3 = signal.get("target_3")

    # ── SL quality checks ───────────────────────────────────────────
    if sl is not None and entry_high is not None:
        if side == "buy":
            risk_dist = entry_low - sl if entry_low else 0
        else:
            risk_dist = sl - entry_high if entry_high else 0

        if risk_dist <= 0:
            issues.append("SL on wrong side of entry")
        elif risk_dist < _SL_TIGHT_ATR * atr:
            issues.append("SL suspiciously tight (%s < %s ATR)"
                          % (_round(risk_dist, decimals),
                             _round(_SL_TIGHT_ATR * atr, decimals)))
        elif risk_dist > _SL_WIDE_ATR * atr:
            issues.append("SL excessively wide (%s > %s ATR)"
                          % (_round(risk_dist, decimals),
                             _round(_SL_WIDE_ATR * atr, decimals)))

        # Noise-band check: an otherwise-reasonable stop that floats
        # materially short of the nearest valid structural invalidation is a
        # noise-stop — XAUUSD sweeps it before real invalidation is tested.
        if 0 < risk_dist < _SL_WIDE_ATR * atr:
            key_prices = sorted(
                lv["price"] for lv in (snapshot.get("key_levels") or [])
                if isinstance(lv.get("price"), (int, float)))
            zones = _collect_zones(snapshot)
            inv_level = None
            if side == "buy":
                beyond = [p for p in key_prices
                          if p < sl and (entry_low - p) >= _SL_STRUCT_MIN_ATR * atr]
                zone_bots = [lo for lo, hi, kind, zside, _ in zones
                             if zside in ("bullish",)
                             and lo < sl
                             and (entry_low - lo) >= _SL_STRUCT_MIN_ATR * atr]
                pool = beyond + zone_bots
                if pool:
                    inv_level = max(pool)   # nearest valid invalidation below
            else:
                beyond = [p for p in key_prices
                          if p > sl and (p - entry_high) >= _SL_STRUCT_MIN_ATR * atr]
                zone_tops = [hi for lo, hi, kind, zside, _ in zones
                             if zside in ("bearish",)
                             and hi > sl
                             and (hi - entry_high) >= _SL_STRUCT_MIN_ATR * atr]
                pool = beyond + zone_tops
                if pool:
                    inv_level = min(pool)   # nearest valid invalidation above

            if inv_level is not None:
                shortfall = ((sl - inv_level) if side == "buy"
                             else (inv_level - sl))
                if shortfall > _SL_NOISE_GAP_ATR * atr:
                    issues.append(
                        "SL inside noise band — %.2f×ATR short of structural "
                        "invalidation %s"
                        % (round(shortfall / atr, 2),
                           _round(inv_level, decimals)))

    # ── TP quality checks ───────────────────────────────────────────
    tps = [t for t in [t1, t2, t3] if t is not None]
    if len(tps) >= 2:
        # Check for clustering
        for i in range(len(tps) - 1):
            gap = abs(tps[i] - tps[i + 1])
            if gap < _TP_CLUSTER_ATR * atr:
                issues.append("T_%d and T_%d clustered (%s apart, < %s ATR)"
                              % (i + 1, i + 2,
                                 _round(gap, decimals),
                                 _round(_TP_CLUSTER_ATR * atr, decimals)))
                break

    # ── R:R check ───────────────────────────────────────────────────
    rr_str = signal.get("reward_risk")
    if rr_str and isinstance(rr_str, str) and ":" in rr_str:
        try:
            rr_val = float(rr_str.split(":")[1])
            if rr_val < MIN_RR:
                issues.append("R:R %.2f below minimum %.1f" % (rr_val, MIN_RR))
        except (ValueError, IndexError):
            pass
    elif signal.get("rr_value") is not None:
        rr_val = signal["rr_value"]
        if rr_val < MIN_RR:
            issues.append("R:R %.2f below minimum %.1f" % (rr_val, MIN_RR))

    # ── TP obstruction check ────────────────────────────────────────
    if entry_high is not None:
        zones = _collect_zones(snapshot)
        for label, tp_val in [("T1", t1), ("T2", t2), ("T3", t3)]:
            if tp_val is None:
                continue
            entry_ref = entry_low if side == "sell" else entry_high
            if _check_target_obstruction(tp_val, side, entry_ref, zones):
                issues.append("%s (%s) blocked by opposing structure"
                              % (label, _round(tp_val, decimals)))

    return issues


def _check_target_obstruction(tp_price, side, entry_price, zones):
    """Check if an opposing HTF structure sits between entry and target.

    For BUY: bearish zone between entry_high and tp_price blocks it.
    For SELL: bullish zone between tp_price and entry_low blocks it.

    Returns True if obstructed.
    """
    if tp_price is None or entry_price is None:
        return False

    for lo, hi, kind, zside, tf in zones:
        if side == "buy" and zside in ("bearish",):
            if entry_price < lo and hi < tp_price:
                return True
        elif side == "sell" and zside in ("bullish",):
            if tp_price < lo and hi < entry_price:
                return True
    return False


# ═════════════════════════════════════════════════════════════════════════════
#  Repair Functions
# ═════════════════════════════════════════════════════════════════════════════

def _repair_sl(signal, snapshot, side, entry_low, entry_high, atr, decimals):
    """Repair SL that is too tight, too wide, on the wrong side, or floating
    inside the noise band ahead of genuine structural invalidation.

    Re-anchors to the NEAREST noise-defensible structural level — never
    blindly to the widest one.  A candidate level only hosts a stop when it
    sits at least ``_SL_STRUCT_MIN_ATR`` beyond entry; closer levels are
    skipped so the repair cannot recreate a noise-stop.

    Returns list of repair actions taken.
    """
    issues = []
    sl = signal.get("stop_loss")
    if sl is None:
        return issues

    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or []))
    zones = _collect_zones(snapshot)

    if side == "buy":
        risk_dist = entry_low - sl if entry_low else 0
    else:
        risk_dist = sl - entry_high if entry_high else 0

    needs_repair = False
    if risk_dist <= 0:
        needs_repair = True
    elif risk_dist < _SL_TIGHT_ATR * atr:
        needs_repair = True
    elif risk_dist > _SL_WIDE_ATR * atr:
        needs_repair = True

    # Noise-band: an otherwise-reasonable stop that floats materially short
    # of genuine structural invalidation still needs repair — XAUUSD sweeps
    # it before real invalidation is tested (mirrors the engine-side guard,
    # so a noise-stop cannot slip through whichever layer sees it first).
    if not needs_repair and 0 < risk_dist < _SL_WIDE_ATR * atr:
        if side == "buy":
            beyond = [p for p in key_prices
                      if p < sl and (entry_low - p) >= _SL_STRUCT_MIN_ATR * atr]
            zone_edges = [
                lo for lo, hi, kind, zside, _ in zones
                if zside in ("bullish",) and lo < sl
                and (entry_low - lo) >= _SL_STRUCT_MIN_ATR * atr]
            pool = beyond + zone_edges
            inv_level = max(pool) if pool else None
            shortfall = (sl - inv_level) if inv_level is not None else 0
        else:
            beyond = [p for p in key_prices
                      if p > sl and (p - entry_high) >= _SL_STRUCT_MIN_ATR * atr]
            zone_edges = [
                hi for lo, hi, kind, zside, _ in zones
                if zside in ("bearish",) and hi > sl
                and (hi - entry_high) >= _SL_STRUCT_MIN_ATR * atr]
            pool = beyond + zone_edges
            inv_level = min(pool) if pool else None
            shortfall = (inv_level - sl) if inv_level is not None else 0
        if inv_level is not None and shortfall > _SL_NOISE_GAP_ATR * atr:
            needs_repair = True

    if not needs_repair:
        return issues

    # Find nearest noise-defensible structural level on the correct side
    if side == "buy":
        # Need SL below entry_low, far enough beyond entry to survive sweeps
        below = [p for p in key_prices
                 if p < entry_low - _SL_STRUCT_MIN_ATR * atr]
        # Also check FVG/OB zone bottoms
        zone_bots = [
            lo for lo, hi, kind, zside, _ in zones
            if zside in ("bullish",) and lo < entry_low - _SL_STRUCT_MIN_ATR * atr]
        candidates = below + zone_bots
        if candidates:
            best = max(candidates)  # nearest defensible below entry
            new_sl = _round(best - _SL_BUFFER * atr, decimals)
            issues.append(
                "SL repaired: re-anchored to noise-defensible structural "
                "level %s" % new_sl)
            signal["stop_loss"] = new_sl
        else:
            # ATR fallback
            new_sl = _round(entry_low - 0.65 * atr, decimals)
            issues.append("SL repaired: ATR fallback (no structural level found)")
            signal["stop_loss"] = new_sl
    else:
        above = [p for p in key_prices
                 if p > entry_high + _SL_STRUCT_MIN_ATR * atr]
        zone_tops = [
            hi for lo, hi, kind, zside, _ in zones
            if zside in ("bearish",) and hi > entry_high + _SL_STRUCT_MIN_ATR * atr]
        candidates = above + zone_tops
        if candidates:
            best = min(candidates)  # nearest defensible above entry
            new_sl = _round(best + _SL_BUFFER * atr, decimals)
            issues.append(
                "SL repaired: re-anchored to noise-defensible structural "
                "level %s" % new_sl)
            signal["stop_loss"] = new_sl
        else:
            new_sl = _round(entry_high + 0.65 * atr, decimals)
            issues.append("SL repaired: ATR fallback (no structural level found)")
            signal["stop_loss"] = new_sl

    return issues


def _repair_clustered_tps(signal, snapshot, side, entry_low, entry_high,
                          atr, decimals, board=None):
    """Space out clustered TPs using structural levels or ATR extensions.

    Returns list of repair actions taken.
    """
    issues = []
    t1 = signal.get("target_1")
    t2 = signal.get("target_2")
    t3 = signal.get("target_3")
    tps = [t1, t2, t3]
    if sum(1 for t in tps if t is not None) < 2:
        return issues

    # Check for clustering
    vals = [t for t in tps if t is not None]
    clustered = False
    for i in range(len(vals) - 1):
        if abs(vals[i] - vals[i + 1]) < _TP_CLUSTER_ATR * atr:
            clustered = True
            break

    if not clustered:
        return issues

    # Intraday cap check
    tf = (board or {}).get("chart_timeframe", "")
    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h", "")
    cap = INTRADAY_TARGET_ATR * atr if intraday else None

    # Repair: space out using structural data
    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or []))
    zones = _collect_zones(snapshot)

    if side == "buy":
        above = [p for p in key_prices if p > entry_high]
        if cap:
            above = [p for p in above if p - entry_high < cap]
        liq = (snapshot.get("liquidity") or {}).get("nearest_above")
        if liq and liq > entry_high:
            if not cap or liq - entry_high < cap:
                above.append(liq)
        above = sorted(set(above))

        if len(above) >= 3:
            signal["target_1"] = above[0]
            signal["target_2"] = above[1]
            signal["target_3"] = above[2]
            issues.append("TPs repaired: spaced using 3 structural levels")
        else:
            # Use ATR spacing
            signal["target_1"] = _round(entry_high + 1.0 * atr, decimals)
            signal["target_2"] = _round(entry_high + 1.8 * atr, decimals)
            signal["target_3"] = _round(entry_high + 2.5 * atr, decimals)
            if cap:
                if signal["target_1"] - entry_high > cap:
                    signal["target_1"] = _round(entry_high + cap, decimals)
                if signal["target_2"] - entry_high > cap:
                    signal["target_2"] = _round(entry_high + cap, decimals)
                if signal["target_3"] - entry_high > cap:
                    signal["target_3"] = _round(entry_high + cap, decimals)
            issues.append("TPs repaired: spaced using ATR extensions")
    else:
        below = [p for p in key_prices if p < entry_low]
        if cap:
            below = [p for p in below if entry_low - p < cap]
        liq = (snapshot.get("liquidity") or {}).get("nearest_below")
        if liq and liq < entry_low:
            if not cap or entry_low - liq < cap:
                below.append(liq)
        below = sorted(set(below), reverse=True)

        if len(below) >= 3:
            signal["target_1"] = below[0]
            signal["target_2"] = below[1]
            signal["target_3"] = below[2]
            issues.append("TPs repaired: spaced using 3 structural levels")
        else:
            signal["target_1"] = _round(entry_low - 1.0 * atr, decimals)
            signal["target_2"] = _round(entry_low - 1.8 * atr, decimals)
            signal["target_3"] = _round(entry_low - 2.5 * atr, decimals)
            if cap:
                if entry_low - signal["target_1"] > cap:
                    signal["target_1"] = _round(entry_low - cap, decimals)
                if entry_low - signal["target_2"] > cap:
                    signal["target_2"] = _round(entry_low - cap, decimals)
                if entry_low - signal["target_3"] > cap:
                    signal["target_3"] = _round(entry_low - cap, decimals)
            issues.append("TPs repaired: spaced using ATR extensions")

    return issues


def _repair_rr(signal, snapshot, side, entry_low, entry_high, atr, decimals, board=None):
    """Attempt to improve R:R when below MIN_RR.

    Strategy: tighten SL (closer to structure) or extend TP1 (next structural
    level).  Only acts if both SL and TP1 exist.

    Returns list of repair actions taken.
    """
    issues = []
    sl = signal.get("stop_loss")
    t1 = signal.get("target_1")
    if sl is None or t1 is None:
        return issues

    # Check current R:R
    if side == "buy":
        risk = entry_high - sl if entry_high else 0
        reward = t1 - entry_high if entry_high else 0
    else:
        risk = sl - entry_low if entry_low else 0
        reward = entry_low - t1 if entry_low else 0

    if risk <= 0:
        return issues

    rr_val = reward / risk
    if rr_val >= MIN_RR:
        return issues

    # Intraday cap check
    tf = (board or {}).get("chart_timeframe", "")
    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h", "")
    cap = INTRADAY_TARGET_ATR * atr if intraday else None

    # Try tightening SL first (move closer to entry, but still structural).
    # Noise-aware: a tightened stop must keep at least _SL_NOISE_FLOOR_ATR of
    # risk distance — R:R improvement never justifies recreating a noise-stop.
    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or []))
    zones = _collect_zones(snapshot)
    min_risk = _SL_NOISE_FLOOR_ATR * atr

    if side == "buy":
        # Find a tighter structural SL (closer to entry_low) that stays
        # outside the sweep-noise floor
        above_sl = [p for p in key_prices
                    if sl < p < entry_low and (entry_low - p) >= min_risk]
        zone_bots = sorted(
            [lo for lo, hi, kind, zside, _ in zones
             if zside in ("bullish",) and sl < lo < entry_low
             and (entry_low - lo) >= min_risk])
        tighter_options = sorted(set(above_sl + zone_bots), reverse=True)
        if tighter_options:
            new_sl = _round(tighter_options[0] - _SL_BUFFER * atr, decimals)
            new_risk = entry_high - new_sl if entry_high else 0
            if new_risk > 0:
                new_rr = reward / new_risk
                if new_rr >= MIN_RR:
                    signal["stop_loss"] = new_sl
                    issues.append("SL tightened to %s for R:R improvement (%.2f→%.2f)"
                                  % (new_sl, rr_val, new_rr))
                    return issues
    else:
        below_sl = [p for p in key_prices
                    if entry_high < p < sl and (p - entry_high) >= min_risk]
        zone_tops = sorted(
            [hi for lo, hi, kind, zside, _ in zones
             if zside in ("bearish",) and entry_high < hi < sl
             and (hi - entry_high) >= min_risk])
        tighter_options = sorted(set(below_sl + zone_tops))
        if tighter_options:
            new_sl = _round(tighter_options[0] + _SL_BUFFER * atr, decimals)
            new_risk = new_sl - entry_low if entry_low else 0
            if new_risk > 0:
                new_rr = reward / new_risk
                if new_rr >= MIN_RR:
                    signal["stop_loss"] = new_sl
                    issues.append("SL tightened to %s for R:R improvement (%.2f→%.2f)"
                                  % (new_sl, rr_val, new_rr))
                    return issues

    # If tightening SL didn't work, try extending TP1.
    _cluster = _TP_CLUSTER_ATR * atr
    liq_above = (snapshot.get("liquidity") or {}).get("nearest_above")
    liq_below = (snapshot.get("liquidity") or {}).get("nearest_below")

    def _advance(pool, ref, direction):
        """Next structural level beyond ``ref`` (+cluster clearance), or an
        ATR step when structure is sparse. direction=+1 buy / −1 sell."""
        clear = ref + direction * _cluster
        if direction > 0:
            cands = sorted(p for p in pool if p > clear)
        else:
            cands = sorted((p for p in pool if p < clear), reverse=True)
        val = (_round(cands[0], decimals) if cands
               else _round(ref + direction * atr, decimals))
        if cap:
            entry_ref = entry_high if direction > 0 else entry_low
            if direction > 0:
                if val - entry_ref > cap:
                    val = _round(entry_ref + cap, decimals)
            else:
                if entry_ref - val > cap:
                    val = _round(entry_ref - cap, decimals)
        return val

    if side == "buy":
        above_t1 = [p for p in key_prices if p > t1]
        if liq_above and liq_above > t1:
            above_t1.append(liq_above)
        entry_ref = entry_high if entry_high is not None else entry_low
        if entry_ref is not None:
            _atr_ext = [entry_ref + _round(m * atr, decimals)
                        for m in (1.0, 1.5, 2.0, 2.5)]
            above_t1.extend([_p for _p in _atr_ext if _p > t1])
        if cap:
            above_t1 = [p for p in above_t1 if p - entry_ref < cap]
        for new_t1 in sorted(set(above_t1)):
            new_risk = entry_high - sl if entry_high else 0
            new_reward = new_t1 - entry_high if entry_high else 0
            if new_risk <= 0 or new_reward <= 0:
                continue
            new_rr = new_reward / new_risk
            if new_rr < MIN_RR:
                continue
            signal["target_1"] = new_t1
            # Cascade TP2/TP3 forward when the extension crowds them
            t2v = signal.get("target_2")
            if t2v is not None and (t2v - new_t1) < _cluster:
                nt2 = _advance(key_prices, new_t1, +1)
                signal["target_2"] = nt2
                issues.append("T2 advanced to %s to keep ladder spacing "
                              "after T1 extension" % nt2)
                t3v = signal.get("target_3")
                if t3v is not None and (nt2 - t3v) > -_cluster:
                    nt3 = _advance(key_prices, nt2, +1)
                    signal["target_3"] = nt3
                    issues.append("T3 advanced to %s to keep ladder spacing"
                                  % nt3)
            issues.append("T1 extended to %s for R:R improvement (%.2f→%.2f)"
                          % (_round(new_t1, decimals), rr_val, new_rr))
            return issues
    else:
        below_t1 = [p for p in key_prices if p < t1]
        if liq_below and liq_below < t1:
            below_t1.append(liq_below)
        entry_ref = entry_low if entry_low is not None else entry_high
        if entry_ref is not None:
            _atr_ext = [entry_ref - _round(m * atr, decimals)
                        for m in (1.0, 1.5, 2.0, 2.5)]
            below_t1.extend([_p for _p in _atr_ext if _p < t1])
        if cap:
            below_t1 = [p for p in below_t1 if entry_ref - p < cap]
        for new_t1 in sorted(set(below_t1), reverse=True):
            new_risk = sl - entry_low if entry_low else 0
            new_reward = entry_low - new_t1 if entry_low else 0
            if new_risk <= 0 or new_reward <= 0:
                continue
            new_rr = new_reward / new_risk
            if new_rr < MIN_RR:
                continue
            signal["target_1"] = new_t1
            # Cascade TP2/TP3 forward (downward) when the extension crowds them
            t2v = signal.get("target_2")
            if t2v is not None and (new_t1 - t2v) < _cluster:
                nt2 = _advance(key_prices, new_t1, -1)
                signal["target_2"] = nt2
                issues.append("T2 advanced to %s to keep ladder spacing "
                              "after T1 extension" % nt2)
                t3v = signal.get("target_3")
                if t3v is not None and (t3v - nt2) > -_cluster:
                    nt3 = _advance(key_prices, nt2, -1)
                    signal["target_3"] = nt3
                    issues.append("T3 advanced to %s to keep ladder spacing"
                                  % nt3)
            issues.append("T1 extended to %s for R:R improvement (%.2f→%.2f)"
                          % (_round(new_t1, decimals), rr_val, new_rr))
            return issues

    return issues


def _recalculate_rr(signal, side, entry_low, entry_high, atr, decimals):
    """Recalculate R:R from current signal geometry.

    For BUY:  entry = entry_high, risk = entry_high - SL, reward = TP1 - entry_high
    For SELL: entry = entry_low,  risk = SL - entry_low,  reward = entry_low - TP1
    """
    sl = signal.get("stop_loss")
    t1 = signal.get("target_1")

    if side == "buy":
        entry = entry_high
    else:
        entry = entry_low

    if entry is None or sl is None or t1 is None:
        signal["reward_risk"] = None
        signal["rr_value"] = None
        signal["rr_ok"] = False
        signal["exec_rr_ok"] = False
        return

    risk = abs(entry - sl)
    reward = abs(t1 - entry)
    if risk <= 0:
        signal["reward_risk"] = None
        signal["rr_value"] = None
        signal["rr_ok"] = False
        signal["exec_rr_ok"] = False
        return

    rr_val = round(reward / risk, 2)
    signal["reward_risk"] = "1:%s" % rr_val
    signal["rr_value"] = rr_val
    signal["rr_ok"] = rr_val >= MIN_RR
    signal["exec_rr_ok"] = rr_val >= EXEC_MIN_RR


def ensure_complete_geometry(signal, snapshot, board, side, atr, decimals):
    """Final fallback: guarantee every directional signal has complete geometry.

    If repair failed to produce complete levels, use ATR-based defaults.
    This is the absolute last resort — it should rarely fire.
    """
    entry_zone = signal.get("entry_zone") or {}
    entry_high = entry_zone.get("high")
    entry_low = entry_zone.get("low")
    sl = signal.get("stop_loss")
    t1 = signal.get("target_1")
    t2 = signal.get("target_2")
    t3 = signal.get("target_3")
    price = snapshot.get("live_price")

    if not price or not atr or atr <= 0:
        return []

    issues = []

    # Fill missing entry
    if entry_high is None or entry_low is None:
        signal["entry_zone"] = {"low": _round(price, decimals),
                                "high": _round(price, decimals)}
        issues.append("entry_zone fallback to market price")
        entry_high = entry_low = price

    # Fill missing SL
    if sl is None:
        if side == "buy":
            signal["stop_loss"] = _round(entry_low - 0.65 * atr, decimals)
        else:
            signal["stop_loss"] = _round(entry_high + 0.65 * atr, decimals)
        issues.append("SL fallback: 0.65×ATR from entry")
        sl = signal["stop_loss"]

    # Fill missing TPs
    if t1 is None:
        if side == "buy":
            t1 = _round(entry_high + 1.2 * atr, decimals)
        else:
            t1 = _round(entry_low - 1.2 * atr, decimals)
        signal["target_1"] = t1
        issues.append("T1 fallback: 1.2×ATR from entry")
    if t2 is None:
        if side == "buy":
            t2 = _round(entry_high + 2.0 * atr, decimals)
        else:
            t2 = _round(entry_low - 2.0 * atr, decimals)
        signal["target_2"] = t2
        issues.append("T2 fallback: 2.0×ATR from entry")
    if t3 is None:
        if side == "buy":
            t3 = _round(entry_high + 2.5 * atr, decimals)
        else:
            t3 = _round(entry_low - 2.5 * atr, decimals)
        signal["target_3"] = t3
        issues.append("T3 fallback: 2.5×ATR from entry")

    return issues


# ═════════════════════════════════════════════════════════════════════════════
#  Top-level: validate_and_repair
# ═════════════════════════════════════════════════════════════════════════════

def validate_and_repair(signal, snapshot, board):
    """Validate signal geometry quality and repair issues.

    This is the quality gate between geometry_engine and scoring.
    It detects suspicious patterns, repairs where possible, and guarantees
    complete geometry output.

    Parameters
    ----------
    signal : dict
        Signal with geometry applied (after geometry_engine.build_geometry).
    snapshot : dict
        Indicator snapshot with FVG, OB, key_levels, liquidity, ATR, structure.
    board : dict | None
        Signal Board data.

    Returns
    -------
    (signal, issues, repaired) : (dict, list[str], bool)
        signal: the signal dict with repaired geometry (mutated in-place).
        issues: list of all issues detected and repair actions taken.
        repaired: True if any repairs were made.
    """
    all_issues = []
    repaired = False

    # Only process directional signals
    bias = signal.get("bias")
    if bias not in ("long", "short"):
        return signal, all_issues, repaired

    side = "buy" if bias == "long" else "sell"

    price = snapshot.get("live_price")
    atr = board.get("atr") if board else None
    if not price or not atr or atr <= 0:
        return signal, all_issues, repaired

    decimals = display_decimals(price, 2)

    entry_zone = signal.get("entry_zone") or {}
    entry_high = entry_zone.get("high")
    entry_low = entry_zone.get("low")
    if entry_high is None or entry_low is None:
        return signal, all_issues, repaired

    # ── Step 1: Detect suspicious patterns ──────────────────────────
    detection_issues = _detect_suspicious_geometry(
        signal, snapshot, side, atr, decimals)
    all_issues.extend(detection_issues)

    # ── Step 2: Repair SL if suspicious ─────────────────────────────
    sl_repairs = _repair_sl(signal, snapshot, side, entry_low, entry_high,
                            atr, decimals)
    if sl_repairs:
        all_issues.extend(sl_repairs)
        repaired = True
    # ── Step 3: Repair clustered TPs ────────────────────────────────
    tp_repairs = _repair_clustered_tps(
        signal, snapshot, side, entry_low, entry_high, atr, decimals, board=board)
    if tp_repairs:
        all_issues.extend(tp_repairs)
        repaired = True
    # ── Step 4: Repair R:R ──────────────────────────────────────────
    rr_repairs = _repair_rr(signal, snapshot, side, entry_low, entry_high,
                            atr, decimals, board=board)
    if rr_repairs:
        all_issues.extend(rr_repairs)
        repaired = True

    # ── Step 5: Recalculate R:R after all repairs ───────────────────
    _recalculate_rr(signal, side, entry_low, entry_high, atr, decimals)

    # ── Step 6: Final guarantee — complete geometry ──────────────────
    completeness_issues = ensure_complete_geometry(
        signal, snapshot, board, side, atr, decimals)
    if completeness_issues:
        all_issues.extend(completeness_issues)
        repaired = True
        # Recalculate again after completeness fix
        _recalculate_rr(signal, side, entry_low, entry_high, atr, decimals)

    if all_issues:
        log.info("[GeometryInt] %s %s — %d issues, repaired=%s",
                 bias, side, len(all_issues), repaired)

    return signal, all_issues, repaired
