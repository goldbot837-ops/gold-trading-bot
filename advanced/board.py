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
  * Direction is the weighted vote of independent, code-enforced evidence:
    4H / 1H SMC structure, EMA trend, FVG retracement side, order block
    side, RSI extreme, and key-level proximity.
  * Trade Quality (0-100) = agreement × coverage, then penalized by concrete
    rule breaks (conflicting timeframes, entry unreachable, R:R below the
    knowledge-base floor). It is a SETUP-QUALITY score, never a probability.
  * Levels (entry / SL / invalidation / TP1-3) come from board_levels.py,
    computed from structure: ATR-relative stop below the demand / above
    supply, targets at opposing liquidity / key levels / ATR extension. R:R
    is reported and flagged against the RISK_MODEL floor.
  * NEUTRAL / WAIT is returned ONLY when no defensible direction survives the
    vote (no evidence or perfectly balanced) — or when penalties push a
    marginal direction below the tradeable floor, which is a genuine "wait
    for a better setup" case, not an invented signal.

This module never raises — every missing-data path produces a structured
neutral / unavailable result so the board is always visible.
"""
import math

from .board_levels import MIN_RR, RR_EXTREME, _levels_for, _round
from .validate_levels import validate_levels

# ── Evidence weights ──────────────────────────────────────────────────────────
_W = {
    "struct_4h": 20,
    "struct_1h": 10,
    "ema":       15,
    "fvg_4h":     8,
    "fvg_1h":     6,
    "ob_4h":      8,
    "ob_1h":      6,
    "rsi":        6,
    "key":        6,
}
_MAX_W = sum(_W.values())                # 85

# Quality thresholds
_STRONG       = 72
_MODERATE     = 50
_WEAK_FLOOR   = 38
_AGREE_FLOOR  = 0.55                     # min agreement share to call a direction

# Penalties
_PEN_CONFLICT   = 10
_PEN_ENTRY_FAR  = 8
_PEN_RR_FLOOR   = 12
_PEN_RR_EXTREME = 8   # extreme R:R — unrealistic reward / noise-tight stop
_PEN_TIGHT_SL   = 5   # stop within 0.3 % of price — likely noise-stopped

_TIGHT_SL_PCT = 0.003   # stop narrower than this share of price is noise-prone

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
    4H+ charts and the button flow (no chart_timeframe) keep the 4H-first
    behavior unchanged.
    """
    a = snap.get("atr") or {}
    a1, a4 = a.get("1h"), a.get("4h")
    tf = (snap.get("chart_timeframe") or "").lower()
    if tf in _ATR_SCALE and a1:
        return a1 * _ATR_SCALE[tf]
    return a4 or a1


# ═════════════════════════════════════════════════════════════════════════════
#  Evidence gathering
# ═════════════════════════════════════════════════════════════════════════════

def _ev(name, side, weight, detail=""):
    """Tiny evidence tuple."""
    return {"name": name, "side": side, "weight": weight, "detail": detail}


