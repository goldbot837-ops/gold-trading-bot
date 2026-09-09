"""
Deterministic Signal Board engine for the advanced package.

The board is the PRIMARY result of an Advanced Analyzing run: a professional,
best-effort BUY / SELL / NEUTRAL read with a transparent Trade Quality
(0-100) score computed entirely from real, current market data. It does NOT
require perfect confluence — the strongest evidence-backed direction available
from partial evidence is selected, honestly scored, and professionally
presented.

Design contract
---------------
  * Every number on the board comes from the deterministic indicator snapshot
    (structure, FVG / OB zones, EMAs, RSI, ATR, key levels, liquidity)
    built in snapshot.py from live market data — nothing is invented.
  * Direction is the weighted vote of independent, code-enforced evidence
    (see evidence.py): 4H / 1H SMC structure, EMA trend, FVG retracement
    side, order block side, RSI extreme or divergence, key-level proximity,
    MACD momentum, Bollinger squeeze, volume confirmation, and VWAP position.
  * Trade Quality (0-100) = agreement × coverage, then penalized by concrete
    rule breaks (conflicting timeframes, entry unreachable, R:R below the
    knowledge-base floor). It is a SETUP-QUALITY score, never a probability.
  * Levels (entry / SL / invalidation / TP1-3) come from board_levels.py,
    computed from structure: ATR-relative stop below the demand / above
    supply, targets at opposing liquidity / key levels / ATR extension. R:R
    is reported and flagged against the RISK_MODEL floor.
  * The verdict is ALWAYS TRADE with a LONG/SHORT direction. When no price or
    no directional evidence is available the board is marked blocked /
    unavailable (blocked=True) rather than returned NEUTRAL — the absence of a
    tradeable setup is surfaced as a blocked, degraded signal, never as a "wait"
    verdict. Direction is the tie-breaker's best answer even on thin evidence.

This module never raises — every missing-data path produces a structured
blocked / unavailable result so the board is always visible.
"""
import math

from .board_levels import MIN_RR, RR_EXTREME, _levels_for, _round
from .config import (
    AGREE_FLOOR as _AGREE_FLOOR,
    PEN_CONFLICT as _PEN_CONFLICT,
    PEN_ENTRY_FAR as _PEN_ENTRY_FAR,
    PEN_RR_EXTREME as _PEN_RR_EXTREME,
    PEN_RR_FLOOR as _PEN_RR_FLOOR,
    PEN_TIGHT_SL as _PEN_TIGHT_SL,
    QUALITY_MODERATE as _MODERATE,
    QUALITY_STRONG as _STRONG,
    QUALITY_WEAK_FLOOR as _WEAK_FLOOR,
    TIGHT_SL_PCT as _TIGHT_SL_PCT,
)
from .evidence import _direction_label, _evidence, _quality, _vote
from .validate_levels import validate_levels

# Intraday chart timeframes use the 1H ATR scaled to their timeframe so a 30m
# setup never generates targets from the 4H ATR. Square-root-of-time scaling.
_INTRADAY_TFS = ("5m", "15m", "30m", "1h")
_ATR_SCALE = {"5m": 1.0 / math.sqrt(12.0),
              "15m": 1.0 / 2.0,
              "30m": 1.0 / math.sqrt(2.0),
              "1h": 1.0}


def _chart_atr(snap):
    """ATR used for structural levels, scaled to the chart's timeframe.

    A 30m chart must not build targets from the 4H ATR (~6,500-pt swing on a
    BTC setup). Intraday charts use the 1H ATR scaled by square-root-of-time;
    4H+ charts keep the 4H ATR. The button flow (no chart_timeframe) is the
    intraday engine's default entry, so it uses the 1H ATR — never the 4H ATR,
    which would hand a chartless analysis multi-day targets.
    """
    a = snap.get("atr") or {}
    a1, a4 = a.get("1h"), a.get("4h")
    tf = (snap.get("chart_timeframe") or "").lower()
    if not tf:
        return a1 or a4
    if tf in _ATR_SCALE and a1:
        return a1 * _ATR_SCALE[tf]
    return a4 or a1


def _quality_label(score):
    if score >= _STRONG:    return "Very High"
    if score >= _MODERATE:  return "High"
    if score >= _WEAK_FLOOR: return "Moderate"
    return "Low"


