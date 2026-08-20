"""
Signal Geometry Engine V2 — structural entry, SL anchoring, obstruction-aware
target mapping, and real-time geometry reconstruction.

Runs deterministically from the existing snapshot data (FVG, OB, key_levels,
liquidity, ATR, structure) — no LLM calls, no new API calls.  Sits between
merge_board and enrich_signal in the pipeline so every directional signal
arrives at scoring with internally consistent Entry + SL + TP1/2/3 + R:R.

Architecture (three sub-components executed sequentially):
  1. Structural Entry & Invalidation — anchor entry to FVG/OB, anchor SL to
     genuine structural invalidation (key level > FVG/OB edge > ATR buffer).
  2. Obstruction & Target Mapping — build TP1/2/3 from liquidity / key levels,
     check for opposing HTF structure blocking each target.
  3. Real-Time Geometry Reconstruction — repair inconsistencies, recalculate
     R:R, guarantee complete output.
"""
import logging
from .board_levels import (
    _collect_zones,
    _pick_entry,
    _round,
    _round_decimals,
    display_decimals,
)
from .config import INTRADAY_TARGET_ATR, MIN_RR

log = logging.getLogger("advanced.geometry_engine")

# ── SL anchoring bounds (multiples of ATR) ──────────────────────────────────
_SL_MIN_ATR = 0.10   # tighter than this = noise-vulnerable → widen
_SL_MAX_ATR = 2.00   # wider than this = excessive risk → tighten
_SL_BUFFER  = 0.05   # safety buffer below structural SL (same as board_levels)
# Structural SL search window: how far from entry to look for key levels / zones
_SL_STRUCT_MIN_ATR = 0.15
_SL_STRUCT_MAX_ATR = 2.50

# ── Target obstruction ──────────────────────────────────────────────────────
_TP_MIN_STEP_ATR = 0.30   # minimum spacing between TPs
_INTRADAY_CAP    = INTRADAY_TARGET_ATR  # 2.5×ATR for intraday charts


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 1 — Structural Entry & Invalidation
# ═════════════════════════════════════════════════════════════════════════════

def _anchor_entry(signal, snapshot, side, atr):
    """Anchor entry to the best structural FVG/OB zone.

    If the Brain already picked a zone entry (entry_kind != "market"), keep
    it unless the zone is no longer within reach.  Falls back to market entry
    when no zone is within 1.4×ATR.

    Returns (entry_low, entry_high, entry_kind, entry_note).
    """
    price = snapshot.get("live_price")
    if not price or not atr or atr <= 0:
        ez = signal.get("entry_zone") or {}
        return (ez.get("low"), ez.get("high"),
                signal.get("entry_kind", "market"), "")

    zones = _collect_zones(snapshot)
    brain_low = (signal.get("entry_zone") or {}).get("low")
    brain_high = (signal.get("entry_zone") or {}).get("high")
    brain_kind = signal.get("entry_kind", "market")

    # If Brain already has a structural entry, verify it's still in reach
    if brain_kind != "market" and brain_low is not None and brain_high is not None:
        near_edge = brain_high if side == "buy" else brain_low
        if abs(price - near_edge) <= 1.4 * atr:
            return (brain_low, brain_high, brain_kind,
                    signal.get("entry_note", ""))

    # Pick the best zone from current snapshot
    e_lo, e_hi, e_kind = _pick_entry(zones, side, price, atr)
    if e_lo is not None:
        near_edge = e_hi if side == "buy" else e_lo
        dist = abs(price - near_edge)
        pct = (dist / price * 100) if price else 0.0
        note = ("pullback entry — price must retrace %s (%s%%) into "
                "this %s zone" % (_round(dist, 2), round(pct, 2), e_kind))
        return (e_lo, e_hi, e_kind, note)

    # No zone found — market entry
    decimals = display_decimals(price, 2)
    return (_round(price, decimals), _round(price, decimals),
            "market", "no demand/supply zone within ATR — market entry")


