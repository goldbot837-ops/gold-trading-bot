"""
Evidence collection & voting engine for the deterministic Signal Board.

Extracted from board.py so the board's evidence logic is independently
testable without computing the full board. Every source reads the same
deterministic indicator snapshot built in snapshot.py — nothing here invents
data, and each source guards its own missing-data path so the board never
crashes on a partial snapshot.

Sources
-------
  * SMC structure (4H / 1H), EMA stack, RSI extreme, FVG retracement,
    order-block side, key-level proximity   (moved from board.py)
  * MACD momentum, Bollinger squeeze, volume confirmation, VWAP position,
    RSI divergence                         (new — Phase 2)

The vote and quality functions are pure: given evidence, they return the
direction, agreement, and a 0-100 setup-quality score with no side effects.
"""
from .config import (
    AGREE_FLOOR as _AGREE_FLOOR,
    EVIDENCE_WEIGHTS as _W,
    QUALITY_AGREEMENT_WEIGHT as _QUALITY_AGREEMENT_WEIGHT,
    QUALITY_COVERAGE_WEIGHT as _QUALITY_COVERAGE_WEIGHT,
    QUALITY_STRONG as _STRONG,
    QUALITY_WEAK_FLOOR as _WEAK_FLOOR,
    REGIME_WEIGHT_MULTIPLIERS as _REGIME_WEIGHT_MULTIPLIERS,
    RSI_OVERBOUGHT as _RSI_OVERBOUGHT,
    RSI_OVERSOLD as _RSI_OVERSOLD,
    RSI_THRESHOLD_OFFSETS as _RSI_THRESHOLD_OFFSETS,
)

# Max total evidence weight — sum of every source's weight (85 + 22 new).
_MAX_W = sum(_W.values())

# Volume ratio above this is treated as meaningful confirmation.
_VOLUME_CONFIRM_RATIO = 1.3

# Bollinger %B positions used for the squeeze-expansion read (0-1 scale).
_BB_LOWER, _BB_UPPER = 0.2, 0.8


def _ev(name, side, weight, detail=""):
    """Tiny evidence tuple."""
    return {"name": name, "side": side, "weight": weight, "detail": detail}


# ═════════════════════════════════════════════════════════════════════════════
#  Phase-6 adaptive tuning helpers (items 23-24)
# ═════════════════════════════════════════════════════════════════════════════

def _dominant_regime(snap):
    """Dominant market regime from the snapshot's structure slots.

    Prefers the 4H structure, falling back to the 1H. Returns "bullish",
    "bearish", "ranging" (chart-context "range" normalized) or None when
    neither timeframe has a usable regime.
    """
    for iv in ("4h", "1h"):
        reg = ((snap.get("structure") or {}).get(iv) or {}).get("regime")
        if reg in ("ranging", "range"):
            return "ranging"
        if reg in ("bullish", "bearish"):
            return reg
    return None


def _adaptive_weights(regime):
    """Evidence weights scaled by the dominant regime, capped at ±20% of base.

    "trending" (bullish/bearish) boosts structure and trims RSI extreme;
    "ranging" boosts RSI / key-level and trims structure. Unknown or None
    regimes return the base weights, so non-tuned reads stay byte-identical.
    """
    cat = {"bullish": "trending", "bearish": "trending",
           "range": "ranging", "ranging": "ranging"}.get(regime)
    if cat is None:
        return dict(_W)
    w = dict(_W)
    for k, m in _REGIME_WEIGHT_MULTIPLIERS[cat].items():
        w[k] = round(w[k] * m, 2)
    return w


def _rsi_thresholds(symbol=None):
    """Per-instrument RSI extreme thresholds → (oversold, overbought).

    Unlisted / unknown / missing symbols fall back to the base 30/70. The
    XAU-specific default is applied by ``_evidence`` — the helper itself
    only tunes when given a symbol that has an offset.
    """
    os_, ob = _RSI_OVERSOLD, _RSI_OVERBOUGHT
    d = _RSI_THRESHOLD_OFFSETS.get(symbol)
    if d:
        os_, ob = _RSI_OVERSOLD + d[0], _RSI_OVERBOUGHT + d[1]
    return os_, ob