def _apply_tie_breaker(snap, buy_weight, sell_weight):
    """
    Apply tie-breaking logic when evidence is perfectly balanced (buy_weight == sell_weight).
    Even with mixed evidence, must select LONG or SHORT, never return NEUTRAL.

    Uses higher-timeframe bias, market structure, momentum, and other factors
    to determine the stronger directional opportunity.
    """
    # If weights are not actually equal, return as-is (should not happen in practice)
    if abs(buy_weight - sell_weight) > 0.001:
        if buy_weight > sell_weight:
            return "buy", buy_weight
        else:
            return "sell", sell_weight

    # Perfect tie - apply tie-breaking logic
    # 1. Check higher-timeframe (4H) structure bias
    structure_4h = (snap.get("structure") or {}).get("4h") or {}
    regime_4h = structure_4h.get("regime")

    # 2. Check lower-timeframe (1H) momentum
    structure_1h = (snap.get("structure") or {}).get("1h") or {}
    regime_1h = structure_1h.get("regime")

    # 3. Check EMA alignment
    ema = snap.get("ema") or {}
    ema_fast = ema.get("9") or ema.get("fast")
    ema_slow = ema.get("21") or ema.get("slow")

    # 4. Check price relative to key levels
    price = snap.get("live_price")
    key_levels = snap.get("key_levels") or {}
    resistance = key_levels.get("resistance", [])
    support = key_levels.get("support", [])

    # Tie-breaking decision logic
    long_score = 0
    short_score = 0

    # Higher-timeframe bias (4H) - strong weight
    if regime_4h == "bullish":
        long_score += 3
    elif regime_4h == "bearish":
        short_score += 3

    # Lower-timeframe momentum (1H) - medium weight
    if regime_1h == "bullish":
        long_score += 2
    elif regime_1h == "bearish":
        short_score += 2

    # EMA alignment - medium weight
    if ema_fast and ema_slow and price:
        if ema_fast > ema_slow and price > ema_fast:
            long_score += 2  # Bullish alignment
        elif ema_fast < ema_slow and price < ema_fast:
            short_score += 2  # Bearish alignment

    # Price relative to key levels - lower weight
    if price and resistance and support:
        nearest_resistance = min([r for r in resistance if r > price], default=float('inf'))
        nearest_support = max([s for s in support if s < price], default=0)

        if nearest_resistance != float('inf') and nearest_support != 0:
            dist_to_resistance = abs(nearest_resistance - price)
            dist_to_support = abs(price - nearest_support)

            # If closer to resistance, more likely to go short (rejection)
            # If closer to support, more likely to go long (bounce)
            if dist_to_support < dist_to_resistance:
                long_score += 1
            else:
                short_score += 1

    # Volume confirmation - lower weight
    volume = snap.get("volume") or {}
    session_rvol = (volume.get("1h") or {}).get("session_rvol")
    if session_rvol:
        # High RVOL suggests continuation of current move
        # We'll use the price action to infer direction
        if price and ema_fast and ema_slow:
            if price > ema_fast and ema_fast > ema_slow:
                long_score += 1  # Uptrend with volume
            elif price < ema_fast and ema_fast < ema_slow:
                short_score += 1  # Downtrend with volume

    # Default decision based on scores
    if long_score > short_score:
        return "buy", buy_weight
    elif short_score > long_score:
        return "sell", sell_weight
    else:
        # If still tied, default to the direction of higher timeframe
        if regime_4h == "bullish":
            return "buy", buy_weight
        elif regime_4h == "bearish":
            return "sell", sell_weight
        else:
            # If 4H is ranging, check 1H
            if regime_1h == "bullish":
                return "buy", buy_weight
            elif regime_1h == "bearish":
                return "sell", sell_weight
            else:
                # Last resort: check if price is above or below VWAP as momentum indicator
                vwap = snap.get("vwap")
                if vwap and price:
                    if price > vwap:
                        return "buy", buy_weight
                    else:
                        return "sell", sell_weight
                else:
                    # Absolute default: slight long bias (historical tendency)
                    return "buy", buy_weight