def _find_structural_sl(side, entry_low, entry_high, key_prices, zones, atr):
    """Find the best structural SL level.

    Priority: key level → FVG/OB zone edge → ATR fallback.
    Returns (sl_price, sl_kind).
    """
    buffer = _SL_BUFFER * atr

    if side == "buy":
        # Look for key levels below entry
        below = [p for p in key_prices
                 if p < entry_low - _SL_STRUCT_MIN_ATR * atr]
        struct_sl = max(below) if below else None

        # Check FVG/OB zone bottoms (bullish zones below entry)
        zone_bots = sorted(
            [lo for lo, hi, kind, zside, _ in zones
             if zside in ("bullish",) and lo < entry_low - _SL_STRUCT_MIN_ATR * atr],
            reverse=True)

        if zone_bots and (struct_sl is None or
                          entry_low - zone_bots[0] < entry_low - struct_sl):
            struct_sl = zone_bots[0]

        if struct_sl is not None:
            dist = entry_low - struct_sl
            if _SL_STRUCT_MIN_ATR * atr <= dist <= _SL_STRUCT_MAX_ATR * atr:
                return (struct_sl - buffer, "structural")
            # Structural level found but outside the window — still prefer it
            # over a raw ATR offset if it's the best we have
            if dist > 0:
                return (struct_sl - buffer, "structural_relaxed")

        # ATR fallback (last resort)
        return (entry_low - 0.65 * atr, "atr_fallback")

    else:  # sell
        above = [p for p in key_prices
                 if p > entry_high + _SL_STRUCT_MIN_ATR * atr]
        struct_sl = min(above) if above else None

        zone_tops = sorted(
            [hi for lo, hi, kind, zside, _ in zones
             if zside in ("bearish",) and hi > entry_high + _SL_STRUCT_MIN_ATR * atr])

        if zone_tops and (struct_sl is None or
                          zone_tops[0] - entry_high < struct_sl - entry_high):
            struct_sl = zone_tops[0]

        if struct_sl is not None:
            dist = struct_sl - entry_high
            if _SL_STRUCT_MIN_ATR * atr <= dist <= _SL_STRUCT_MAX_ATR * atr:
                return (struct_sl + buffer, "structural")
            if dist > 0:
                return (struct_sl + buffer, "structural_relaxed")

        return (entry_high + 0.65 * atr, "atr_fallback")


