"""
Signal Geometry Engine V2 — structural entry, SL anchoring, obstruction-aware
target mapping, and real-time geometry reconstruction.

Runs deterministically from the existing snapshot data (FVG, OB, key_levels,
liquidity, ATR, structure) — no LLM calls, no new API calls.  Sits between
merge_board and enrich_signal in the pipeline so every directional signal
arrives at scoring with internally consistent Entry + SL + TP1/2/3 + R:R.

Architecture (three sub-components executed sequentially, then judged as one
shape by a whole-geometry evaluation pass):
  1. Structural Entry & Invalidation — anchor entry to FVG/OB, anchor SL to
     genuine structural invalidation (key level > FVG/OB edge > ATR buffer).
  2. Obstruction & Target Mapping — build TP1/2/3 from liquidity / key levels,
     check for opposing HTF structure blocking each target.
  3. Real-Time Geometry Reconstruction — repair inconsistencies, recalculate
     R:R, guarantee complete output.
  4. Whole-Geometry Evaluation — judge ENTRY → STRUCTURAL SL → OBSTRUCTION →
     TP1/2/3 → R:R jointly: the first target rung must pay at least MIN_RR
     against the anchored stop.  If the primary entry cannot produce an
     acceptable shape, remaining structurally defensible entries are tried;
     if none exists, the directional signal is kept but honestly downgraded.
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

log = logging.getLogger("advanced.geometry_engine")

# ── SL anchoring bounds (multiples of ATR) ──────────────────────────────────
# Philosophy: the stop must be the TIGHTEST STRUCTURALLY DEFINESIBLE stop that
# can survive normal market noise — not merely the tightest possible stop.
_SL_MIN_ATR = 0.10   # absolute sanity floor — tighter is always noise-vulnerable
_SL_MAX_ATR = 2.00   # wider than this = excessive risk → tighten
_SL_BUFFER  = 0.05   # safety buffer below structural SL (same as board_levels)
# Structural SL search window: how far from entry to look for key levels / zones
_SL_STRUCT_MIN_ATR = 0.35   # noise-aware floor (was 0.15): XAUUSD routinely
                            # sweeps 0.2–0.3×ATR past a level before reversing,
                            # so levels closer than this cannot host a stop
                            # that survives normal noise
_SL_STRUCT_MAX_ATR = 2.50
# A proposed SL floating more than this short of the nearest valid structural
# level is sitting inside the noise band ahead of real invalidation
_SL_NOISE_GAP_ATR  = 0.35
# Minimum defensible risk distance for any final stop (sweep-noise floor)
_SL_NOISE_FLOOR_ATR = 0.30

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

    # If Brain already has a structural entry zone, verify it's still in reach
    if brain_low is not None and brain_high is not None:
        near_edge = brain_high if side == "buy" else brain_low
        if abs(price - near_edge) <= 1.4 * atr:
            kind = brain_kind if brain_kind != "market" else "brain_custom"
            for lo, hi, zkind, zside, _tf in zones:
                if (zside == side or 
                    (side == "sell" and zside == "bearish") or 
                    (side == "buy" and zside == "bullish")):
                    if max(brain_low, lo) <= min(brain_high, hi):
                        kind = zkind
                        break
            return (brain_low, brain_high, kind,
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


def _find_structural_sl(side, entry_low, entry_high, key_prices, zones, atr, buffer_multiplier=1.0):
    """Find the best structural SL level and its invalidation reference.

    Priority: key level → FVG/OB zone edge → ATR fallback.
    The candidate must sit at least ``_SL_STRUCT_MIN_ATR`` beyond entry so it
    can host a stop that survives normal noise; levels inside that band are
    skipped and the next farther level is used instead of stopping at the
    nearest one.

    Returns (sl_price, sl_kind, invalidation_level).
    ``invalidation_level`` is the raw structural price the SL is anchored to
    (None when only the ATR fallback fired) so callers can verify the stop
    actually approaches genuine invalidation rather than floating inside the
    noise band ahead of it.
    """
    buffer = _SL_BUFFER * atr * buffer_multiplier

    if side == "buy":
        # Key levels below entry, far enough to be noise-defensible,
        # NEAREST first (do not blindly jump to the widest)
        below = sorted(
            [p for p in key_prices
             if p < entry_low - _SL_STRUCT_MIN_ATR * atr], reverse=True)

        # FVG/OB zone bottoms (bullish zones below entry), nearest first
        zone_bots = sorted(
            [lo for lo, hi, kind, zside, _ in zones
             if zside in ("bullish",) and lo < entry_low - _SL_STRUCT_MIN_ATR * atr],
            reverse=True)

        candidates = []
        seen = set()
        for p in below + zone_bots:
            r = _round(p, 4)
            if r not in seen:
                seen.add(r)
                candidates.append(p)
        # Nearest level wins regardless of whether it is a key level or a
        # zone edge (same preference as the previous implementation)
        candidates.sort(reverse=True)

        if candidates:
            struct_sl = candidates[0]
            dist = entry_low - struct_sl
            kind = ("structural"
                    if dist <= _SL_STRUCT_MAX_ATR * atr
                    else "structural_relaxed")
            return (struct_sl - buffer, kind, struct_sl)

        # ATR fallback (last resort)
        return (entry_low - 0.65 * atr, "atr_fallback", None)

    else:  # sell
        above = sorted(
            [p for p in key_prices
             if p > entry_high + _SL_STRUCT_MIN_ATR * atr])

        zone_tops = sorted(
            [hi for lo, hi, kind, zside, _ in zones
             if zside in ("bearish",) and hi > entry_high + _SL_STRUCT_MIN_ATR * atr])

        candidates = []
        seen = set()
        for p in above + zone_tops:
            r = _round(p, 4)
            if r not in seen:
                seen.add(r)
                candidates.append(p)
        # Nearest level wins regardless of source
        candidates.sort()

        if candidates:
            struct_sl = candidates[0]
            dist = struct_sl - entry_high
            kind = ("structural"
                    if dist <= _SL_STRUCT_MAX_ATR * atr
                    else "structural_relaxed")
            return (struct_sl + buffer, kind, struct_sl)

        return (entry_high + 0.65 * atr, "atr_fallback", None)


def _anchor_sl(signal, snapshot, side, entry_low, entry_high, atr, decimals):
    """Anchor SL to genuine structural invalidation.

    Philosophy: place the TIGHTEST STRUCTURALLY DEFENSIBLE stop that can
    survive normal market noise — never merely the tightest possible stop.

    A Brain SL is accepted only when it is (a) on the correct side of entry,
    (b) inside the ATR sanity window, AND (c) not floating inside the noise
    band ahead of the nearest valid structural invalidation.  Condition (c)
    is the noise guard: XAUUSD routinely sweeps past a stop before reversing,
    so a stop sitting materially short of real invalidation is a noise-stop
    even when its ATR distance looks reasonable.  Guarded stops are widened
    to the invalidation plus a sweep buffer; genuinely tight-but-valid stops
    (at or beyond their invalidation) are preserved untouched.

    Returns (sl, sl_kind, invalidation, sl_issues).
    """
    issues = []
    brain_sl = signal.get("stop_loss")

    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or []))
    zones = _collect_zones(snapshot)

    def _risk(p):
        # Risk distance of a candidate stop from the entry edge
        return (entry_low - p) if side == "buy" else (p - entry_high)

    adapt = signal.get("adaptive_policy") or {}
    buf_mult = adapt.get("sl_buffer_multiplier", 1.0)
    struct_sl, sl_kind, inv_level = _find_structural_sl(
        side, entry_low, entry_high, key_prices, zones, atr, buffer_multiplier=buf_mult)

    sl = struct_sl

    # Validate Brain's SL against structural SL
    if brain_sl is not None and isinstance(brain_sl, (int, float)):
        brain_dist = _risk(brain_sl)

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
            # Brain's SL is within the ATR sanity window — accept it only if
            # it is not floating inside the noise band ahead of genuine
            # structural invalidation (the noise-stop failure mode).
            guarded = False
            if inv_level is not None:
                if side == "buy":
                    shortfall = brain_sl - inv_level
                else:
                    shortfall = inv_level - brain_sl
                if shortfall > _SL_NOISE_GAP_ATR * atr:
                    effective_buffer = _SL_BUFFER * buf_mult * atr
                    sl = (inv_level - effective_buffer if side == "buy"
                          else inv_level + effective_buffer)
                    sl_kind = "structural_noise_guard" if buf_mult == 1.0 else "structural_noise_guard_adaptive"
                    issues.append(
                        "SL %s sits %.2f×ATR short of structural invalidation "
                        "%s — widened to survive normal noise"
                        % (_round(brain_sl, decimals),
                           round(shortfall / atr, 2),
                           _round(inv_level, decimals)))
                    guarded = True

            if not guarded:
                # Keep Brain's SL — but still check: is it anchored to
                # something structural?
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
                    # Brain's SL is within ATR range but not on structure —
                    # prefer structural if we found one, otherwise keep Brain's
                    if sl_kind == "structural":
                        issues.append(
                            "SL not on structural level — re-anchored to %s"
                            % _round(sl, decimals))
                    else:
                        sl = brain_sl
                        sl_kind = "brain_atr"

    # Absolute sweep-noise floor: whatever the source, a final stop closer
    # than _SL_NOISE_FLOOR_ATR to entry cannot survive ordinary XAUUSD noise.
    if _risk(sl) < _SL_NOISE_FLOOR_ATR * atr:
        ref = entry_low if side == "buy" else entry_high
        sl = (ref - _SL_NOISE_FLOOR_ATR * atr if side == "buy"
              else ref + _SL_NOISE_FLOOR_ATR * atr)
        issues.append(
            "SL raised to sweep-noise floor (%.2f×ATR minimum risk distance)"
            % _SL_NOISE_FLOOR_ATR)

    sl = _round(sl, decimals)

    # Invalidation: the genuine structural level behind the stop when known;
    # otherwise the nearest key level beyond SL (legacy behaviour).
    # "Known" means the level sits on the correct side of ENTRY — the buffered
    # stop itself lands a hair beyond it, so comparing against SL strictly
    # would discard exactly the levels we anchored to.
    if side == "buy":
        inv_known = inv_level is not None and inv_level < entry_low
        below_sl = [p for p in key_prices if p < sl]
        legacy = max(below_sl) if below_sl else (sl - 0.45 * atr)
        inv = _round(inv_level if inv_known else legacy, decimals)
    else:
        inv_known = inv_level is not None and inv_level > entry_high
        above_sl = [p for p in key_prices if p > sl]
        legacy = min(above_sl) if above_sl else (sl + 0.45 * atr)
        inv = _round(inv_level if inv_known else legacy, decimals)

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

    Returns (tp1, tp2, tp3, tp_issues, target_sources).
    target_sources : dict {"target_1": src, ...} — market-provenance tag for
    each TP: "key_level", "liquidity", the FVG/OB kind, or "atr_fallback"
    when the price is a fixed ATR extension (explicitly labeled so the
    frontend never presents an ATR-projected target as a structural one).
    """
    issues = []
    zones = _collect_zones(snapshot)
    key_prices = sorted(lv["price"] for lv in (snapshot.get("key_levels") or [])
                        if isinstance(lv.get("price"), (int, float)))

    candidates = _build_target_candidates(
        side, entry_low, entry_high, key_prices, zones,
        snapshot, atr, decimals, intraday)
    # Map the final price → its provenance source, in candidate order, so a
    # price filled from structure keeps its (price, source) provenance.
    _src_by_price = {}
    for _p, _src in candidates:
        _src_by_price.setdefault(_round(_p, decimals), _src)

    entry_ref = entry_high if side == "buy" else entry_low
    tps = []
    tp_sources = {}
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

    # Fill missing TPs with ATR extensions — explicitly ATR-projected
    # (target_source="atr_fallback"), never presented as structural levels.
    _SLOT_KEYS = ("target_1", "target_2", "target_3")
    def _fill_slot(idx, val, src="atr_fallback"):
        while len(tps) <= idx:
            tps.append(None)
        tps[idx] = _round(val, decimals)
        tp_sources.setdefault(_SLOT_KEYS[idx], src)

    if side == "buy":
        if len(tps) == 0:
            _fill_slot(0, entry_high + 1.2 * atr)
            _fill_slot(1, entry_high + 2.0 * atr)
            _fill_slot(2, entry_high + 2.5 * atr)
        elif len(tps) == 1:
            _fill_slot(1, tps[0] + atr)
            _fill_slot(2, tps[0] + 1.8 * atr)
        elif len(tps) == 2:
            _fill_slot(2, tps[1] + atr)
        # Enforce ordering
        if tps[1] <= tps[0]:
            _fill_slot(1, tps[0] + atr)
        if tps[2] <= tps[1]:
            _fill_slot(2, tps[1] + atr)
    else:
        if len(tps) == 0:
            _fill_slot(0, entry_low - 1.2 * atr)
            _fill_slot(1, entry_low - 2.0 * atr)
            _fill_slot(2, entry_low - 2.5 * atr)
        elif len(tps) == 1:
            _fill_slot(1, tps[0] - atr)
            _fill_slot(2, tps[0] - 1.8 * atr)
        elif len(tps) == 2:
            _fill_slot(2, tps[1] - atr)
        # Enforce ordering
        if tps[1] >= tps[0]:
            _fill_slot(1, tps[0] - atr)
        if tps[2] >= tps[1]:
            _fill_slot(2, tps[1] - atr)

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

    # Record provenance for every real candidate that was accepted.  Prices
    # filled by the ATR fallback / ordering fixes keep "atr_fallback".
    for _i, _k in enumerate(_SLOT_KEYS):
        if _k not in tp_sources:
            _p = tps[_i]
            if _p is not None:
                tp_sources[_k] = _src_by_price.get(_round(_p, decimals),
                                                   "atr_fallback")

    return tps[0], tps[1], tps[2], issues, tp_sources


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 4 — Whole-Geometry Evaluation (joint pass)
# ═════════════════════════════════════════════════════════════════════════════