def _directional_confidence(side, agreement, quality):
    """Directional confidence measures consensus between BUY vs SELL evidence.

    Distinct from Setup Quality (which measures indicator/structure evidence depth).
    A setup can have High Setup Quality (68/100) but Low Directional Confidence
    when indicators are deep but directionally split.

    NEVER returns "NONE" when side is set — the pipeline invariant requires
    every active signal to carry a directional confidence (LOW/MODERATE/HIGH/
    VERY HIGH).  Low agreement or quality simply maps to "LOW" instead of
    "NONE".
    """
    if side is None:
        return "NONE"
    if agreement is not None:
        if agreement >= 0.80:
            return "VERY HIGH" if quality >= _STRONG else "HIGH"
        if agreement >= 0.65:
            return "MODERATE"
    return "LOW"


# ═════════════════════════════════════════════════════════════════════════════
#  Supporting / conflicting lists & risk summary
# ═════════════════════════════════════════════════════════════════════════════

def _conflicts_and_support(evidence, side):
    supporting, conflicting = [], []
    for e in evidence:
        if e["side"] == side:
            supporting.append(e["name"])
        elif e["side"] is not None and e["side"] != side:
            conflicting.append(e["name"])
    return supporting, conflicting


def _risk_levels(snap):
    liq = snap.get("liquidity") or {}
    above, below = liq.get("nearest_above"), liq.get("nearest_below")
    parts = []
    if above: parts.append(f"buy-stops / liquidity above at {above} (sweep risk)")
    if below: parts.append(f"sell-stops / liquidity below at {below} (sweep risk)")
    return {"above": above, "below": below,
            "summary": "; ".join(parts) if parts else "no liquidity levels identified"}


def _why_signal(side, evidence, rr_ok, levels_dict):
    """Concise deterministic 'Why this signal?' line for a chosen side."""
    if side is None:
        return ("Evidence exists across timeframes and indicators — directional "
                "resolution applied. Quality is low due to mixed signals.")
    items = []
    fav = [e for e in evidence if e["side"] == side]
    against = [e for e in evidence if e["side"] is not None and e["side"] != side]
    direction = "buy-side" if side == "buy" else "sell-side"
    items.append(f"{len(fav)} of {len(evidence)} evidence groups favor {direction}")
    for e in fav[:3]:
        items.append(f"{e['name']}: {e['detail']}")
    if against:
        items.append("Conflicting: " + ", ".join(e["name"] for e in against[:2]))
    if not rr_ok and levels_dict:
        items.append(f"R:R below {MIN_RR} floor — wait for a better entry or skip")
    return "; ".join(items)



def _data_status(snap, quote):
    """Determine the price data status for the board display."""
    src = snap.get("sources", {})
    q_src = str((quote or {}).get("source") or "").lower()
    if "gold-api" in q_src:
        return {"label": "LIVE", "detail": "gold-api.com (real-time tick)",
                "ok": True}
    if "yfinance fast" in q_src or q_src == "yfinance":
        return {"label": "LIVE", "detail": "yfinance fast-quote (live tick)",
                "ok": True}
    if "twelve" in q_src or any("twelve" in str(s).lower() for s in src.values()):
        return {"label": "REALTIME", "detail": "Twelve Data (1-5 min delay)",
                "ok": True}
    if any(str(s).startswith("yfinance") for s in src.values()):
        return {"label": "DELAYED", "detail": "yfinance (fallback)",
                "ok": False}
    if src:
        return {"label": "CACHED", "detail": "cached / last available",
                "ok": False}
    return {"label": "UNAVAILABLE", "detail": "no live data source available",
            "ok": False}


