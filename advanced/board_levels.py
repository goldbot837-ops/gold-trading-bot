"""
Structural trade levels for the Signal Board — entry / SL / invalidation /
TP1-3 / R:R, computed deterministically from the indicator snapshot.

Kept separate from board.py so each module stays focused and under the
project's 500-line guidance: board.py owns evidence, the directional vote and
the quality score; this module owns price-level geometry.

Every level is derived from real data in the snapshot (key S/R levels,
nearest liquidity, ATR, FVG / order-block zones). If ATR is unavailable the
caller receives (None, reason) and the board reports the honest reason —
levels are never invented.
"""
# Knowledge-base floor and sanity bound — single source is config.py (also
# consumed by board.py and scoring.py, so they can never drift apart).
from .config import MIN_RR, RR_EXTREME


def _round(price, decimals):
    if price is None:
        return None
    return round(float(price), decimals)


def _round_decimals(price, atr, decimals):
    """Raise rounding precision when the caller's decimals are coarser than the
    ATR-scaled offsets it applies — e.g. EUR/USD at 2 dp with a 0.0035 ATR: a
    0.65×ATR stop offset of ~0.002 rounds away, making SL == entry. Granularity
    stays at or below ~1% of ATR so every level offset survives rounding, while
    instruments with big ATRs (XAU, BTC) keep their config precision."""
    if atr and atr > 0:
        try:
            import math
            return max(decimals, -int(math.floor(math.log10(atr))) + 2)
        except (ValueError, OverflowError):
            pass
    return decimals


def display_decimals(price, min_decimals):
    """Enough display precision that rounding stays below ~0.1% of price — a
    $1.09 EUR/USD price needs 3 dp, XAU keeps 2, BTC stays at 0. Mirrors the
    scaling used by key_levels so snapshot key levels never round onto one
    price for low-priced instruments."""
    if not price or price <= 0:
        return min_decimals
    try:
        import math
        return min(max(min_decimals,
                       -int(math.floor(math.log10(abs(price)))) + 3), 6)
    except (ValueError, OverflowError):
        return min_decimals


def _collect_zones(snap):
    """Flatten FVG + OB zones into a unified list of structural zones.
    Each entry: (low, high, kind, side, timeframe). Not direction-filtered —
    the caller filters by direction."""
    zones = []
    for iv in ("4h", "1h"):
        for z in (snap.get("fvg") or {}).get(iv, []):
            lo, hi = z.get("bottom"), z.get("top")
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                zones.append((min(lo, hi), max(lo, hi),
                              f"FVG ({iv.upper()})", z.get("side", ""), iv))
        obs = ((snap.get("order_blocks") or {}).get(iv) or {})
        for kind in ("bullish", "bearish"):
            for z in (obs.get(kind) or []):
                lo, hi = z.get("bottom"), z.get("top")
                if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                    zones.append((min(lo, hi), max(lo, hi),
                                  f"OB ({iv.upper()})", kind, iv))
    return zones


def _pick_entry(zones, side, price, atr):
    """Best entry zone for the direction. Returns (entry_low, entry_high,
    entry_kind) or (None, None, None) if nothing within 1.4 × ATR — caller
    falls back to market entry."""
    max_dist = 1.4 * atr if atr else price * 0.01
    if side == "buy":
        # demand zones whose TOP is below price (pullback entry)
        for lo, hi, kind, zside, _tf in sorted(zones, key=lambda z: z[1],
                                               reverse=True):
            if zside in ("bullish",) and hi < price and price - hi <= max_dist:
                return (lo, hi, kind)
    else:
        # supply zones whose BOTTOM is above price
        for lo, hi, kind, zside, _tf in sorted(zones, key=lambda z: z[0]):
            if zside in ("bearish",) and lo > price and lo - price <= max_dist:
                return (lo, hi, kind)
    return (None, None, None)