def _anchor_sl(signal, snapshot, side, entry_low, entry_high, atr, decimals):
    """Anchor SL to genuine structural invalidation.

    Detects suspiciously tight or wide SL and repairs using structural data.
    ATR may only provide a safety buffer, never replace structure as the
    primary SL anchor.

    Returns (sl, sl_kind, sl_issues).
    """
    issues = []
    brain_sl = signal.get("stop_loss")

    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or []))
    zones = _collect_zones(snapshot)

    sl, sl_kind = _find_structural_sl(
        side, entry_low, entry_high, key_prices, zones, atr)

    # Validate Brain's SL against structural SL
    if brain_sl is not None and isinstance(brain_sl, (int, float)):
        if side == "buy":
            brain_dist = entry_low - brain_sl
        else:
            brain_dist = brain_sl - entry_high

        if brain_dist <= 0:
            # SL on wrong side of entry — use structural
            issues.append(
                "SL %s on wrong side of entry — replaced with structural %s"
                % (_round(brain_sl, decimals), _round(sl, decimals)))
        elif brain_dist < _SL_MIN_ATR * atr:
            # Suspiciously tight — widen to structural
            issues.append(
                "SL suspiciously tight (%.4f < %.4f ATR) — widened to structural %s"
                % (brain_dist, _SL_MIN_ATR * atr, _round(sl, decimals)))
        elif brain_dist > _SL_MAX_ATR * atr:
            # Suspiciously wide — tighten to structural
            issues.append(
                "SL excessively wide (%.4f > %.4f ATR) — tightened to structural %s"
                % (brain_dist, _SL_MAX_ATR * atr, _round(sl, decimals)))
        else:
            # Brain's SL is within acceptable range — keep it
            # But still check: is it anchored to something structural?
            near_struct = [
                p for p in key_prices
                if abs(p - brain_sl) < max(abs(brain_sl - (entry_low if side == "buy" else entry_high)) * 0.25,
                                           atr * 0.1)
            ]
            zone_edges = []
            for lo, hi, _, zside, _ in zones:
                if side == "buy" and zside in ("bullish",):
                    zone_edges.append(lo)
                elif side == "sell" and zside in ("bearish",):
                    zone_edges.append(hi)
            near_zone = [e for e in zone_edges
                         if e is not None and abs(e - brain_sl) < atr * 0.1]

            if near_struct or near_zone:
                # Brain's SL IS near structural — keep it, add buffer
                sl = brain_sl
                sl_kind = "brain_structural"
            else:
                # Brain's SL is within ATR range but not on structure — prefer
                # structural if we found one, otherwise keep Brain's
                if sl_kind == "structural":
                    issues.append(
                        "SL not on structural level — re-anchored to %s"
                        % _round(sl, decimals))
                else:
                    sl = brain_sl
                    sl_kind = "brain_atr"

    sl = _round(sl, decimals)

    # Invalidation: nearest key level beyond SL
    inv = None
    if side == "buy":
        below_sl = [p for p in key_prices if p < sl]
        inv = _round(max(below_sl) if below_sl else (sl - 0.45 * atr), decimals)
    else:
        above_sl = [p for p in key_prices if p > sl]
        inv = _round(min(above_sl) if above_sl else (sl + 0.45 * atr), decimals)

    return sl, sl_kind, inv, issues


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 2 — Obstruction & Target Mapping
# ═════════════════════════════════════════════════════════════════════════════

def _check_obstruction(tp_price, side, entry_price, zones):
    """Check if an opposing HTF structure sits between entry and target.

    For BUY: any bearish OB/FVG zone between entry_high and tp_price blocks it.
    For SELL: any bullish OB/FVG zone between tp_price and entry_low blocks it.

    Returns True if target is obstructed.
    """
    if tp_price is None or entry_price is None:
        return False

    for lo, hi, kind, zside, tf in zones:
        if side == "buy" and zside in ("bearish",):
            # Bearish zone between entry and target
            if entry_price < lo and hi < tp_price:
                return True
        elif side == "sell" and zside in ("bullish",):
            # Bullish zone between target and entry
            if tp_price < lo and hi < entry_price:
                return True
    return False


def _build_target_candidates(side, entry_low, entry_high, key_prices, zones,
                             snapshot, atr, decimals, intraday):
    """Build a sorted list of candidate TP prices from structural data.

    Priority: key levels > liquidity > FVG/OB edges > ATR extension.
    Returns list of (price, source) tuples.
    """
    candidates = []
    liq = snapshot.get("liquidity") or {}
    liq_above = liq.get("nearest_above")
    liq_below = liq.get("nearest_below")
    cap = _INTRADAY_CAP * atr if intraday else None

    if side == "buy":
        above = [p for p in key_prices if p > entry_high]
        if cap:
            above = [p for p in above if p - entry_high < cap]
        for p in above:
            candidates.append((p, "key_level"))
        if liq_above and liq_above > entry_high:
            if cap is None or liq_above - entry_high < cap:
                candidates.append((liq_above, "liquidity"))
        # FVG/OB tops as additional targets
        for lo, hi, kind, zside, tf in zones:
            if zside in ("bearish",) and hi > entry_high:
                if cap is None or hi - entry_high < cap:
                    candidates.append((hi, kind))
    else:
        below = [p for p in key_prices if p < entry_low]
        if cap:
            below = [p for p in below if entry_low - p < cap]
        for p in below:
            candidates.append((p, "key_level"))
        if liq_below and liq_below < entry_low:
            if cap is None or entry_low - liq_below < cap:
                candidates.append((liq_below, "liquidity"))
        for lo, hi, kind, zside, tf in zones:
            if zside in ("bullish",) and lo < entry_low:
                if cap is None or entry_low - lo < cap:
                    candidates.append((lo, kind))

    # Deduplicate and sort
    seen = set()
    unique = []
    for p, src in candidates:
        r = _round(p, decimals)
        if r not in seen and r is not None:
            seen.add(r)
            unique.append((r, src))

    if side == "buy":
        unique.sort(key=lambda x: x[0])  # ascending — nearest first
    else:
        unique.sort(key=lambda x: -x[0])  # descending — nearest first

    return unique