def _data_sources(snap, quote):
    """Distinguish the live-tick source from the historical-bar sources so the
    UI can show where each displayed number actually came from. `mixed` is True
    only when the price tick and the bars come from different providers —
    that is the case that needs a visible explanation. `note` provides
    additional context when bar sources are futures while the live tick is spot."""
    src = snap.get("sources") or {}
    price_src = (quote or {}).get("source")

    def _prov(s):
        if not s:
            return None
        s_str = str(s).lower()
        if "twelve data" in s_str:
            return "twelve data"
        if "yfinance" in s_str:
            return "yfinance"
        if "gold-api" in s_str:
            return "gold-api.com"
        return s_str.split("(")[0].strip()

    bar_srcs = {s for s in (src.get("4h"), src.get("1h")) if s}
    bar_provs = {_prov(s) for s in bar_srcs}
    price_prov = _prov(price_src)
    mixed = bool(price_prov and bar_provs and price_prov not in bar_provs)

    # Detect price vs bar universe
    is_futures_bars = any("COMEX futures" in str(s) for s in bar_srcs)
    is_spot_price = bool(price_src and ("gold-api" in str(price_src) or "spot" in str(price_src)))

    fut_tickers = sorted({s.split("(")[1].split(",")[0].strip()
                          for s in bar_srcs if "COMEX futures" in s and "(" in s})

    price_type = "spot" if (is_spot_price or not is_futures_bars) else "futures"
    bars_type = "futures" if is_futures_bars else "spot"
    universe_consistent = (price_type == bars_type == "spot") or (price_type == bars_type == "futures" and not mixed)
    basis_status = "aligned" if universe_consistent else "mixed_basis"

    note = None
    if is_futures_bars and is_spot_price:
        note = (f"Historical bars from COMEX futures ({', '.join(fut_tickers) if fut_tickers else 'GC=F'}); "
                "live tick is spot. The futures-spot basis can vary.")
    elif not universe_consistent and mixed:
        note = (f"Price source ({price_src}) and bar sources ({', '.join(sorted(bar_provs))}) "
                "come from different providers.")

    price_st = _data_status(snap, quote)
    freshness = "fresh" if price_st.get("ok") else "stale"

    result = {
        "price": price_src,
        "4h": src.get("4h"),
        "1h": src.get("1h"),
        "mixed": mixed,
        "price_type": price_type,
        "bars_type": bars_type,
        "universe_consistent": universe_consistent,
        "basis_status": basis_status,
        "freshness": freshness,
    }
    if note:
        result["note"] = note
    return result


# ═════════════════════════════════════════════════════════════════════════════
#  Main API
# ═════════════════════════════════════════════════════════════════════════════