def _instrument_adapted_weights(base_weights: dict, symbol: str) -> dict:
    """Scale evidence weights according to the instrument's custom profile weighting."""
    try:
        from .instrument_profiles import get_instrument_profile
        profile = get_instrument_profile(symbol)
        if not profile or not profile.get("ok") or "weights" not in profile:
            return base_weights

        p_weights = profile["weights"]
        
        # Map our standard buckets from the profile weights
        smc_ict = p_weights.get("SMC_ICT", 0.20)
        liquidity = p_weights.get("LIQUIDITY", 0.20)
        momentum = p_weights.get("MOMENTUM", 0.20)
        volatility = p_weights.get("VOLATILITY", 0.20)
        
        # Macro can be represented by MACRO, DXY_YIELD, or CORRELATION in profiles
        macro = p_weights.get("MACRO")
        if macro is None:
            macro = p_weights.get("DXY_YIELD")
        if macro is None:
            macro = p_weights.get("CORRELATION")
        if macro is None:
            macro = 0.20

        # Source to bucket mapping
        mapping = {
            "struct_4h": smc_ict, "struct_1h": smc_ict, "fvg_4h": smc_ict, "fvg_1h": smc_ict,
            "ob_4h": smc_ict, "ob_1h": smc_ict, "ict_ote": smc_ict, "ict_sweep": smc_ict, "ict_model": smc_ict,
            "key": liquidity, "macro_smt": liquidity,
            "ema": momentum, "macd": momentum, "vwap": momentum, "volume": momentum,
            "bb_squeeze": volatility, "rsi": volatility,
            "macro_dxy": macro,
            "strategy_winner": max(smc_ict, liquidity, momentum, volatility)
        }

        adapted = {}
        for k, v in base_weights.items():
            weight_multiplier = mapping.get(k, 0.20)
            # Scale weight: profile weights average to 0.20 (sum to 1.0),
            # so multiply by 5.0 to keep average centered near base weights.
            adapted[k] = round(v * (weight_multiplier * 5.0), 2)
        return adapted
    except Exception:
        return base_weights



# ═════════════════════════════════════════════════════════════════════════════
#  Per-source collectors (each returns one evidence dict or None)
# ═════════════════════════════════════════════════════════════════════════════

def _ev_macd(snap, w=None):
    """MACD signal-line crossover + histogram direction (1H).

    Buy when the MACD line trades above its signal line with a positive,
    rising histogram (bullish momentum); sell for the mirror image.
    """
    w = _W if w is None else w
    m = ((snap.get("macd") or {}).get("1h")) or {}
    macd_l, sig, hist = m.get("macd"), m.get("signal"), m.get("histogram")
    prev_hist = m.get("prev_histogram")
    if not all(isinstance(x, (int, float)) for x in (macd_l, sig, hist)):
        return None
    if macd_l > sig and hist > 0:
        crossover = (prev_hist is not None and prev_hist <= 0)
        note = "fresh bullish crossover" if crossover else "positive momentum"
        return _ev("MACD momentum (1H)", "buy", w["macd"],
                   f"MACD {macd_l} > signal {sig}, hist {hist} ({note})")
    if macd_l < sig and hist < 0:
        crossover = (prev_hist is not None and prev_hist >= 0)
        note = "fresh bearish crossover" if crossover else "negative momentum"
        return _ev("MACD momentum (1H)", "sell", w["macd"],
                   f"MACD {macd_l} < signal {sig}, hist {hist} ({note})")
    return None


def _ev_bollinger(snap, w=None):
    """Bollinger Band squeeze + position (1H).

    In a squeeze, bandwidth is compressed to a fraction of its recent average
    — the classic pre-expansion setup. Price pinned near the lower band in a
    squeeze reads bullish (expansion expected up), near the upper band bearish.
    """
    w = _W if w is None else w
    b = ((snap.get("bollinger") or {}).get("1h")) or {}
    pct_b, squeeze = b.get("pct_b"), b.get("squeeze")
    if not isinstance(pct_b, (int, float)) or not squeeze:
        return None
    if pct_b <= _BB_LOWER:
        return _ev("BB squeeze (1H)", "buy", w["bb_squeeze"],
                   f"%B {pct_b} near lower band in squeeze — expansion expected")
    if pct_b >= _BB_UPPER:
        return _ev("BB squeeze (1H)", "sell", w["bb_squeeze"],
                   f"%B {pct_b} near upper band in squeeze — expansion expected")
    return None