def _map_targets(snapshot, side, entry_low, entry_high, atr, decimals,
                 intraday=True):
    """Build obstruction-aware TP1/TP2/TP3.

    Checks each candidate against opposing HTF structure.  If blocked, finds
    the next unblocked structural level or ATR extension.  Guarantees a full
    3-target ladder with proper ordering.

    Returns (tp1, tp2, tp3, tp_issues).
    """
    issues = []
    zones = _collect_zones(snapshot)
    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or [])
                        if isinstance(lv.get("price"), (int, float)))

    candidates = _build_target_candidates(
        side, entry_low, entry_high, key_prices, zones,
        snapshot, atr, decimals, intraday)

    entry_ref = entry_high if side == "buy" else entry_low
    tps = []
    blocked_count = 0

    for price, source in candidates:
        if len(tps) >= 3:
            break
        if _check_obstruction(price, side, entry_ref, zones):
            blocked_count += 1
            issues.append("TP candidate %s (%s) blocked by opposing structure"
                          % (_round(price, decimals), source))
            continue
        # Ensure minimum step from entry
        dist = abs(price - entry_ref)
        if dist < _TP_MIN_STEP_ATR * atr:
            continue
        tps.append(price)

    # Fill missing TPs with ATR extensions
    if side == "buy":
        if len(tps) == 0:
            tps = [_round(entry_high + 1.2 * atr, decimals),
                   _round(entry_high + 2.0 * atr, decimals),
                   _round(entry_high + 2.5 * atr, decimals)]
        elif len(tps) == 1:
            tps.append(_round(tps[0] + atr, decimals))
            tps.append(_round(tps[0] + 1.8 * atr, decimals))
        elif len(tps) == 2:
            tps.append(_round(tps[1] + atr, decimals))
        # Enforce ordering
        if tps[1] <= tps[0]:
            tps[1] = _round(tps[0] + atr, decimals)
        if tps[2] <= tps[1]:
            tps[2] = _round(tps[1] + atr, decimals)
    else:
        if len(tps) == 0:
            tps = [_round(entry_low - 1.2 * atr, decimals),
                   _round(entry_low - 2.0 * atr, decimals),
                   _round(entry_low - 2.5 * atr, decimals)]
        elif len(tps) == 1:
            tps.append(_round(tps[0] - atr, decimals))
            tps.append(_round(tps[0] - 1.8 * atr, decimals))
        elif len(tps) == 2:
            tps.append(_round(tps[1] - atr, decimals))
        # Enforce ordering
        if tps[1] >= tps[0]:
            tps[1] = _round(tps[0] - atr, decimals)
        if tps[2] >= tps[1]:
            tps[2] = _round(tps[1] - atr, decimals)

    # Apply intraday cap
    if intraday:
        cap = _INTRADAY_CAP * atr
        for i in range(3):
            if side == "buy":
                dist = tps[i] - entry_high
                if dist > cap:
                    tps[i] = _round(entry_high + cap, decimals)
                    issues.append("target_%d capped at intraday limit" % (i + 1))
            else:
                dist = entry_low - tps[i]
                if dist > cap:
                    tps[i] = _round(entry_low - cap, decimals)
                    issues.append("target_%d capped at intraday limit" % (i + 1))

    if blocked_count:
        issues.append("%d target(s) blocked by opposing HTF structure" % blocked_count)

    return tps[0], tps[1], tps[2], issues


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 3 — Real-Time Geometry Reconstruction
# ═════════════════════════════════════════════════════════════════════════════