def compute_board(snap, *, instrument="XAU/USD", quote=None,
                  decimals=2, warnings=None, symbol="XAU/USD",
                  instrument_adapted=False, strategy_winner=None):
    """Build the full deterministic Signal Board from a snapshot.

    Returns a JSON-safe dict with every board field. Never raises — missing
    data produces an honest neutral / unavailable result. ``symbol`` is the
    canonical market symbol (e.g. "XAU/USD") used only for Phase-6 tuning
    (per-instrument RSI thresholds); ``instrument`` stays the display label.
    """
    warnings = warnings or []
    price = snap.get("live_price")
    if price is None:
        # No price → the board cannot compute directionally, but it must NOT
        # return a WAIT verdict. Return a BLOCKED / unavailable board (blocked
        # and degraded, direction_state "UNAVAILABLE") so downstream execution
        # eligibility rejects it while the Brain stays free to act on whatever
        # other evidence exists.
        return _blocked_board("No price data — board cannot be computed.",
                              snap, instrument, quote, decimals)

    # ── Evidence & direction ────────────────────────────────────────────────
    evidence = _evidence(snap, price, symbol=symbol, instrument_adapted=instrument_adapted, strategy_winner=strategy_winner)
    side, agreement, buy, sell = _vote(evidence)

    # Safety net: if _vote() returned None (zero total evidence), apply
    # tie-breaker so the board always has a direction.  The tie-breaker
    # inspects 4H structure, 1H momentum, EMAs, key levels, volume and
    # VWAP — it always picks buy or sell.
    if side is None and (buy + sell) > 0:
        side, _adj = _apply_tie_breaker(snap, buy, sell)

    # ── Base quality ────────────────────────────────────────────────────────
    quality = _quality(buy, sell)
    strength, direction_label = _direction_label(side, quality)
    dir_conf = _directional_confidence(side, agreement, quality)
    agree_pct = round(agreement * 100, 1) if agreement else 0.0

    # ── Structural levels (if directional) ──────────────────────────────────
    atr = _chart_atr(snap)
    chart_tf = (snap.get("chart_timeframe") or "").lower()
    levels_dict, levels_err = None, None
    entry_zone = stop_loss = invalidation = None
    tp1 = tp2 = tp3 = rr_str = rr_val = rr_ok = None
    entry_kind = None
    entry_note = ""

    if side:
        levels_dict, levels_err = _levels_for(snap, side, price, atr, decimals,
                                              tf=chart_tf or None)
        if levels_dict:
            # ── Validate & sanitize levels before they reach the board ──────
            levels_dict, val_issues = validate_levels(
                levels_dict, side=side, price=price, atr=atr,
                decimals=decimals, tf=chart_tf or None)
            if levels_dict:
                entry_zone = levels_dict["entry_zone"]
                stop_loss = levels_dict["stop_loss"]
                invalidation = levels_dict["invalidation"]
                tp1 = levels_dict["target_1"]
                tp2 = levels_dict["target_2"]
                tp3 = levels_dict["target_3"]
                rr_str = levels_dict["reward_risk"]
                rr_val = levels_dict["rr_value"]
                rr_ok = levels_dict["rr_ok"]
                entry_kind = levels_dict["entry_kind"]
                entry_note = levels_dict["entry_note"]
                warnings.extend(val_issues)
            else:
                # Validation found irrecoverable issues (e.g. price-scale
                # mismatch) — report the honest reason and drop the levels.
                levels_dict = None
                levels_err = ("Levels rejected by validation layer: " +
                              "; ".join(val_issues) if val_issues else
                              "Levels rejected by validation layer.")

    # ── Penalties ───────────────────────────────────────────────────────────
    penalties = []
    r4 = ((snap.get("structure") or {}).get("4h") or {}).get("regime")
    r1 = ((snap.get("structure") or {}).get("1h") or {}).get("regime")
    if side and r4 in ("bullish", "bearish") and r1 in ("bullish", "bearish"):
        mapped = {"bullish": "buy", "bearish": "sell"}
        if mapped.get(r4) != mapped.get(r1):
            quality = max(0, quality - _PEN_CONFLICT)
            penalties.append(f"4H and 1H structure conflict ({r4} / {r1})")

    if side and levels_dict:
        slip = abs(entry_zone.get("low", price) - price) / price if price else 0
        if slip > 0.008:
            quality = max(0, quality - _PEN_ENTRY_FAR)
            penalties.append("entry zone far from current price (wait for retrace)")
        if not rr_ok:
            quality = max(0, quality - _PEN_RR_FLOOR)
            penalties.append(f"R:R {rr_str} below {MIN_RR} floor")
        # Extreme R:R — flag, not rejection: a huge ratio usually means the
        # stop is noise-tight or the target is aspirational, so the reward
        # side is not a realistic expectation.
        if levels_dict.get("extreme_rr"):
            quality = max(0, quality - _PEN_RR_EXTREME)
            penalties.append(
                f"R:R {rr_str} is extreme (> {RR_EXTREME}:1) — tight stop or "
                f"distant target")
        # Tight stop relative to price — a stop that is a fraction of a percent
        # of price will be hit by noise before the thesis resolves.
        if stop_loss and entry_zone and price:
            ref = entry_zone.get("low") if side == "buy" else entry_zone.get("high")
            risk_pct = abs(ref - stop_loss) / price if ref else 0.0
            if risk_pct < _TIGHT_SL_PCT:
                quality = max(0, quality - _PEN_TIGHT_SL)
                penalties.append(
                    f"stop {risk_pct * 100:.2f}% from entry — noise-stop risk")

    quality = max(0, min(100, quality))
    strength, direction_label = _direction_label(side, quality)

    # ── Supporting / conflicting / risk / why ───────────────────────────────
    supporting, conflicting = _conflicts_and_support(evidence, side)
    risk = _risk_levels(snap)
    why = _why_signal(side, evidence, rr_ok, levels_dict)

    # ── Extreme R:R explanation (displayed under the R:R level) ─────────────
    extreme_rr = rr_val is not None and rr_val > RR_EXTREME
    extreme_rr_note = None
    if extreme_rr:
        extreme_rr_note = (
            f"R:R {rr_str} is extreme — usually a noise-tight stop or an "
            "aspirational target. The reward side is a stretch, not an "
            "expectation; verify the stop is not below normal volatility.")

    # ── Verdict: always TRADE — direction comes from the best evidence ─────
    tradeable = direction_label != "NEUTRAL"
    if tradeable:
        quality_warning = None
    elif side:
        quality_warning = ("Direction identified but quality fell below the tradeable "
                           "floor after penalties (" + "; ".join(penalties) +
                           "). Signal is directional but quality is low.")
    else:
        quality_warning = ("Insufficient evidence for a strong directional call — "
                           "evidence is balanced or missing.")

    # ── Data status & timeframe summary ─────────────────────────────────────
    data_status = _data_status(snap, quote)
    tf_parts = []
    sources = snap.get("sources") or {}
    if "4h" in sources or (r4 and r4 != "insufficient"):
        tf_parts.append(f"4H ({r4 if (r4 and r4 != 'insufficient') else 'data OK'})")
    if "1h" in sources or (r1 and r1 != "insufficient"):
        tf_parts.append(f"1H ({r1 if (r1 and r1 != 'insufficient') else 'data OK'})")
    timeframe = " / ".join(tf_parts) if tf_parts else "no timeframe data"

    # Determine Multi-Timeframe Structure State
    mtf_state = "TRENDING"
    if r4 == "ranging" or r1 == "ranging":
        mtf_state = "CONSOLIDATION"
    elif r4 in ("bullish", "bearish") and r1 in ("bullish", "bearish") and r4 != r1:
        mtf_state = "RETRACEMENT"

    return {
        "instrument": instrument,
        "live_price": _round(price, decimals),
        "atr": atr,
        "chart_timeframe": chart_tf or None,
        "price_status": data_status,
        "timeframe": timeframe,
        "ist_time": snap.get("ist_time"),
        "current_session": snap.get("current_session"),
        "direction": side,
        "direction_state": direction_label,
        "directional_confidence": dir_conf,
        "directional_agreement_pct": agree_pct,
        "strength": strength,
        "trade_quality": quality,
        "quality_label": _quality_label(quality),
        "entry_zone": entry_zone,
        "entry_kind": entry_kind,
        "entry_note": entry_note,
        "stop_loss": stop_loss,
        "invalidation": invalidation,
        "target_1": tp1,
        "target_2": tp2,
        "target_3": tp3,
        "dollar_values": (levels_dict or {}).get("dollar_values") or {},
        "sl_dollar": (levels_dict or {}).get("sl_dollar"),
        "tp1_dollar": (levels_dict or {}).get("tp1_dollar"),
        "tp2_dollar": (levels_dict or {}).get("tp2_dollar"),
        "tp3_dollar": (levels_dict or {}).get("tp3_dollar"),
        "sl_summary": (levels_dict or {}).get("sl_summary"),
        "tp1_summary": (levels_dict or {}).get("tp1_summary"),
        "tp2_summary": (levels_dict or {}).get("tp2_summary"),
        "tp3_summary": (levels_dict or {}).get("tp3_summary"),
        "lots": (levels_dict or {}).get("lots"),
        "ounces": (levels_dict or {}).get("ounces"),
        "target_risk_dollars": (levels_dict or {}).get("target_risk_dollars"),
        "target_source": (levels_dict or {}).get("target_source") or {},
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_ok,
        "extreme_rr": extreme_rr,
        "extreme_rr_note": extreme_rr_note,
        "confluence": [e for e in evidence if e["side"] == side],
        "supporting_strategies": supporting,
        "conflicting_strategies": conflicting,
        "risk_levels": risk,
        "why_signal": why,
        "penalties": penalties,
        "levels_note": levels_err,
        "evidence": evidence,
        "warnings": warnings,
        "sources": snap.get("sources") or {},
        "data_sources": _data_sources(snap, quote),
        "session_rvol": ((snap.get("volume") or {}).get("1h") or {}).get("session_rvol"),
        "macro": snap.get("macro") or {},
        "ict": snap.get("ict") or {},
        "verdict": "TRADE",
        "quality_warning": quality_warning,
        "multi_timeframe_state": mtf_state,
        "data_freshness": snap.get("data_freshness"),
    }


