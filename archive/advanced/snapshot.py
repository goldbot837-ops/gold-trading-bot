"""
Deterministic indicator snapshot for the advanced package.

Every value a strategy could be gated on (RSI, ATR, structure regime, FVG,
order blocks, session range, key levels) is computed HERE in pure code before
any LLM is asked to reason. The Groq engine then reads this snapshot as ground
truth — the same reading a strategy would see — so the signal can never
contradict a live indicator. This is the "signal is deterministic where it
should be" half of the design (the LLM only weaves the bias narrative).

The SMC concepts (structure, FVG, OB, session sweep, key levels) are drawn
from the project's trading-PDF knowledge base — see knowledge.py.
"""
from .errors import MarketDataError
from . import indicators as ind


def build_indicator_snapshot(frames, quote=None, *, live_price=None,
                             decimals=2):
    """Compute the full indicator snapshot the engine reasons over.

    Parameters
    ----------
    frames : dict
        {"4h": {"df": DataFrame, "source": str}, "1h": {...}, ...} as produced
        by market.market_context / get_market_context.
    quote : dict | None
        Live quote {"price": float, ...} if available.
    live_price : float | None
        Explicit current price override (callers may pass the fallback 1h
        close when no live quote exists).
    decimals : int
        Decimal places for rounding price-level values (2 for XAU, 0 for BTC).

    Returns
    -------
    dict with keys: live_price, decimals, sources, structure_4h/1h, atr, rsi,
    ema_8/21, fvg, order_blocks, session_range, key_levels, liquidity
    """
    price = live_price
    if price is None and quote and isinstance(quote, dict):
        price = quote.get("price")
    if price is None:
        h1 = frames.get("1h", {}).get("df")
        if h1 is not None and not h1.empty:
            price = round(float(h1["Close"].iloc[-1]), decimals)
        else:
            raise MarketDataError("No price available for the snapshot — "
                                  "live quote failed and 1h close is empty.")

    sources = {iv: f.get("source", "") for iv, f in frames.items() if f}

    def _frame(iv):
        f = frames.get(iv)
        df = f.get("df") if f else None
        if df is None or getattr(df, "empty", True):
            return None
        return df

    snap = {
        "decimals": decimals,
        "live_price": round(float(price), decimals),
        "quote": quote,
        "sources": sources,
        "atr": {"4h": None, "1h": None},
        "rsi": {"1h": None, "5m": None},
        "ema": {"1h": {"ema8": None, "ema21": None, "ema50": None}},
        "macd": {"1h": None},
        "bollinger": {"1h": None},
        "volume": {"1h": None},
        "vwap": {"1h": None},
        "rsi_divergence": {"1h": None},
        "structure": {"4h": None, "1h": None},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []}},
        "session_range": None,
        "key_levels": [],
        "liquidity": {"nearest_above": None, "nearest_below": None},
        "current_session": ind.session_name(),
        "ist_time": ind.now_ist().isoformat(),
    }

    h1 = _frame("1h")
    if h1 is not None and not h1.empty:
        closes = h1["Close"].astype(float)
        snap["rsi"]["1h"] = round(float(ind.rsi_series(closes).iloc[-1]), 2)
        atr1h = ind.atr_series(h1)
        snap["atr"]["1h"] = round(float(atr1h.iloc[-1]), 2)
        ema8 = ind.ema(closes, 8)
        ema21 = ind.ema(closes, 21)
        ema50 = ind.ema(closes, 50)
        snap["ema"]["1h"] = {
            "ema8": round(float(ema8.iloc[-1]), 2),
            "ema21": round(float(ema21.iloc[-1]), 2),
            "ema50": round(float(ema50.iloc[-1]), 2),
        }

        # ── MACD (momentum confirmation) ──────────────────────────────────
        macd_l, macd_s, macd_h = ind.macd_series(closes)
        snap["macd"]["1h"] = {
            "macd": round(float(macd_l.iloc[-1]), 4),
            "signal": round(float(macd_s.iloc[-1]), 4),
            "histogram": round(float(macd_h.iloc[-1]), 4),
            "prev_histogram": round(float(macd_h.iloc[-2]), 4) if len(macd_h) > 1 else None,
        }

        # ── Bollinger Bands (squeeze / expansion) ─────────────────────────
        bb = ind.bollinger_bands(closes)
        bb_upper = bb["upper"].iloc[-1]
        bb_lower = bb["lower"].iloc[-1]
        bb_range = bb_upper - bb_lower
        squeeze, _cur_bw, _avg_bw, _sq_ratio = ind.bollinger_squeeze(bb)
        snap["bollinger"]["1h"] = {
            "upper": round(float(bb_upper), 2),
            "middle": round(float(bb["middle"].iloc[-1]), 2),
            "lower": round(float(bb_lower), 2),
            "bandwidth": round(float(bb["bandwidth"].iloc[-1]), 2),
            "pct_b": round(float((closes.iloc[-1] - bb_lower) / bb_range), 3)
                     if bb_range > 0 else 0.5,
            "squeeze": bool(squeeze),
        }

        # ── Volume ratio & Session RVOL ───────────────────────────────────
        vol_cur, vol_avg, vol_r = ind.volume_ratio(h1)
        sess_rvol = ind.session_rvol(h1, min_samples=5)
        change_pct = None
        if len(h1) >= 2:
            c_last, c_prev = float(h1["Close"].iloc[-1]), float(h1["Close"].iloc[-2])
            change_pct = round((c_last - c_prev) / c_prev * 100, 3) if c_prev else None
        snap["bar_close"] = round(float(closes.iloc[-1]), decimals)
        snap["volume"]["1h"] = {
            "current": vol_cur, "average_20": vol_avg, "ratio": vol_r,
            "change_pct": change_pct,
            "session_rvol": sess_rvol,
        }

        # ── VWAP (intraday fair-value anchor) ─────────────────────────────
        vwap_vals = ind.vwap(h1)
        snap["vwap"]["1h"] = (
            round(float(vwap_vals.iloc[-1]), 2) if not vwap_vals.empty
            else None
        )

        # ── RSI divergence (hidden momentum signal) ───────────────────────
        rsi_full = ind.rsi_series(closes)
        snap["rsi_divergence"]["1h"] = ind.detect_divergence(closes, rsi_full)

        snap["structure"]["1h"] = ind.market_structure(h1)
        snap["fvg"]["1h"] = ind.detect_fvg(h1)
        snap["order_blocks"]["1h"] = {
            "bullish": ind.detect_order_blocks(h1, "bullish"),
            "bearish": ind.detect_order_blocks(h1, "bearish"),
        }

    h4 = _frame("4h")
    if h4 is not None and not h4.empty:
        closes = h4["Close"].astype(float)
        atr4h = ind.atr_series(h4)
        snap["atr"]["4h"] = round(float(atr4h.iloc[-1]), 2)
        snap["structure"]["4h"] = ind.market_structure(h4)
        snap["fvg"]["4h"] = ind.detect_fvg(h4)
        snap["order_blocks"]["4h"] = {
            "bullish": ind.detect_order_blocks(h4, "bullish"),
            "bearish": ind.detect_order_blocks(h4, "bearish"),
        }

    h1_for_levels = _frame("4h")
    if h1_for_levels is None:
        h1_for_levels = h1
    if h1_for_levels is not None and not h1_for_levels.empty:
        snap["key_levels"] = ind.key_levels(h1_for_levels)

    any_frame = _frame("4h")
    if any_frame is None:
        any_frame = h1
    if any_frame is not None and not any_frame.empty:
        snap["session_range"] = ind.recent_session_range(any_frame, "ASIAN")

    # Nearest liquidity above/below the current price from key levels.
    lvls = sorted(lv["price"] for lv in snap["key_levels"])
    if lvls:
        above = [p for p in lvls if p > price]
        below = [p for p in lvls if p < price]
        snap["liquidity"]["nearest_above"] = round(min(above), 2) if above else None
        snap["liquidity"]["nearest_below"] = round(max(below), 2) if below else None

    # ── Macro & Intermarket Context (DXY, US10Y, SMT) ────────────────────
    try:
        from advanced.macro import fetch_macro_context
        snap["macro"] = fetch_macro_context(gold_df=h1)
    except Exception as e:
        log.debug("Macro fetch error: %s", e)
        snap["macro"] = {"status": "unavailable", "summary": "Macro data unavailable"}

    # ── Precision SMC & ICT Context (OTE, Sweeps, Session Models) ────────
    try:
        from advanced.ict import analyze_ict_precision
        h1_regime = (snap["structure"]["1h"] or {}).get("regime", "bullish")
        atr_1h = (snap.get("atr") or {}).get("1h")
        snap["ict"] = analyze_ict_precision(h1, session_range=snap.get("session_range"),
                                            atr=atr_1h, regime=h1_regime, decimals=decimals)
    except Exception as e:
        log.debug("ICT precision analysis error: %s", e)
        snap["ict"] = {"status": "unavailable", "summary": "ICT data unavailable"}

    return snap