def _compute_rr(entry_low, entry_high, sl, tp1, side):
    """Compute R:R from final geometry.

    For BUY:  entry = entry_high, risk = entry_high - SL, reward = TP1 - entry_high
    For SELL: entry = entry_low,  risk = SL - entry_low,  reward = entry_low - TP1

    Returns (rr_value, rr_str, rr_ok).
    """
    if side == "buy":
        entry = entry_high
    else:
        entry = entry_low

    if entry is None or sl is None or tp1 is None:
        return None, None, False

    risk = abs(entry - sl)
    reward = abs(tp1 - entry)
    if risk <= 0:
        return None, None, False

    rr_val = round(reward / risk, 2)
    rr_str = "1:%s" % rr_val
    rr_ok = rr_val >= MIN_RR
    return rr_val, rr_str, rr_ok


def _reconstruct_geometry(geo, snapshot, side, atr, decimals):
    """Final reconstruction pass: repair ordering, recalculate R:R, guarantee
    complete output.

    Returns (repaired_geometry, repair_issues).
    """
    issues = []

    entry_low = geo.get("entry_zone", {}).get("low")
    entry_high = geo.get("entry_zone", {}).get("high")
    sl = geo.get("stop_loss")
    t1 = geo.get("target_1")
    t2 = geo.get("target_2")
    t3 = geo.get("target_3")

    if entry_low is None or entry_high is None or sl is None:
        return geo, issues

    # Ensure entry ordering
    if entry_low > entry_high:
        geo["entry_zone"] = {"low": entry_high, "high": entry_low}
        entry_low, entry_high = entry_high, entry_low
        issues.append("entry_zone swapped — low was above high")

    # Ensure SL on correct side
    if side == "buy" and sl >= entry_low:
        new_sl = _round(entry_low - max(_SL_MIN_ATR, 0.65) * atr, decimals)
        geo["stop_loss"] = new_sl
        sl = new_sl
        issues.append("SL corrected to below entry for buy")
    elif side == "sell" and sl <= entry_high:
        new_sl = _round(entry_high + max(_SL_MIN_ATR, 0.65) * atr, decimals)
        geo["stop_loss"] = new_sl
        sl = new_sl
        issues.append("SL corrected to above entry for sell")

    # Ensure TPs are on correct side and ordered
    if side == "buy":
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None and v <= entry_high:
                new_v = _round(entry_high + _TP_MIN_STEP_ATR * atr * i, decimals)
                issues.append("target_%d corrected — was below entry" % i)
                if i == 1:
                    t1 = new_v
                elif i == 2:
                    t2 = new_v
                else:
                    t3 = new_v
        vals = [t1, t2, t3]
        for i in range(1, 3):
            if vals[i] is not None and vals[i - 1] is not None:
                if vals[i] <= vals[i - 1]:
                    vals[i] = _round(vals[i - 1] + atr * 0.8, decimals)
                    issues.append("target_%d reordered — was below target_%d"
                                  % (i + 1, i))
        t1, t2, t3 = vals
    else:
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None and v >= entry_low:
                new_v = _round(entry_low - _TP_MIN_STEP_ATR * atr * i, decimals)
                issues.append("target_%d corrected — was above entry" % i)
                if i == 1:
                    t1 = new_v
                elif i == 2:
                    t2 = new_v
                else:
                    t3 = new_v
        vals = [t1, t2, t3]
        for i in range(1, 3):
            if vals[i] is not None and vals[i - 1] is not None:
                if vals[i] >= vals[i - 1]:
                    vals[i] = _round(vals[i - 1] - atr * 0.8, decimals)
                    issues.append("target_%d reordered — was above target_%d"
                                  % (i + 1, i))
        t1, t2, t3 = vals

    # Recalculate R:R
    rr_val, rr_str, rr_ok = _compute_rr(entry_low, entry_high, sl, t1, side)

    geo["entry_zone"] = {"low": entry_low, "high": entry_high}
    geo["stop_loss"] = sl
    geo["target_1"] = t1
    geo["target_2"] = t2
    geo["target_3"] = t3
    geo["reward_risk"] = rr_str
    geo["rr_value"] = rr_val
    geo["rr_ok"] = rr_ok

    return geo, issues