def _blocked_board(reason, snap, instrument, quote, decimals=2):
    """BLOCKED / unavailable board when no price or no directional evidence.

    This is NOT a WAIT verdict. The board stays verdict-agnostic (verdict
    "TRADE" so downstream verdict checks pass, but direction UNAVAILABLE and
    blocked=True) and every level field is None. Execution eligibility rejects
    blocked boards; the lifecycle marks the signal BLOCKED. Direction may be
    back-filled downstream from other evidence — never from here.
    """
    return {
        "instrument": instrument,
        "live_price": _round(snap.get("live_price"), decimals),
        "atr": None,
        "chart_timeframe": None,
        "price_status": _data_status(snap, quote),
        "timeframe": "no timeframe data",
        "ist_time": snap.get("ist_time"),
        "current_session": snap.get("current_session"),
        "direction": None,
        "direction_state": "UNAVAILABLE",
        "directional_confidence": "NONE",
        "directional_agreement_pct": 0.0,
        "strength": "neutral",
        "trade_quality": 0,
        "quality_label": "N/A",
        "entry_zone": None,
        "entry_kind": None,
        "entry_note": None,
        "stop_loss": None,
        "invalidation": None,
        "target_1": None,
        "target_2": None,
        "target_3": None,
        "reward_risk": None,
        "rr_value": None,
        "rr_ok": False,
        "extreme_rr": False,
        "extreme_rr_note": None,
        "confluence": [],
        "supporting_strategies": [],
        "conflicting_strategies": [],
        "risk_levels": _risk_levels(snap),
        "why_signal": reason,
        "penalties": [],
        "levels_note": reason,
        "evidence": [],
        "warnings": [],
        "sources": snap.get("sources") or {},
        "data_sources": _data_sources(snap, quote),
        "session_rvol": None,
        "macro": snap.get("macro") or {},
        "ict": snap.get("ict") or {},
        "verdict": "TRADE",
        "blocked_reason": reason,
        "blocked": True,
    }