def _ev_volume(snap, w=None):
    """Volume confirmation (1H) — uses session-aware RVOL when sufficient sample,
    falling back to 20-bar rolling ratio. Requires directional bar move.
    """
    w = _W if w is None else w
    v = ((snap.get("volume") or {}).get("1h")) or {}
    change = v.get("change_pct")
    if not isinstance(change, (int, float)):
        return None

    sess = v.get("session_rvol") or {}
    if sess.get("sample_sufficient") and isinstance(sess.get("rvol"), (int, float)):
        ratio = sess["rvol"]
        session_label = sess.get("session", "session")
        baseline_desc = f"{session_label} session baseline"
    else:
        ratio = v.get("ratio")
        baseline_desc = "rolling avg"

    if not isinstance(ratio, (int, float)):
        return None
    if ratio < _VOLUME_CONFIRM_RATIO:
        return None
    if change > 0:
        return _ev("Volume confirm (1H)", "buy", w["volume"],
                   f"volume {ratio}x {baseline_desc} on an up move (+{change}%)")
    if change < 0:
        return _ev("Volume confirm (1H)", "sell", w["volume"],
                   f"volume {ratio}x {baseline_desc} on a down move ({change}%)")
    return None


def _ev_vwap(snap, w=None, price=None):
    """VWAP position (1H) — price above VWAP is an intraday bullish bias,
    below is bearish. Only meaningful intraday, so this reads the 1H slot."""
    w = _W if w is None else w
    vw = ((snap.get("vwap") or {}).get("1h"))
    p = price if price is not None else (snap.get("bar_close") if snap.get("bar_close") is not None else snap.get("live_price"))
    if not isinstance(vw, (int, float)) or not isinstance(p, (int, float)):
        return None
    if p > vw:
        return _ev("VWAP (1H)", "buy", w["vwap"],
                   f"price {p} above VWAP {vw}")
    if p < vw:
        return _ev("VWAP (1H)", "sell", w["vwap"],
                   f"price {p} below VWAP {vw}")
    return None


def _ev_rsi_divergence(snap, w=None):
    """RSI divergence (1H) — price makes a lower low while RSI makes a higher
    low (bullish hidden strength) or the mirror image. A stronger signal than
    RSI extreme alone, so it carries the RSI family's weight.
    """
    w = _W if w is None else w
    d = ((snap.get("rsi_divergence") or {}).get("1h")) or {}
    t = d.get("type")
    if t == "bullish":
        return _ev("RSI divergence (1H)", "buy", w["rsi"],
                   d.get("detail") or "bullish divergence")
    if t == "bearish":
        return _ev("RSI divergence (1H)", "sell", w["rsi"],
                   d.get("detail") or "bearish divergence")
    return None


# ═════════════════════════════════════════════════════════════════════════════
#  Evidence collection
# ═════════════════════════════════════════════════════════════════════════════