def _compact_for_prompt(snap):
    """Flatten the snapshot into the compact text the Groq prompt embeds."""
    lines = []
    price_src = 'chart screenshot' if snap.get('price_is_chart') else 'live'
    lines.append(f"current price ({price_src}): {snap['live_price']}")
    lines.append(f"current session: {snap['current_session']} (IST {snap['ist_time']})")

    src = ", ".join(f"{iv}={s}" for iv, s in sorted(snap["sources"].items()))
    lines.append(f"data sources: {src or 'none'}")

    # When bar sources are COMEX futures (GC=F / SI=F) while the live tick is
    # spot gold/silver, flag it in the LLM prompt so the narrative acknowledges
    # the data-source discrepancy.
    if any("COMEX futures" in str(v) for v in snap["sources"].values()):
        lines.append("⚠ DATA NOTE: OHLC bars from COMEX futures, not spot. "
                     "The futures-spot basis can differ from the live price.")

    if snap.get("macro") and snap["macro"].get("summary"):
        lines.append(f"macro / intermarket: {snap['macro']['summary']}")

    if snap.get("ict") and snap["ict"].get("summary"):
        lines.append(f"precision SMC / ICT: {snap['ict']['summary']}")

    st4 = snap["structure"]["4h"]
    st1 = snap["structure"]["1h"]
    # ``st4`` / ``st1`` may be ``{"regime": "insufficient", ...}`` from
    # ``detect_structure`` when swing detection found fewer than 2 pivots — in
    # that case up_legs / down_legs are absent and direct indexing raised
    # KeyError, crashing snapshot_text before the LLM could even read the
    # snapshot. Use .get() so the prompt degrades gracefully to "n/a".
    lines.append(f"4H structure: {st4['regime'] if st4 else 'n/a'} "
                 f"(up={st4.get('up_legs') if st4 else '?'}, "
                 f"down={st4.get('down_legs') if st4 else '?'})")
    lines.append(f"1H structure: {st1['regime'] if st1 else 'n/a'} "
                 f"(up={st1.get('up_legs') if st1 else '?'}, "
                 f"down={st1.get('down_legs') if st1 else '?'})")

    if snap["atr"]["4h"] is not None:
        lines.append(f"ATR: 4H={snap['atr']['4h']} 1H={snap['atr']['1h']}")
    if snap["rsi"]["1h"] is not None:
        lines.append(f"RSI(1H)={snap['rsi']['1h']}")
    e = snap["ema"]["1h"]
    if e["ema8"] is not None:
        lines.append(f"EMA(1H) 8={e['ema8']} 21={e['ema21']} 50={e['ema50']}")

    fvg4 = snap["fvg"]["4h"] or []
    fvg1 = snap["fvg"]["1h"] or []
    lines.append(f"FVG zones — 4H: {[(z['side'], z['bottom'], z['top']) for z in fvg4]}")
    lines.append(f"FVG zones — 1H: {[(z['side'], z['bottom'], z['top']) for z in fvg1]}")

    ob4 = snap["order_blocks"]["4h"]
    ob1 = snap["order_blocks"]["1h"]
    lines.append(f"order blocks — 4H bull={[(z['bottom'], z['top']) for z in ob4['bullish']]} "
                 f"bear={[(z['bottom'], z['top']) for z in ob4['bearish']]}")
    lines.append(f"order blocks — 1H bull={[(z['bottom'], z['top']) for z in ob1['bullish']]} "
                 f"bear={[(z['bottom'], z['top']) for z in ob1['bearish']]}")

    if snap["session_range"] and snap["session_range"]["high"] is not None:
        sr = snap["session_range"]
        lines.append(f"Asian session range (recent): high={sr['high']} low={sr['low']} "
                     f"mid={sr['mid']} bars={sr.get('count')}")

    lvls = [(lv["price"], lv["touches"]) for lv in snap["key_levels"][:6]]
    lines.append(f"key S/R levels: {lvls}")
    lines.append(f"nearest liquidity — above: {snap['liquidity']['nearest_above']}, "
                 f"below: {snap['liquidity']['nearest_below']}")

    # ── New indicators ────────────────────────────────────────────────────
    m = snap.get("macd", {}).get("1h")
    if m:
        lines.append(f"MACD(1H): {m['macd']} signal={m['signal']} hist={m['histogram']}")
    b = snap.get("bollinger", {}).get("1h")
    if b:
        lines.append(f"BB(1H): upper={b['upper']} mid={b['middle']} lower={b['lower']} "
                     f"bw={b['bandwidth']}% %B={b['pct_b']}")
    v = snap.get("volume", {}).get("1h")
    if v:
        lines.append(f"Volume(1H): {v['current']:.0f} (avg={v['average_20']:.0f}, "
                     f"ratio={v['ratio']}x)")
    vw = snap.get("vwap", {}).get("1h")
    if vw:
        lines.append(f"VWAP(1H): {vw}")
    d = snap.get("rsi_divergence", {}).get("1h")
    if d and d.get("type") != "none":
        lines.append(f"RSI divergence: {d['type']} — {d['detail']}")

    return "\n".join(lines)