# ═════════════════════════════════════════════════════════════════════════════
#  Prompt helpers (for the LLM system prompt)
# ═════════════════════════════════════════════════════════════════════════════

def board_for_prompt(board):
    """Compact text version of the deterministic board for the LLM prompt."""
    lines = [
        f"DETERMINISTIC SIGNAL BOARD (code-enforced ground truth, {board['instrument']}):",
        f"direction: {board['direction_state']} (setup quality {board['trade_quality']}/100, directional confidence {board.get('directional_confidence', 'NONE')})",
        f"price: {board['live_price']}  session: {board.get('current_session')}",
        f"timeframe: {board['timeframe']}",
    ]
    if (board.get("data_sources") or {}).get("note"):
        lines.append(f"data note: {board['data_sources']['note']}")
    if board.get("macro") and board["macro"].get("summary"):
        lines.append(f"macro / intermarket: {board['macro']['summary']}")
    if board.get("ict") and board["ict"].get("summary"):
        lines.append(f"precision SMC / ICT: {board['ict']['summary']}")
    if board.get("session_rvol"):
        srv = board["session_rvol"]
        if srv.get("sample_sufficient") and srv.get("rvol") is not None:
            lines.append(f"session RVOL ({srv.get('session')}): {srv.get('rvol')}x ({srv.get('interpretation')})")
    if board.get("entry_zone"):
        ez = board["entry_zone"]
        lines.append(f"entry {ez['low']}-{ez['high']} ({board.get('entry_kind')})")
    if board.get("stop_loss"):    lines.append(f"SL: {board['stop_loss']}")
    if board.get("invalidation"): lines.append(f"invalidation: {board['invalidation']}")
    for i, key in enumerate(("target_1", "target_2", "target_3"), 1):
        if board.get(key): lines.append(f"TP{i}: {board[key]}")
    if board.get("reward_risk"):  lines.append(f"R:R: {board['reward_risk']}")
    if board.get("confluence"):
        # confluence is a dict (confluence.fundamental_confluence output) with
        # {penalty, wait, flags[], reasons[]}. Earlier revisions expected a
        # list of evidence items — that shape was retired when the confluence
        # module was introduced in f6112a4, but the renderer was not updated
        # and crashed any analysis that reached the LLM stage. Render the
        # flags + reasons so the prompt carries the actual event-risk state.
        _cf = board["confluence"]
        if isinstance(_cf, dict):
            _cf_parts = list(_cf.get("flags") or [])
            if _cf.get("wait"):
                _cf_parts.append("EVENT_RISK")
            lines.append("confluence: " + ", ".join(_cf_parts) if _cf_parts else "confluence: neutral")
        else:
            # Defensive: legacy list-of-dicts shape (should not occur now).
            lines.append("confluence: " + ", ".join(
                e.get("name", "?") for e in _cf if isinstance(e, dict)))
    if board.get("conflicting_strategies"):
        lines.append("conflicts: " + ", ".join(board["conflicting_strategies"]))
    if board.get("penalties"):
        lines.append("penalties: " + "; ".join(board["penalties"]))
    if board.get("strategy_winner"):
        w = board["strategy_winner"]
        lines.append(f"strategy competition winner: {w['strategy_id']} ({w['direction']} setup, score {w['score']}/100)")
        lines.append(f"strategy winner reason: {w['reason']}")
    if board.get("multi_timeframe_state"):
        lines.append(f"multi-timeframe structure state: {board['multi_timeframe_state']}")
    lines.append(f"why: {board['why_signal']}")
    return "\n".join(lines)