def _evidence(snap, price):
    """Collect all independent evidence from the deterministic snapshot.
    Returns a list of evidence dicts — only items with real data are included."""
    ev = []
    s4 = (snap.get("structure") or {}).get("4h") or {}
    s1 = (snap.get("structure") or {}).get("1h") or {}
    r4, r1 = s4.get("regime"), s1.get("regime")

    # ── 4H SMC structure ────────────────────────────────────────────────────
    if r4 in ("bullish", "bearish"):
        ev.append(_ev(
            "4H SMC structure", "buy" if r4 == "bullish" else "sell",
            _W["struct_4h"],
            f"{r4} ({s4.get('up_legs', '?')}↑ {s4.get('down_legs', '?')}↓)"))

    # ── 1H SMC structure ────────────────────────────────────────────────────
    if r1 in ("bullish", "bearish"):
        ev.append(_ev(
            "1H SMC structure", "buy" if r1 == "bullish" else "sell",
            _W["struct_1h"],
            f"{r1} ({s1.get('up_legs', '?')}↑ {s1.get('down_legs', '?')}↓)"))

    # ── EMA trend alignment (1H) ────────────────────────────────────────────
    ema = ((snap.get("ema") or {}).get("1h") or {})
    e8, e21, e50 = ema.get("ema8"), ema.get("ema21"), ema.get("ema50")
    if all(isinstance(x, (int, float)) for x in (e8, e21, e50)):
        if e8 > e21 > e50:
            ev.append(_ev("EMA trend (1H)", "buy", _W["ema"],
                          f"{e8} > {e21} > {e50} — bullish stack"))
        elif e8 < e21 < e50:
            ev.append(_ev("EMA trend (1H)", "sell", _W["ema"],
                          f"{e8} < {e21} < {e50} — bearish stack"))

    # ── RSI extreme (1H) ────────────────────────────────────────────────────
    rsi = (snap.get("rsi") or {}).get("1h")
    if isinstance(rsi, (int, float)):
        if rsi <= 30:
            ev.append(_ev("RSI oversold (1H)", "buy", _W["rsi"], f"RSI {rsi}"))
        elif rsi >= 70:
            ev.append(_ev("RSI overbought (1H)", "sell", _W["rsi"], f"RSI {rsi}"))

    # ── FVG retracement side vs price ───────────────────────────────────────
    for iv, w in (("4h", _W["fvg_4h"]), ("1h", _W["fvg_1h"])):
        for z in (snap.get("fvg") or {}).get(iv, []):
            if z.get("side") == "bullish" and isinstance(z.get("top"), (int, float)):
                if z["top"] < price:
                    ev.append(_ev(f"FVG retracement ({iv.upper()})", "buy", w,
                                  f"price above bullish FVG {z['bottom']}-{z['top']}"))
                    break
            if z.get("side") == "bearish" and isinstance(z.get("bottom"), (int, float)):
                if z["bottom"] > price:
                    ev.append(_ev(f"FVG retracement ({iv.upper()})", "sell", w,
                                  f"price below bearish FVG {z['bottom']}-{z['top']}"))
                    break

    # ── Order block side vs price ───────────────────────────────────────────
    for iv, w in (("4h", _W["ob_4h"]), ("1h", _W["ob_1h"])):
        obs = ((snap.get("order_blocks") or {}).get(iv) or {})
        for z in (obs.get("bullish") or []):
            if isinstance(z.get("top"), (int, float)) and z["top"] < price:
                ev.append(_ev(f"Order block ({iv.upper()})", "buy", w,
                              f"bullish OB {z['bottom']}-{z['top']} below price"))
                break
        for z in (obs.get("bearish") or []):
            if isinstance(z.get("bottom"), (int, float)) and z["bottom"] > price:
                ev.append(_ev(f"Order block ({iv.upper()})", "sell", w,
                              f"bearish OB {z['bottom']}-{z['top']} above price"))
                break

    # ── Key-level proximity (0.3 % of price) ────────────────────────────────
    lvls = [lv["price"] for lv in (snap.get("key_levels") or [])]
    if lvls:
        above = [lv for lv in lvls if lv > price]
        below = [lv for lv in lvls if lv < price]
        near_a = min(above) if above else None
        near_b = max(below) if below else None
        if near_a is not None and near_b is not None:
            dist_a, dist_b = near_a - price, price - near_b
            threshold = price * 0.003
            if dist_a < threshold or dist_b < threshold:
                if dist_b <= dist_a:
                    ev.append(_ev("Key level support", "buy", _W["key"],
                                  f"price near support {near_b}"))
                else:
                    ev.append(_ev("Key level resistance", "sell", _W["key"],
                                  f"price near resistance {near_a}"))

    return ev


# ═════════════════════════════════════════════════════════════════════════════
#  Direction vote
# ═════════════════════════════════════════════════════════════════════════════

def _vote(evidence):
    """Aggregate evidence into a directional vote.
    Returns (side | None, agreement, buy_total, sell_total)."""
    buy = sum(e["weight"] for e in evidence if e["side"] == "buy")
    sell = sum(e["weight"] for e in evidence if e["side"] == "sell")
    total = buy + sell
    if total == 0:
        return None, 0.0, buy, sell
    agreement = max(buy, sell) / total
    if agreement < _AGREE_FLOOR:
        return None, agreement, buy, sell
    side = "buy" if buy > sell else "sell"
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
    return int(round(100 * (0.62 * agreement + 0.38 * min(coverage, 1.0))))


def _direction_label(side, quality):
    """Map (side, quality) → (strength, visual state label).

    Quality bands here (strong>=72, moderate>=50, floor>=38) are AUTHORITATIVE
    for UI display and intentionally differ from scoring.py's independent
    check thresholds (>=80/65/50/35): the board measures signal strength from
    evidence voting, while scoring.py measures rule-compliance deductions on
    the resulting signal. They serve different purposes by design — do not
    "align" them.
    """
    if side is None or quality < _WEAK_FLOOR:
        return "neutral", "NEUTRAL"
    direction = "buy" if side == "buy" else "sell"
    strength = "strong" if quality >= _STRONG else "moderate"
    word = "STRONG" if strength == "strong" else ""
    label = f"{word} {'BUY' if direction == 'buy' else 'SELL'}".strip()
    return strength, label


def _quality_label(score):
    if score >= _STRONG:    return "Very High"
    if score >= _MODERATE:  return "High"
    if score >= _WEAK_FLOOR: return "Moderate"
    return "Low"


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
        return ("No directional agreement from the evidence — strongest "
                "defensible setup is NEUTRAL. WAIT.")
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
        items.append("R:R below 1.3 floor — wait for a better entry or skip")
    return "; ".join(items)