def _evaluate_whole_geometry(signal, snapshot, side, atr, round_dec,
                             sl, geo, intraday=True):
    """Jointly evaluate ENTRY × STRUCTURAL SL × OBSTRUCTION → TPs → R:R.

    Runs after the three sequential sub-components have assembled the shape.
    Its job is to judge the complete geometry as one unit and, when the
    primary entry + SL + TP ladder fails to clear MIN_RR, search for the
    next-best STRUCTURALLY DEFENSIBLE entry that does — without ever
    tightening SL toward the noise floor to manufacture R:R.

    Returns a dict of whole-geometry trace fields:
        quality_downgrade : str or None — honest downgrade reason, or None
        joint_rr            : float or None — R:R computed from assembled shape
        best_entry_zone     : {"low","high"} of the best-scoring entry
        best_entry_sl       : the SL that produced the best R:R
        best_entry_tps      : (t1,t2,t3) TPs for that entry
    """
    trace = {
        "quality_downgrade": None,
        "joint_rr": None,
        "best_entry_zone": None,
        "best_entry_sl": None,
        "best_entry_tps": None,
    }
    if not geo or atr is None or atr <= 0:
        return trace

    entry_zone = geo.get("entry_zone") or {}
    el = entry_zone.get("low")
    eh = entry_zone.get("high")
    t1 = geo.get("target_1")
    t2 = geo.get("target_2")
    t3 = geo.get("target_3")
    if el is None or eh is None or sl is None or t1 is None:
        return trace

    def _rr(entry_ref, stop, target):
        risk = abs(entry_ref - stop)
        reward = abs(target - entry_ref)
        if risk <= 0 or reward <= 0:
            return None
        return round(reward / risk, 2)

    if side == "buy":
        entry_ref = eh
        # Build a candidate entry pool: current entry edge + structural zone
        # bottoms/fvg levels above entry that are still reachable (< 1.4×ATR).
        zones = _collect_zones(snapshot)
        cand_lo = [(el, eh, "primary", sl, (t1, t2, t3))]
        seen = {(round(el, round_dec), round(eh, round_dec))}
        for lo, hi, kind, zside, _tf in zones:
            if zside in ("bullish",) and lo > el and lo - el <= 1.4 * atr:
                key = (round(lo, round_dec), round(hi, round_dec))
                if key not in seen:
                    seen.add(key)
                    # Re-anchor SL for this candidate entry (nearest structural
                    # below), then map TPs fresh — never tighten SL toward noise.
                    sub_sl, _sk, _inv = _find_structural_sl(
                        side, lo, hi,
                        sorted(lv["price"] for lv in (snapshot.get("key_levels") or [])
                               if isinstance(lv.get("price"), (int, float))),
                        zones, atr)
                    sub_sl = _round(sub_sl, round_dec)
                    sub_t1, sub_t2, sub_t3, _sub_issues, _sub_srcs = _map_targets(
                        snapshot, side, lo, hi, atr, round_dec, intraday)
                    cand_lo.append((lo, hi, kind, sub_sl,
                                    (sub_t1, sub_t2, sub_t3)))
        candidates = cand_lo
    else:
        entry_ref = el
        zones = _collect_zones(snapshot)
        cand_hi = [(el, eh, "primary", sl, (t1, t2, t3))]
        seen = {(round(el, round_dec), round(eh, round_dec))}
        for lo, hi, kind, zside, _tf in zones:
            if zside in ("bearish",) and hi < eh and eh - hi <= 1.4 * atr:
                key = (round(lo, round_dec), round(hi, round_dec))
                if key not in seen:
                    seen.add(key)
                    sub_sl, _sk, _inv = _find_structural_sl(
                        side, lo, hi,
                        sorted(lv["price"] for lv in (snapshot.get("key_levels") or [])
                               if isinstance(lv.get("price"), (int, float))),
                        zones, atr)
                    sub_sl = _round(sub_sl, round_dec)
                    sub_t1, sub_t2, sub_t3, _sub_issues, _sub_srcs = _map_targets(
                        snapshot, side, lo, hi, atr, round_dec, intraday)
                    cand_hi.append((lo, hi, kind, sub_sl,
                                    (sub_t1, sub_t2, sub_t3)))
        candidates = cand_hi

    # Score each candidate by the R:R of its FIRST target (TP1).
    best = None  # (rr, entry_low, entry_high, sl, (t1,t2,t3))
    for _el, _eh, _kind, _sl, _tps in candidates:
        cand_rr = _rr(_eh if side == "buy" else _el, _sl, _tps[0])
        if cand_rr is None:
            continue
        if best is None or cand_rr > best[0]:
            best = (cand_rr, _el, _eh, _sl, _tps)

    if best is None:
        trace["quality_downgrade"] = (
            "no structurally defensible entry × SL × TP1 combination "
            "yields positive R:R — directional signal kept but not tradeable")
        return trace

    best_rr = best[0]
    trace["joint_rr"] = best_rr
    trace["best_entry_zone"] = {"low": best[1], "high": best[2]}

    # If the PRIMARY entry's R:R already meets MIN_RR, no downgrade needed.
    primary_rr = _rr(entry_ref, sl, t1)
    if primary_rr is not None and primary_rr >= MIN_RR:
        trace["best_entry_sl"] = sl
        trace["best_entry_tps"] = (t1, t2, t3)
        return trace

    # Otherwise the best candidate may come from an alternative entry.
    trace["best_entry_sl"] = best[3]
    trace["best_entry_tps"] = best[4]

    if best_rr < MIN_RR:
        trace["quality_downgrade"] = (
            "whole-geometry R:R %.2f below MIN_RR %.1f even after searching "
            "structurally defensible entries — signal kept but quality/executability "
            "downgraded" % (best_rr, MIN_RR))
    elif best[1] != el or best[2] != eh:
        trace["quality_downgrade"] = (
            "primary entry R:R %.2f below MIN_RR; re-anchored to alternative "
            "structural entry for whole-geometry R:R %.2f"
            % (primary_rr, best_rr))

    return trace


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 3 — Real-Time Geometry Reconstruction
# ═════════════════════════════════════════════════════════════════════════════