def board_as_evidence(board):
    """Format board as compact evidence for Brain reasoning.

    Unlike board_for_prompt(), this does NOT instruct the LLM to mirror
    the board.  It presents the board as ONE input among many — the Brain
    decides independently whether to trade, wait, or no-trade.

    Returns a ~400-600 char string suitable for injection into the Brain
    prompt under a ``BOARD ASSESSMENT`` heading.
    """
    if not board or not isinstance(board, dict):
        return "BOARD ASSESSMENT: unavailable"

    instrument = board.get("instrument", "XAU/USD")
    direction = board.get("direction_state", board.get("side", "UNAVAILABLE"))
    quality = board.get("trade_quality", board.get("trade_quality", 0))
    quality_label = board.get("quality_label", "?")
    live_price = board.get("live_price", "?")
    session = board.get("current_session", "?")
    timeframe = board.get("timeframe", "?")

    lines = [
        f"DETERMINISTIC BOARD ({instrument} — one evidence source, NOT authority):",
        f"Direction: {direction} | Quality: {quality}/100 ({quality_label})",
        f"Price: {live_price} | Session: {session} | TF: {timeframe}",
    ]

    # Evidence summary (up to 5 items)
    evidence = board.get("evidence") or []
    if evidence:
        ev_strings = []
        for ev in evidence[:5]:
            if isinstance(ev, dict):
                name = ev.get("name", ev.get("factor", "?"))
                weight = ev.get("weight", ev.get("points", 0))
                ev_strings.append(f"{name} ({weight:+.0f})" if weight else str(name))
            else:
                ev_strings.append(str(ev))
        lines.append("Evidence: " + ", ".join(ev_strings))

    # Trade geometry
    if board.get("entry_zone"):
        ez = board["entry_zone"]
        lines.append(f"Board entry: {ez['low']}-{ez['high']} ({board.get('entry_kind', '?')})")
    if board.get("stop_loss"):
        lines.append(f"Board SL: {board['stop_loss']}")
    if board.get("invalidation"):
        lines.append(f"Board invalidation: {board['invalidation']}")
    for i, key in enumerate(("target_1", "target_2", "target_3"), 1):
        if board.get(key):
            lines.append(f"Board TP{i}: {board[key]}")
    if board.get("reward_risk"):
        lines.append(f"Board R:R: {board['reward_risk']}")

    # Directional confidence + agreement
    dc = board.get("directional_confidence", "NONE")
    lines.append(f"Directional confidence: {dc}")

    # Confluence summary
    confluence = board.get("confluence")
    if isinstance(confluence, dict):
        cf_flags = list(confluence.get("flags") or [])
        if confluence.get("wait"):
            cf_flags.append("EVENT_RISK")
        if cf_flags:
            lines.append("Confluence flags: " + ", ".join(cf_flags))

    # Strategy conflicts
    if board.get("conflicting_strategies"):
        lines.append("Conflicts: " + ", ".join(board["conflicting_strategies"]))

    # WHY
    lines.append(f"Board reasoning: {board.get('why_signal', 'N/A')}")

    # Independence reminder
    lines.append("")
    lines.append("This is ONE perspective. Reason independently and construct your own thesis.")

    return "\n".join(lines)