def _evidence(snap, price, symbol="XAU/USD", instrument_adapted=False, strategy_winner=None):
    """Collect all independent evidence from the deterministic snapshot.

    Returns a list of evidence dicts — only items with real data are included.
    Weights are regime-adaptive (item 23) and RSI extremes use the
    per-instrument thresholds (item 24).
    """
    base_w = _adaptive_weights(_dominant_regime(snap))
    if strategy_winner and isinstance(strategy_winner, dict):
        score = strategy_winner.get("score", 70.0)
        base_w["strategy_winner"] = round(15.0 * (score / 75.0), 2)
    else:
        base_w["strategy_winner"] = 15.0

    w = _instrument_adapted_weights(base_w, symbol) if instrument_adapted else base_w
    os_, ob = _rsi_thresholds(symbol)
    ev = []
    s4 = (snap.get("structure") or {}).get("4h") or {}
    s1 = (snap.get("structure") or {}).get("1h") or {}
    r4, r1 = s4.get("regime"), s1.get("regime")
    # For spatial bar levels (FVG, OB, Key levels, VWAP), reference the bar
    # universe price when available to prevent basis offset distortion.
    spatial_price = snap.get("bar_close") if snap.get("bar_close") is not None else price

    # ── 4H SMC structure ────────────────────────────────────────────────────
    if r4 in ("bullish", "bearish"):
        ev.append(_ev(
            "4H SMC structure", "buy" if r4 == "bullish" else "sell",
            w["struct_4h"],
            f"{r4} ({s4.get('up_legs', '?')}↑ {s4.get('down_legs', '?')}↓)"))

    # ── 1H SMC structure ────────────────────────────────────────────────────
    if r1 in ("bullish", "bearish"):
        ev.append(_ev(
            "1H SMC structure", "buy" if r1 == "bullish" else "sell",
            w["struct_1h"],
            f"{r1} ({s1.get('up_legs', '?')}↑ {s1.get('down_legs', '?')}↓)"))

    # ── EMA trend alignment (1H) ────────────────────────────────────────────
    ema = ((snap.get("ema") or {}).get("1h") or {})
    e8, e21, e50 = ema.get("ema8"), ema.get("ema21"), ema.get("ema50")
    if all(isinstance(x, (int, float)) for x in (e8, e21, e50)):
        if e8 > e21 > e50:
            ev.append(_ev("EMA trend (1H)", "buy", w["ema"],
                          f"{e8} > {e21} > {e50} — bullish stack"))
        elif e8 < e21 < e50:
            ev.append(_ev("EMA trend (1H)", "sell", w["ema"],
                          f"{e8} < {e21} < {e50} — bearish stack"))

    # ── RSI divergence (stronger) OR RSI extreme (1H) ───────────────────────
    div = _ev_rsi_divergence(snap, w=w)
    if div is not None:
        ev.append(div)
    else:
        rsi = (snap.get("rsi") or {}).get("1h")
        if isinstance(rsi, (int, float)):
            if rsi <= os_:
                ev.append(_ev("RSI oversold (1H)", "buy", w["rsi"],
                              f"RSI {rsi} ≤ {os_}"))
            elif rsi >= ob:
                ev.append(_ev("RSI overbought (1H)", "sell", w["rsi"],
                              f"RSI {rsi} ≥ {ob}"))

    # ── FVG retracement side vs price ───────────────────────────────────────
    for iv, wiv in (("4h", w["fvg_4h"]), ("1h", w["fvg_1h"])):
        for z in (snap.get("fvg") or {}).get(iv, []):
            if z.get("side") == "bullish" and isinstance(z.get("top"), (int, float)):
                if z["top"] < spatial_price:
                    ev.append(_ev(f"FVG retracement ({iv.upper()})", "buy", wiv,
                                  f"price above bullish FVG {z['bottom']}-{z['top']}"))
                    break
            if z.get("side") == "bearish" and isinstance(z.get("bottom"), (int, float)):
                if z["bottom"] > spatial_price:
                    ev.append(_ev(f"FVG retracement ({iv.upper()})", "sell", wiv,
                                  f"price below bearish FVG {z['bottom']}-{z['top']}"))
                    break

    # ── Order block side vs price ───────────────────────────────────────────
    for iv, wiv in (("4h", w["ob_4h"]), ("1h", w["ob_1h"])):
        obs = ((snap.get("order_blocks") or {}).get(iv) or {})
        for z in (obs.get("bullish") or []):
            if isinstance(z.get("top"), (int, float)) and z["top"] < spatial_price:
                ev.append(_ev(f"Order block ({iv.upper()})", "buy", wiv,
                              f"bullish OB {z['bottom']}-{z['top']} below price"))
                break
        for z in (obs.get("bearish") or []):
            if isinstance(z.get("bottom"), (int, float)) and z["bottom"] > spatial_price:
                ev.append(_ev(f"Order block ({iv.upper()})", "sell", wiv,
                              f"bearish OB {z['bottom']}-{z['top']} above price"))
                break

    # ── Key-level proximity (0.3 % of price) ────────────────────────────────
    lvls = [lv["price"] for lv in (snap.get("key_levels") or [])]
    if lvls:
        above = [lv for lv in lvls if lv > spatial_price]
        below = [lv for lv in lvls if lv < spatial_price]
        near_a = min(above) if above else None
        near_b = max(below) if below else None
        if near_a is not None and near_b is not None:
            dist_a, dist_b = near_a - spatial_price, spatial_price - near_b
            threshold = spatial_price * 0.003
            if dist_a < threshold or dist_b < threshold:
                if dist_b <= dist_a:
                    ev.append(_ev("Key level support", "buy", w["key"],
                                  f"price near support {near_b}"))
                else:
                    ev.append(_ev("Key level resistance", "sell", w["key"],
                                  f"price near resistance {near_a}"))

    # ── MACD momentum (1H) ──────────────────────────────────────────────────
    m = _ev_macd(snap, w=w)
    if m is not None:
        ev.append(m)

    # ── Bollinger squeeze (1H) ───────────────────────────────────────────────
    b = _ev_bollinger(snap, w=w)
    if b is not None:
        ev.append(b)

    # ── Volume confirmation (1H) ─────────────────────────────────────────────
    v = _ev_volume(snap, w=w)
    if v is not None:
        ev.append(v)

    # ── VWAP position (1H) ───────────────────────────────────────────────────
    vw = _ev_vwap(snap, w=w, price=spatial_price)
    if vw is not None:
        ev.append(vw)

    # ── Macro & Intermarket evidence (DXY, SMT) ──────────────────────────────
    for m_ev in _ev_macro(snap, w=w):
        ev.append(m_ev)

    # ── Precision SMC / ICT evidence (OTE, Sweeps, Session Models) ───────────
    for ict_ev in _ev_ict(snap, w=w):
        ev.append(ict_ev)

    # ── Strategy Competition Winner ──────────────────────────────────────────
    if strategy_winner and isinstance(strategy_winner, dict):
        strat_id = strategy_winner.get("strategy_id")
        direction = strategy_winner.get("direction")
        score = strategy_winner.get("score", 70.0)
        side_map = {"LONG": "buy", "SHORT": "sell"}
        strat_side = side_map.get(direction)
        if strat_side:
            ev.append(_ev(
                f"Strategy winner ({strat_id})",
                strat_side,
                w.get("strategy_winner", 15.0),
                f"{direction} setup (score {score:.1f}/100)"
            ))

    return ev


