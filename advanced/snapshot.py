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

    return snap


def _compact_for_prompt(snap):
    """Flatten the snapshot into the compact text the Groq prompt embeds."""
    lines = []
    lines.append(f"current price (live): {snap['live_price']}")
    lines.append(f"current session: {snap['current_session']} (IST {snap['ist_time']})")

    src = ", ".join(f"{iv}={s}" for iv, s in sorted(snap["sources"].items()))
    lines.append(f"data sources: {src or 'none'}")

    st4 = snap["structure"]["4h"]
    st1 = snap["structure"]["1h"]
    lines.append(f"4H structure: {st4['regime'] if st4 else 'n/a'} "
                 f"(up={st4['up_legs'] if st4 else '?'}, down={st4['down_legs'] if st4 else '?'})")
    lines.append(f"1H structure: {st1['regime'] if st1 else 'n/a'} "
                 f"(up={st1['up_legs'] if st1 else '?'}, down={st1['down_legs'] if st1 else '?'})")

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
    return "\n".join(lines)