# ═════════════════════════════════════════════════════════════════════════════
#  Top-level: build_geometry
# ═════════════════════════════════════════════════════════════════════════════

def build_geometry(signal, snapshot, board):
    """Build complete, structurally anchored signal geometry.

    Runs the three sub-components sequentially:
      1. Structural Entry & Invalidation (entry + SL anchoring)
      2. Obstruction & Target Mapping (TP1/2/3 with obstruction checks)
      3. Real-Time Geometry Reconstruction (repair + R:R calculation)

    Parameters
    ----------
    signal : dict
        Merged Brain signal (after merge_board).
    snapshot : dict
        Indicator snapshot with FVG, OB, key_levels, liquidity, ATR, structure.
    board : dict | None
        Signal Board data (used for context, not direct geometry).

    Returns
    -------
    (geometry, issues, trace) : (dict | None, list[str], dict)
        geometry: complete level dict with entry_zone, stop_loss, target_1/2/3,
                  reward_risk, rr_value, rr_ok, invalidation, entry_kind.
                  None when the signal is non-directional or data is missing.
        issues: list of repair actions taken (for trace/logging).
        trace: dict summarizing geometry decisions for the pipeline trace.
    """
    trace = {}
    issues = []

    # Only process directional signals
    bias = signal.get("bias")
    if bias not in ("long", "short"):
        trace["skip"] = "non-directional bias=%s" % bias
        return None, issues, trace

    side = "buy" if bias == "long" else "sell"

    price = snapshot.get("live_price")
    atr = board.get("atr") if board else None
    if not price or not atr or atr <= 0:
        trace["skip"] = "missing price or ATR"
        return None, issues, trace

    decimals = display_decimals(price, 2)
    round_dec = _round_decimals(price, atr, decimals)

    # Intraday check
    tf = (board or {}).get("chart_timeframe", "")
    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h", "")
    trace["intraday"] = intraday

    # ── Sub-component 1: Structural Entry & Invalidation ─────────────
    entry_low, entry_high, entry_kind, entry_note = _anchor_entry(
        signal, snapshot, side, atr)
    if entry_low is None or entry_high is None:
        trace["skip"] = "no entry could be anchored"
        return None, issues, trace

    sl, sl_kind, inv, sl_issues = _anchor_sl(
        signal, snapshot, side, entry_low, entry_high, atr, round_dec)
    issues.extend(sl_issues)
    trace["entry_kind"] = entry_kind
    trace["sl_kind"] = sl_kind

    # ── Sub-component 2: Obstruction & Target Mapping ────────────────
    t1, t2, t3, tp_issues = _map_targets(
        snapshot, side, entry_low, entry_high, atr, round_dec, intraday)
    issues.extend(tp_issues)
    trace["tp_obstructions"] = len(tp_issues)

    # ── Build geometry dict ──────────────────────────────────────────
    geo = {
        "entry_zone": {"low": _round(entry_low, round_dec),
                       "high": _round(entry_high, round_dec)},
        "entry_kind": entry_kind,
        "entry_note": entry_note,
        "stop_loss": sl,
        "invalidation": inv,
        "target_1": t1,
        "target_2": t2,
        "target_3": t3,
    }

    # ── Sub-component 3: Real-Time Geometry Reconstruction ───────────
    geo, recon_issues = _reconstruct_geometry(geo, snapshot, side, atr, round_dec)
    issues.extend(recon_issues)
    trace["repairs"] = len(recon_issues)

    log.info("[Geometry] %s %s — entry_kind=%s sl_kind=%s repairs=%d obstructions=%d",
             bias, side, entry_kind, sl_kind, len(recon_issues), len(tp_issues))

    return geo, issues, trace