def _ev_ict(snap, w=None):
    """Precision SMC / ICT evidence (OTE discount/premium, liquidity sweeps, and session models)."""
    w = _W if w is None else w
    ict = snap.get("ict") or {}
    ev_list = []

    # 1. OTE & Dealing Range Discount / Premium
    ote = ict.get("ote") or {}
    if ote.get("status") == "ok":
        zone = ote.get("current_zone")
        in_ote = ote.get("in_ote")
        if in_ote:
            if zone == "discount":
                ev_list.append(_ev("ICT Optimal Trade Entry (OTE)", "buy", w.get("ict_ote", 4),
                                   f"Price in 62-79% Discount OTE ({ote.get('ote_low')}-{ote.get('ote_high')})"))
            elif zone == "premium":
                ev_list.append(_ev("ICT Optimal Trade Entry (OTE)", "sell", w.get("ict_ote", 4),
                                   f"Price in 62-79% Premium OTE ({ote.get('ote_low')}-{ote.get('ote_high')})"))

    # 2. Liquidity Sweeps
    sweeps = (ict.get("sweeps") or {}).get("sweeps", [])
    for sw in sweeps:
        side = sw.get("side")
        if side in ("bullish", "buy"):
            ev_list.append(_ev("ICT Liquidity Sweep", "buy", w.get("ict_sweep", 4),
                               sw.get("detail", "Liquidity sweep confirmation")))
            break
        elif side in ("bearish", "sell"):
            ev_list.append(_ev("ICT Liquidity Sweep", "sell", w.get("ict_sweep", 4),
                               sw.get("detail", "Liquidity sweep confirmation")))
            break

    # 3. Session Models (London Judas / NY Silver Bullet)
    models = ict.get("session_models") or {}
    judas = models.get("london_judas") or {}
    if judas.get("detected") and judas.get("bias") in ("bullish", "bearish", "buy", "sell"):
        side = "buy" if judas["bias"] in ("bullish", "buy") else "sell"
        ev_list.append(_ev("London Judas Swing Model", side, w.get("ict_model", 3),
                           judas.get("detail", "London Judas Swing")))

    sb = models.get("ny_silver_bullet") or {}
    if sb.get("detected") and sb.get("bias") in ("bullish", "bearish", "buy", "sell"):
        side = "buy" if sb["bias"] in ("bullish", "buy") else "sell"
        ev_list.append(_ev("NY Silver Bullet Model", side, w.get("ict_model", 3),
                           sb.get("detail", "NY Silver Bullet")))

    # 4. ICT Killzones & HTF Level Sweeps (TradeForOpp)
    htf = ict.get("htf_levels") or {}
    if htf.get("pdl_swept") or htf.get("pwl_swept"):
        ev_list.append(_ev("HTF Liquidity Sweep (PDL/PWL)", "buy", 5,
                           f"Price swept prior low ({htf.get('pdl')}) into discount demand"))
    if htf.get("pdh_swept") or htf.get("pwh_swept"):
        ev_list.append(_ev("HTF Liquidity Sweep (PDH/PWH)", "sell", 5,
                           f"Price swept prior high ({htf.get('pdh')}) into premium supply"))

    # 5. Volumetric Order Block Manipulation Raids (LuxAlgo Order Flow)
    v_obs = ict.get("volumetric_obs") or {}
    for raid in v_obs.get("manipulation_raids", []):
        if "BULLISH" in raid.get("side", ""):
            ev_list.append(_ev("Volumetric Manipulation Raid", "buy", 6,
                               raid.get("description", "Demand raid reclaim")))
        elif "BEARISH" in raid.get("side", ""):
            ev_list.append(_ev("Volumetric Manipulation Raid", "sell", 6,
                               raid.get("description", "Supply raid reclaim")))

    # 6. Auto Fib Golden Pocket (TradingView Auto Fib)
    auto_fib = ict.get("auto_fib") or {}
    if auto_fib.get("in_golden_pocket"):
        fib_dir = auto_fib.get("impulse_direction")
        if fib_dir == "BULLISH_EXPANSION":
            ev_list.append(_ev("Auto Fib Golden Pocket (0.618-0.65)", "buy", 5,
                               "Price testing 0.618-0.65 Golden Pocket in bullish expansion"))
        elif fib_dir == "BEARISH_EXPANSION":
            ev_list.append(_ev("Auto Fib Golden Pocket (0.618-0.65)", "sell", 5,
                               "Price testing 0.618-0.65 Golden Pocket in bearish expansion"))

    # 7. Volumetric Supply & Demand Fresh Zone (BOSWaves)
    sd = ict.get("supply_demand_zones") or {}
    for zone in sd.get("active_sd_zones", []):
        if "FRESH" in zone.get("status", ""):
            z_type = zone.get("type")
            if z_type == "DEMAND":
                ev_list.append(_ev("Fresh Volumetric Demand Zone", "buy", 4,
                                   f"Untested fresh demand at {zone.get('poc')}"))
            elif z_type == "SUPPLY":
                ev_list.append(_ev("Fresh Volumetric Supply Zone", "sell", 4,
                                   f"Untested fresh supply at {zone.get('poc')}"))

    # 8. 4H Value Zone + 30M Inversion + 5M Structure Shift & Tape Absorption -> Target VWAP
    four_h_strat = ict.get("four_hour_vwap_strategy") or {}
    if four_h_strat.get("setup_detected") or (four_h_strat.get("confluence_score", 0) >= 60):
        strat_bias = four_h_strat.get("bias", "BUY").lower()
        ev_list.append(_ev("4H Value Zone & VWAP Inversion", strat_bias, 6,
                           four_h_strat.get("status_description", "4H Value Zone + 30M Inversion + 5M MSS -> Target VWAP")))

    return ev_list