def _data_status(snap, quote):
    """Determine the price data status for the board display."""
    src = snap.get("sources", {})
    if quote and quote.get("source") == "gold-api.com":
        return {"label": "LIVE", "detail": "gold-api.com (real-time tick)",
                "ok": True}
    if quote and quote.get("source") == "yfinance fast":
        return {"label": "LIVE", "detail": "yfinance fast-quote (live tick)",
                "ok": True}
    if any(s == "twelvedata" for s in src.values()):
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
        return "yfinance" if s == "yfinance fast" else s

    bar_srcs = {s for s in (src.get("4h"), src.get("1h")) if s}
    bar_provs = {_prov(s) for s in bar_srcs}
    price_prov = _prov(price_src)
    mixed = bool(price_prov and bar_provs and price_prov not in bar_provs)

    # Surface the futures-vs-spot discrepancy so the UI is honest about it.
    fut_tickers = sorted({s.split("(")[1].split(",")[0].strip()
                          for s in bar_srcs if "COMEX futures" in s and "(" in s})
    note = (f"Historical bars from COMEX futures ({', '.join(fut_tickers)}); "
            "live tick is spot. The futures-spot basis can vary.") if fut_tickers else None

    result = {"price": price_src, "4h": src.get("4h"), "1h": src.get("1h"),
              "mixed": mixed}
    if note:
        result["note"] = note
    return result


# ═════════════════════════════════════════════════════════════════════════════
#  Main API
# ═════════════════════════════════════════════════════════════════════════════

def compute_board(snap, *, instrument="XAU/USD", quote=None,
                  decimals=2, warnings=None):
    """Build the full deterministic Signal Board from a snapshot.

    Returns a JSON-safe dict with every board field. Never raises — missing
    data produces an honest neutral / unavailable result.
    """
    warnings = warnings or []
    price = snap.get("live_price")
    if price is None:
        return _neutral_board("No price data — board cannot be computed.",
                              snap, instrument, quote, decimals)

    # ── Evidence & direction ────────────────────────────────────────────────
    evidence = _evidence(snap, price)
    side, _agreement, buy, sell = _vote(evidence)

    # ── Base quality ────────────────────────────────────────────────────────
    quality = _quality(buy, sell)
    strength, direction_label = _direction_label(side, quality)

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
        if mapped.get(r4) != mapped.get(r1) and mapped.get(r4) == side:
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

    # ── Verdict: follow the final visual state, not the raw side ────────────
    tradeable = direction_label != "NEUTRAL"
    if tradeable:
        wait_reason = None
    elif side:
        wait_reason = ("Direction identified but quality fell below the tradeable "
                       "floor after penalties (" + "; ".join(penalties) +
                       "). Wait for a better entry — not a forced signal.")
    else:
        wait_reason = ("Genuinely insufficient evidence for a defensible "
                       "directional call — evidence is balanced or missing.")

    # ── Data status & timeframe summary ─────────────────────────────────────
    data_status = _data_status(snap, quote)
    tf_parts = []
    if r4 and r4 != "insufficient": tf_parts.append(f"4H ({r4})")
    if r1 and r1 != "insufficient": tf_parts.append(f"1H ({r1})")
    timeframe = " / ".join(tf_parts) if tf_parts else "no timeframe data"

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
        "verdict": "TRADE" if tradeable else "WAIT",
        "wait_reason": wait_reason,
    }


def _neutral_board(reason, snap, instrument, quote, decimals=2):
    """NEUTRAL / WAIT board when no price or no directional evidence."""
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
        "direction_state": "NEUTRAL",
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
        "verdict": "WAIT",
        "wait_reason": reason,
    }


# ═════════════════════════════════════════════════════════════════════════════
#  Prompt helpers (for the LLM system prompt)
# ═════════════════════════════════════════════════════════════════════════════

def board_for_prompt(board):
    """Compact text version of the deterministic board for the LLM prompt."""
    lines = [
        f"DETERMINISTIC SIGNAL BOARD (code-enforced ground truth, {board['instrument']}):",
        f"direction: {board['direction_state']} (quality {board['trade_quality']}/100)",
        f"price: {board['live_price']}  session: {board.get('current_session')}",
        f"timeframe: {board['timeframe']}",
    ]
    if board.get("entry_zone"):
        ez = board["entry_zone"]
        lines.append(f"entry {ez['low']}-{ez['high']} ({board.get('entry_kind')})")
    if board.get("stop_loss"):    lines.append(f"SL: {board['stop_loss']}")
    if board.get("invalidation"): lines.append(f"invalidation: {board['invalidation']}")
    for i, key in enumerate(("target_1", "target_2", "target_3"), 1):
        if board.get(key): lines.append(f"TP{i}: {board[key]}")
    if board.get("reward_risk"):  lines.append(f"R:R: {board['reward_risk']}")
    if board.get("confluence"):
        lines.append("confluence: " + ", ".join(
            e["name"] for e in board["confluence"]))
    if board.get("conflicting_strategies"):
        lines.append("conflicts: " + ", ".join(board["conflicting_strategies"]))
    if board.get("penalties"):
        lines.append("penalties: " + "; ".join(board["penalties"]))
    lines.append(f"why: {board['why_signal']}")
    return "\n".join(lines)