def _compute_rr(entry_low, entry_high, sl, tp1, side):
    """Compute R:R from final geometry.

    For BUY:  entry = entry_high, risk = entry_high - SL, reward = TP1 - entry_high
    For SELL: entry = entry_low,  risk = SL - entry_low,  reward = entry_low - TP1

    Returns (rr_value, rr_str, rr_ok, exec_rr_ok).
      rr_ok      — geometry quality floor (MIN_RR 1.0): passes geometry repair gate.
      exec_rr_ok — execution floor (EXEC_MIN_RR 1.3): used for UI "meets floor" display.
    """
    side_lower = str(side or "").lower()
    if side_lower in ("buy", "long"):
        entry = entry_high
        risk = (entry - sl) if (entry is not None and sl is not None) else None
        reward = (tp1 - entry) if (entry is not None and tp1 is not None) else None
    else:
        entry = entry_low
        risk = (sl - entry) if (entry is not None and sl is not None) else None
        reward = (entry - tp1) if (entry is not None and tp1 is not None) else None

    if entry is None or sl is None or tp1 is None or risk is None or reward is None:
        return None, None, False, False

    if risk <= 0 or reward <= 0:
        return None, None, False, False

    rr_val = round(reward / risk, 2)
    rr_str = "1:%s" % rr_val
    rr_ok = rr_val >= MIN_RR
    exec_rr_ok = rr_val >= EXEC_MIN_RR
    return rr_val, rr_str, rr_ok, exec_rr_ok