def _t2_src(first, rest, liq_ref, key_prices):
    """Provenance tag for the second target rung in _levels_for.

    The second structural candidate could come from liquidity or a key level.
    ``first`` / ``rest`` are the accepted candidate prices; ``liq_ref`` is the
    side's liquidity pool price (liq_above for buy, liq_below for sell). Uses
    the ``rest`` list to avoid over-classification: a price is only tagged
    "liquidity" when it exactly matches the pool entry — otherwise the nearest
    structural interpretation is a key level. Missing rung stays atr_fallback.
    """
    try:
        if rest:
            return "liquidity" if rest[0] == liq_ref else "key_level"
        return "atr_fallback"
    except Exception:
        return "atr_fallback"


def _levels_for(snap, side, price, atr, decimals, tf=None):
    """Compute structural Trade Levels for the given direction.
    Returns (levels_dict, None) or (None, reason).

    tf is the uploaded chart's detected timeframe ("" / None for the button
    flow). Intraday charts (5m/15m/30m/1h) cap target reach so a distant
    higher-timeframe key level never becomes an intraday TP2/TP3. When
    structure/liquidity near price is sparse, missing target rungs are filled
    with ATR-scaled steps so every tradable direction carries a full 3-target
    ladder and a defined R:R — never an orphan TP3. Precision is raised from
    ATR so offsets never round away for low-priced instruments (EUR/USD).
    """
    if atr is None or atr <= 0:
        return None, "ATR unavailable — structural levels cannot be computed."

    round_dec = _round_decimals(price, atr, decimals)

    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h", "")
    max_tp_dist = 2.5 * atr if intraday else None

    key_prices = sorted(lv["price"] for lv in (snap.get("key_levels") or []))
    liq_above = (snap.get("liquidity") or {}).get("nearest_above")
    liq_below = (snap.get("liquidity") or {}).get("nearest_below")
    zones = _collect_zones(snap)
    e_lo, e_hi, e_kind = _pick_entry(zones, side, price, atr)
    entry_note = ""
    _src = {"target_1": "atr_fallback", "target_2": "atr_fallback",
            "target_3": "atr_fallback"}

    if e_lo is None:
        # market entry at current price
        e_lo = e_hi = _round(price, round_dec)
        e_kind = "market"
        entry_note = "no demand/supply zone within ATR — market entry"
    elif e_kind != "market":
        # Pullback / limit entry: price sits outside the zone and must retrace
        # into it. Explain the distance so a below-price entry is not read as
        # a typo or a stale price.
        near_edge = e_hi if side == "buy" else e_lo
        dist = abs(price - near_edge)
        pct = (dist / price * 100) if price else 0.0
        entry_note = ("pullback entry — price must retrace %s (%s%%) into "
                      "this %s zone" % (_round(dist, round_dec),
                                        round(pct, 2), e_kind))

    if side == "buy":
        entry_low, entry_high = _round(e_lo, round_dec), _round(e_hi, round_dec)

        # ── SL: structural stop below the entry zone ────────────────────────
        # Priority: key level > zone bottom (FVG/OB) > ATR fallback
        below_entry = [p for p in key_prices if p < entry_low - 0.05 * atr]
        struct_sl = max(below_entry) if below_entry else None

        # If no key level within reach, try zone bottoms (FVG/OB structure)
        if not struct_sl or entry_low - struct_sl >= 1.8 * atr:
            zone_bots = sorted([lo for lo, hi, kind, zside, tf in zones
                                if zside in ("bullish",) and lo < entry_low - 0.05 * atr],
                               reverse=True)
            if zone_bots:
                zone_sl = zone_bots[0]
                if not struct_sl or entry_low - zone_sl < entry_low - struct_sl:
                    struct_sl = zone_sl

        if struct_sl and entry_low - struct_sl < 1.8 * atr:
            sl = struct_sl - 0.05 * atr   # small buffer below structure
        else:
            sl = entry_low - 0.65 * atr   # last resort: ATR-proportional
        sl = _round(sl, round_dec)

        # ── Invalidation: key level below SL ────────────────────────────────
        below_sl = [p for p in key_prices if p < sl]
        inv = _round(max(below_sl) if below_sl else (sl - 0.45 * atr), round_dec)

        # ── Targets: liquidity / key levels above, then ATR extension ───────
        # Intraday caps candidate reach so a distant HTF level (e.g. a weekly
        # high 6,500-pt above a 30m BTC entry) never becomes an intraday
        # TP2/TP3. When structure/liquidity near price is sparse, missing rungs
        # are filled with ATR steps (any timeframe) so a tradable direction
        # always carries a full 3-target ladder and a defined R:R — never an
        # orphan TP3 with no reachable TP1/TP2.
        candidates = [p for p in key_prices if p > entry_high and
                      (max_tp_dist is None or p - entry_high < max_tp_dist)]
        if liq_above and liq_above > entry_high and \
                (max_tp_dist is None or liq_above - entry_high < max_tp_dist):
            candidates.append(liq_above)
        first = min(candidates) if candidates else None
        tps = [first] if first else []
        if first is not None:
            rest = [p for p in candidates if p > first]
            if rest:
                tps.append(min(rest))
        # Provenance: structural/liquidity fills are key_level/liquidity;
        # ATR-scaled fills are explicitly "atr_fallback".
        if not tps:
            tps = [_round(entry_high + 1.2 * atr, round_dec),
                   _round(entry_high + 2.0 * atr, round_dec)]
            _src = {"target_1": "atr_fallback", "target_2": "atr_fallback"}
        else:
            _src = {"target_1": "liquidity" if first == liq_above else "key_level",
                    "target_2": _t2_src(first, rest, liq_above, key_prices)}
        if len(tps) == 1:
            tps.append(_round(min(tps[0] + atr,
                                  entry_high + 2.5 * atr), round_dec))
            _src["target_2"] = "atr_fallback"
        tp1 = _round(tps[0], round_dec) if tps else None
        tp2 = _round(tps[1], round_dec) if len(tps) > 1 else None
        tp3 = _round(entry_high + 2.5 * atr, round_dec)
        _src["target_3"] = "atr_fallback"
        highest = tp2 or tp1
        if tp3 and highest and tp3 <= highest:
            tp3 = _round(highest + atr, round_dec)
            _src["target_3"] = "atr_fallback"

    else:  # sell — mirror
        entry_low, entry_high = _round(e_lo, round_dec), _round(e_hi, round_dec)

        # ── SL: structural stop above the entry zone ────────────────────────
        # Priority: key level > zone top (FVG/OB) > ATR fallback
        above_entry = [p for p in key_prices if p > entry_high + 0.05 * atr]
        struct_sl = min(above_entry) if above_entry else None

        # If no key level within reach, try zone tops (FVG/OB structure)
        if not struct_sl or struct_sl - entry_high >= 1.8 * atr:
            zone_tops = sorted([hi for lo, hi, kind, zside, tf in zones
                                if zside in ("bearish",) and hi > entry_high + 0.05 * atr])
            if zone_tops:
                zone_sl = zone_tops[0]
                if not struct_sl or zone_sl - entry_high < struct_sl - entry_high:
                    struct_sl = zone_sl

        if struct_sl and struct_sl - entry_high < 1.8 * atr:
            sl = struct_sl + 0.05 * atr
        else:
            sl = entry_high + 0.65 * atr   # last resort: ATR-proportional
        sl = _round(sl, round_dec)

        # ── Invalidation: key level above SL ────────────────────────────────
        above_sl = [p for p in key_prices if p > sl]
        inv = _round(min(above_sl) if above_sl else (sl + 0.45 * atr), round_dec)

        # ── Targets: liquidity / key levels below, then ATR extension ───────
        # Intraday caps candidate reach (no distant HTF level as an intraday
        # TP2/TP3). When structure/liquidity near price is sparse, missing rungs
        # are filled with ATR steps (any timeframe) so a tradable direction
        # always carries a full 3-target ladder and a defined R:R — never an
        # orphan TP3 with no reachable TP1/TP2.
        candidates = [p for p in key_prices if p < entry_low and
                      (max_tp_dist is None or entry_low - p < max_tp_dist)]
        if liq_below and liq_below < entry_low and \
                (max_tp_dist is None or entry_low - liq_below < max_tp_dist):
            candidates.append(liq_below)
        first = max(candidates) if candidates else None
        tps = [first] if first else []
        if first is not None:
            rest = [p for p in candidates if p < first]
            if rest:
                tps.append(max(rest))
        if not tps:
            tps = [_round(entry_low - 1.2 * atr, round_dec),
                   _round(entry_low - 2.0 * atr, round_dec)]
            _src = {"target_1": "atr_fallback", "target_2": "atr_fallback"}
        else:
            _src = {"target_1": "liquidity" if first == liq_below else "key_level",
                    "target_2": _t2_src(first, rest, liq_below, key_prices)}
        if len(tps) == 1:
            tps.append(_round(max(tps[0] - atr,
                                  entry_low - 2.5 * atr), round_dec))
            _src["target_2"] = "atr_fallback"
        tp1 = _round(tps[0], round_dec) if tps else None
        tp2 = _round(tps[1], round_dec) if len(tps) > 1 else None
        tp3 = _round(entry_low - 2.5 * atr, round_dec)
        _src["target_3"] = "atr_fallback"
        lowest = tp2 or tp1
        if tp3 and lowest and tp3 >= lowest:
            tp3 = _round(lowest - atr, round_dec)
            _src["target_3"] = "atr_fallback"

    # ── R:R ────────────────────────────────────────────────────────────────
    risk = abs(entry_high - sl)
    reward = abs(tp1 - entry_high) if tp1 else None
    rr_val = round(reward / risk, 2) if (reward and risk > 0) else None
    rr_str = f"1:{rr_val}" if rr_val else None
    rr_ok = rr_val is not None and rr_val >= MIN_RR
    rr_extreme = rr_val is not None and rr_val > RR_EXTREME

    # ── Dollar Valuations & Dynamic Position Sizing ───────────────────────
    dollar_vals = {}
    try:
        from engine.portfolio_state import calculate_signal_dollar_values
        entry_mid = (entry_low + entry_high) / 2.0
        dollar_vals = calculate_signal_dollar_values(
            entry_price=entry_mid,
            stop_loss=sl,
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            side="BUY" if side == "buy" else "SELL"
        )
    except Exception:
        dollar_vals = {}

    return {
        "entry_zone": {"low": entry_low, "high": entry_high},
        "entry_kind": e_kind,
        "entry_note": entry_note,
        "stop_loss": sl,
        "invalidation": inv,
        "target_1": tp1,
        "target_2": tp2,
        "target_3": tp3,
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_ok,
        "extreme_rr": rr_extreme,
        "target_source": _src,
        "dollar_values": dollar_vals,
        "sl_dollar": dollar_vals.get("sl_dollar_formatted"),
        "tp1_dollar": dollar_vals.get("tp1_dollar_formatted"),
        "tp2_dollar": dollar_vals.get("tp2_dollar_formatted"),
        "tp3_dollar": dollar_vals.get("tp3_dollar_formatted"),
        "sl_summary": dollar_vals.get("sl_summary"),
        "tp1_summary": dollar_vals.get("tp1_summary"),
        "tp2_summary": dollar_vals.get("tp2_summary"),
        "tp3_summary": dollar_vals.get("tp3_summary"),
        "lots": dollar_vals.get("lots"),
        "ounces": dollar_vals.get("ounces"),
        "target_risk_dollars": dollar_vals.get("target_risk_dollars"),
    }, None