# ── Screenshot chart-context merge ──────────────────────────────────────────

def merge_chart_context(snap, ctx, *, decimals=2):
    """Apply screenshot chart context as PRIMARY over a live snapshot.

    The uploaded chart is authoritative for what it actually shows — visible
    price, structure, key S/R levels, FVG/OB zones, liquidity, session range.
    Live-derived values the chart cannot reliably supply (ATR, RSI, EMA,
    session clock) are kept from the live snapshot as a cross-check fill and
    are never silently replaced.

    Returns (merged_snap, chart_meta) where chart_meta describes what was
    applied and the divergence between chart and live price.  chart_meta is
    None when the context was not usable.
    """
    if not ctx or not ctx.get("usable"):
        return snap, None
    price = ctx.get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        return snap, None

    merged = dict(snap)
    merged["live_price"] = round(float(price), decimals)
    merged["price_is_chart"] = True
    applied = ["price"]

    # ── Structure → slot matching chart timeframe ─────────────────────────
    # The chart's visible structure replaces only the matching slot (1h for
    # intraday TFs, 4h for 4h+). The other slot stays from the live bars so
    # the 4H/1H conflict penalty can still fire as a cross-check.
    regime = ctx.get("regime")
    slot = "1h"
    tf = (ctx.get("timeframe") or "").lower()
    if tf in ("4h", "1d", "1w"):
        slot = "4h"
    if regime in ("bullish", "bearish", "range"):
        struct = {"regime": regime,
                  "up_legs": 1 if regime == "bullish" else 0,
                  "down_legs": 1 if regime == "bearish" else 0}
        merged["structure"][slot] = struct
        applied.append(f"structure ({slot})")
    merged["chart_timeframe"] = tf or None

    # ── Key levels from the chart ────────────────────────────────────────
    lvls = ctx.get("key_levels") or []
    if lvls:
        clean = [{"price": round(float(l["price"]), decimals),
                  "touches": int(l.get("touches") or 1)}
                 for l in lvls if isinstance(l.get("price"), (int, float))]
        if clean:
            merged["key_levels"] = clean
            applied.append(f"{len(clean)} key levels")

    # ── FVG / OB zones from the chart ────────────────────────────────────
    zones = ctx.get("zones") or []
    zone_count = 0
    for z in zones:
        lo, hi = z.get("bottom"), z.get("top")
        if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
            continue
        lo, hi = min(lo, hi), max(lo, hi)
        ztf = (z.get("timeframe") or tf or "").lower()
        zslot = "4h" if ztf in ("4h", "1d", "1w") else slot
        kind = (z.get("kind") or "").lower()
        side = (z.get("side") or "").lower()
        if "fvg" in kind or "imbalance" in kind or "gap" in kind:
            merged["fvg"][zslot].append({"side": side, "bottom": lo, "top": hi})
        else:
            sk = "bullish" if side in ("bullish", "buy", "demand") else "bearish"
            merged["order_blocks"][zslot][sk].append({"bottom": lo, "top": hi})
        zone_count += 1
    if zone_count:
        applied.append(f"{zone_count} zones")

    # ── Liquidity recomputed from chart levels ────────────────────────────
    lvl_prices = sorted(l["price"] for l in merged["key_levels"])
    if lvl_prices:
        above = [p for p in lvl_prices if p > merged["live_price"]]
        below = [p for p in lvl_prices if p < merged["live_price"]]
        merged["liquidity"]["nearest_above"] = (
            round(min(above), 2) if above else merged["liquidity"].get("nearest_above"))
        merged["liquidity"]["nearest_below"] = (
            round(max(below), 2) if below else merged["liquidity"].get("nearest_below"))
        applied.append("liquidity")

    # ── Session range from the chart ─────────────────────────────────────
    sr = ctx.get("session_range") or {}
    if isinstance(sr.get("high"), (int, float)) and isinstance(sr.get("low"), (int, float)):
        hi, lo = max(sr["high"], sr["low"]), min(sr["high"], sr["low"])
        merged["session_range"] = {"high": round(float(hi), 2),
                                   "low": round(float(lo), 2),
                                   "mid": round(float((hi + lo) / 2), 2)}
        applied.append("session range")

    # ── Chart-vs-live divergence ──────────────────────────────────────────
    live_price = snap.get("live_price")
    divergence_pct = None
    if isinstance(live_price, (int, float)) and live_price:
        divergence_pct = round(
            abs(merged["live_price"] - live_price) / live_price * 100, 3)

    chart_meta = {
        "source": ctx.get("source", "prose"),
        "chart_price": merged["live_price"],
        "live_price": live_price,
        "divergence_pct": divergence_pct,
        "timeframe": merged.get("chart_timeframe"),
        "regime": regime,
        "applied": applied,
        "note": ctx.get("note"),
    }
    return merged, chart_meta