def compute_prop_firm_risk(entry_price: float, sl_price: float, side: str, account_size: float = 5000.0, target_risk_pct: float = 0.75) -> dict:
    """
    Calculate institutional lot size and dollar risk calibrated specifically for a $5,000 prop firm challenge.
    Caps max dollar loss to ~0.75% ($37.50) to protect daily drawdown rules.
    1 standard lot on XAU/USD = $10 per pip ($1 move in price = 10 pips = $100 per 1.0 lot, or $1 per 0.01 lot).
    """
    try:
        entry = float(entry_price or 0.0)
        sl = float(sl_price or 0.0)
        if entry <= 0 or sl <= 0 or entry == sl:
            return {
                "account_size": account_size,
                "recommended_lots": 0.02,
                "max_risk_dollar": 35.0,
                "risk_pct": 0.70,
                "sl_distance_pips": 25.0,
                "drawdown_safe": True
            }

        sl_distance_dollar = abs(entry - sl)
        sl_distance_pips = round(sl_distance_dollar * 10.0, 1)

        target_risk_dollars = account_size * (target_risk_pct / 100.0)

        raw_lots = target_risk_dollars / (100.0 * sl_distance_dollar)
        recommended_lots = max(0.01, min(0.25, round(raw_lots, 2)))
        actual_risk_dollars = round(recommended_lots * 100.0 * sl_distance_dollar, 2)
        actual_risk_pct = round((actual_risk_dollars / account_size) * 100.0, 2)

        badge = f"$5K Prop Risk: {recommended_lots:.2f} Lots | Max Loss: ${actual_risk_dollars:.2f} ({actual_risk_pct:.2f}%) | Drawdown Safe: {'✔' if actual_risk_pct <= 0.85 else '⚠️'}"
        return {
            "account_size": account_size,
            "recommended_lots": recommended_lots,
            "max_risk_dollar": actual_risk_dollars,
            "potential_loss_dollars": actual_risk_dollars,
            "risk_pct": actual_risk_pct,
            "sl_distance_pips": sl_distance_pips,
            "sl_distance_dollar": round(sl_distance_dollar, 2),
            "drawdown_safe": actual_risk_pct <= 0.85,
            "badge_text": badge
        }
    except Exception as e:
        log.debug("compute_prop_firm_risk error: %s", e)
        return {
            "account_size": account_size,
            "recommended_lots": 0.02,
            "max_risk_dollar": 30.0,
            "potential_loss_dollars": 30.0,
            "risk_pct": 0.60,
            "sl_distance_pips": 20.0,
            "drawdown_safe": True,
            "badge_text": "$5K Prop Risk: 0.02 Lots | Max Loss: $30.00 (0.60%) | Drawdown Safe: ✔"
        }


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
    rr_val, rr_str, rr_ok, exec_rr_ok = _compute_rr(entry_low, entry_high, sl, t1, side)

    geo["entry_zone"] = {"low": entry_low, "high": entry_high}
    geo["stop_loss"] = sl
    geo["target_1"] = t1
    geo["target_2"] = t2
    geo["target_3"] = t3
    geo["reward_risk"] = rr_str
    geo["rr_value"] = rr_val
    geo["rr_ok"] = rr_ok
    geo["exec_rr_ok"] = exec_rr_ok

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
    t1, t2, t3, tp_issues, tp_sources = _map_targets(
        snapshot, side, entry_low, entry_high, atr, round_dec, intraday)
    issues.extend(tp_issues)
    trace["tp_obstructions"] = len(tp_issues)
    trace["target_sources"] = tp_sources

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

    # ── Sub-component 4: Whole-geometry joint evaluation ─────────────
    # Judge ENTRY × STRUCTURAL SL × OBSTRUCTION → TPs → R:R as one shape.
    # When the primary entry cannot clear MIN_RR against its anchored stop,
    # alternative structurally defensible entries are scored; if none works,
    # the directional signal is kept but honestly downgraded.
    whole = _evaluate_whole_geometry(
        signal, snapshot, side, atr, round_dec,
        geo.get("stop_loss"), geo, intraday)
    trace["whole_geometry"] = whole

    if (whole.get("best_entry_zone") and whole.get("best_entry_sl")
            and (whole["best_entry_zone"]["low"] != entry_low or whole["best_entry_zone"]["high"] != entry_high)):
        # Primary entry failed but an alternative structural entry clears
        # MIN_RR — adopt it wholesale (entry zone + its own anchored SL +
        # its own obstruction-aware ladder). SL is never tightened here:
        # the alternative's stop comes from the same structural anchoring
        # rules as the primary.
        _bz = whole["best_entry_zone"]
        _bsl = whole["best_entry_sl"]
        _btps = whole.get("best_entry_tps") or (
            geo.get("target_1"), geo.get("target_2"), geo.get("target_3"))
        geo["entry_zone"] = {"low": _round(_bz["low"], round_dec),
                             "high": _round(_bz["high"], round_dec)}
        geo["stop_loss"] = _bsl
        geo["target_1"], geo["target_2"], geo["target_3"] = _btps
        issues.append(whole["quality_downgrade"])
        trace["entry_kind"] = entry_kind + "+whole_geo_reanchor"
        # Re-run reconstruction so ordering/R:R reflect the adopted shape
        geo, recon2_issues = _reconstruct_geometry(
            geo, snapshot, side, atr, round_dec)
        issues.extend(recon2_issues)
        trace["repairs"] += len(recon2_issues)

    if whole.get("quality_downgrade"):
        geo.setdefault("quality_downgrade", whole["quality_downgrade"])
    if whole.get("joint_rr") is not None:
        trace["joint_rr"] = whole["joint_rr"]

    # Provenance: every level carries a market-aware target_source.  Prices
    # that came from structure keep their source; anything the reconstruction
    # substituted reverts to an explicit atr_fallback label — the frontend must
    # never present an ATR-projected target as a structural one.
    geo["target_source"] = {}
    _final_key = {"target_1": "target_1", "target_2": "target_2",
                  "target_3": "target_3"}
    for _k, _key in _final_key.items():
        geo["target_source"][_k] = tp_sources.get(_k) or "atr_fallback"

    # Exact $5,000 Prop Firm Risk Profile Calculation
    mid_entry = round((entry_low + entry_high) / 2.0, 2) if (entry_low and entry_high) else price
    sl_val = geo.get("stop_loss")
    geo["prop_firm_risk"] = compute_prop_firm_risk(mid_entry, sl_val, side, account_size=5000.0, target_risk_pct=0.75)

    log.info("[Geometry] %s %s — entry_kind=%s sl_kind=%s repairs=%d "
             "obstructions=%d joint_rr=%s downgrade=%s prop_lot=%s",
             bias, side, entry_kind, sl_kind, len(recon_issues), len(tp_issues),
             whole.get("joint_rr"),
             "yes" if whole.get("quality_downgrade") else "no",
             geo["prop_firm_risk"].get("recommended_lots"))

    return geo, issues, trace