def _ev_macro(snap, w=None):
    """Macro & Intermarket evidence (DXY trend, US10Y yields, and SMT divergence).
    Returns list of evidence dicts.
    """
    w = _W if w is None else w
    macro = snap.get("macro") or {}
    ev_list = []

    # DXY trend / bias for Gold
    dxy = macro.get("dxy") or {}
    dxy_bias = dxy.get("bias_for_gold")
    if dxy.get("status") == "ok" and dxy_bias in ("bullish", "bearish"):
        side = "buy" if dxy_bias == "bullish" else "sell"
        trend_desc = "bearish/falling" if side == "buy" else "bullish/rising"
        ev_list.append(_ev(
            "DXY Dollar Trend", side, w.get("macro_dxy", 4),
            f"DXY {dxy.get('price')} {trend_desc} ({dxy.get('change_pct', 0):+.2f}%) — {side.upper()} tailwind for Gold"
        ))

    # SMT divergence (Gold vs Silver)
    smt = macro.get("smt") or {}
    smt_type = smt.get("type")
    if smt.get("status") == "ok" and smt_type in ("bullish", "bearish"):
        side = "buy" if smt_type == "bullish" else "sell"
        ev_list.append(_ev(
            "SMT Divergence (XAU/XAG)", side, w.get("macro_smt", 3),
            smt.get("detail", f"{smt_type} SMT divergence")
        ))

    return ev_list


# ═════════════════════════════════════════════════════════════════════════════
#  Direction vote
# ═════════════════════════════════════════════════════════════════════════════

def _vote(evidence):
    """Aggregate evidence into a directional vote.

    ALWAYS returns a direction (buy or sell) when evidence exists — never None
    when buy + sell > 0.  When agreement is below the floor, the side with
    more weight is chosen (with multi-timeframe tie-breaking for exact ties).
    This eliminates the NEUTRAL/WAIT regression: the board must always pick
    the best-available side.
    """
    buy = sum(e["weight"] for e in evidence if e["side"] == "buy")
    sell = sum(e["weight"] for e in evidence if e["side"] == "sell")
    total = buy + sell
    if total == 0:
        return None, 0.0, buy, sell
    agreement = max(buy, sell) / total
    if agreement >= _AGREE_FLOOR:
        side = "buy" if buy > sell else "sell"
        return side, agreement, buy, sell
    # Agreement below floor — still pick the better side instead of NEUTRAL.
    if buy != sell:
        side = "buy" if buy > sell else "sell"
        return side, agreement, buy, sell
    # Exact tie — use multi-timeframe tie-breaker (always returns buy/sell).
    # Pass empty snap since _vote() does not carry the snapshot; the tie-breaker
    # will fall through to the default (buy) when no TF data is available.
    from .board import _apply_tie_breaker
    side, _adj = _apply_tie_breaker({}, buy, sell)
    return side, agreement, buy, sell


# ═════════════════════════════════════════════════════════════════════════════
#  Trade Quality
# ═════════════════════════════════════════════════════════════════════════════

def _quality(buy, sell):
    """Base quality: agreement × 62 % + evidence coverage × 38 %, scaled 0-100."""
    total = buy + sell
    if total == 0:
        return 0
    agreement = max(buy, sell) / total
    coverage = total / _MAX_W
    return int(round(100 * (_QUALITY_AGREEMENT_WEIGHT * agreement
                            + _QUALITY_COVERAGE_WEIGHT * min(coverage, 1.0))))


def _direction_label(side, quality):
    """Map (side, quality) → (strength, visual state label).

    Quality bands here (strong>=72, moderate>=50, floor>=38) are AUTHORITATIVE
    for UI display and intentionally differ from scoring.py's independent
    check thresholds (>=80/65/50/35): the board measures signal strength from
    evidence voting, while scoring.py measures rule-compliance deductions on
    the resulting signal. They serve different purposes by design — do not
    "align" them.

    NEVER returns NEUTRAL when side is set — the pipeline requires every
    active signal to carry a directional label (BUY or SELL). Low-quality
    setups are labelled honestly (e.g. "WEAK BUY") but never collapsed to
    NEUTRAL.
    """
    if side is None:
        return "neutral", "NEUTRAL"
    direction = "buy" if side == "buy" else "sell"
    if quality >= _STRONG:
        strength, word = "strong", "STRONG"
    elif quality >= _WEAK_FLOOR:
        strength, word = "moderate", ""
    else:
        strength, word = "weak", "WEAK"
    label = f"{word} {'BUY' if direction == 'buy' else 'SELL'}".strip()
    return strength, label
