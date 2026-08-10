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
#  Per-source collectors (each returns one evidence dict or None)
# ═════════════════════════════════════════════════════════════════════════════

def _ev_macd(snap):
    """MACD signal-line crossover + histogram direction (1H).

    Buy when the MACD line trades above its signal line with a positive,
    rising histogram (bullish momentum); sell for the mirror image.
    """
    m = ((snap.get("macd") or {}).get("1h")) or {}
    macd_l, sig, hist = m.get("macd"), m.get("signal"), m.get("histogram")
    prev_hist = m.get("prev_histogram")
    if not all(isinstance(x, (int, float)) for x in (macd_l, sig, hist)):
        return None
    if macd_l > sig and hist > 0:
        crossover = (prev_hist is not None and prev_hist <= 0)
        note = "fresh bullish crossover" if crossover else "positive momentum"
        return _ev("MACD momentum (1H)", "buy", _W["macd"],
                   f"MACD {macd_l} > signal {sig}, hist {hist} ({note})")
    if macd_l < sig and hist < 0:
        crossover = (prev_hist is not None and prev_hist >= 0)
        note = "fresh bearish crossover" if crossover else "negative momentum"
        return _ev("MACD momentum (1H)", "sell", _W["macd"],
                   f"MACD {macd_l} < signal {sig}, hist {hist} ({note})")
    return None


def _ev_bollinger(snap):
    """Bollinger Band squeeze + position (1H).

    In a squeeze, bandwidth is compressed to a fraction of its recent average
    — the classic pre-expansion setup. Price pinned near the lower band in a
    squeeze reads bullish (expansion expected up), near the upper band bearish.
    """
    b = ((snap.get("bollinger") or {}).get("1h")) or {}
    pct_b, squeeze = b.get("pct_b"), b.get("squeeze")
    if not isinstance(pct_b, (int, float)) or not squeeze:
        return None
    if pct_b <= _BB_LOWER:
        return _ev("BB squeeze (1H)", "buy", _W["bb_squeeze"],
                   f"%B {pct_b} near lower band in squeeze — expansion expected")
    if pct_b >= _BB_UPPER:
        return _ev("BB squeeze (1H)", "sell", _W["bb_squeeze"],
                   f"%B {pct_b} near upper band in squeeze — expansion expected")
    return None


def _ev_volume(snap):
    """Volume confirmation (1H) — above-average volume on a directional move.

    Evidence only fires when volume is clearly above average (ratio >= 1.3)
    AND the latest bar moved in that direction; a high-volume inside bar is
    not directional confirmation.
    """
    v = ((snap.get("volume") or {}).get("1h")) or {}
    ratio, change = v.get("ratio"), v.get("change_pct")
    if not isinstance(ratio, (int, float)) or not isinstance(change, (int, float)):
        return None
    if ratio < _VOLUME_CONFIRM_RATIO:
        return None
    if change > 0:
        return _ev("Volume confirm (1H)", "buy", _W["volume"],
                   f"volume {ratio}x avg on an up move (+{change}%)")
    if change < 0:
        return _ev("Volume confirm (1H)", "sell", _W["volume"],
                   f"volume {ratio}x avg on a down move ({change}%)")
    return None


def _ev_vwap(snap):
    """VWAP position (1H) — price above VWAP is an intraday bullish bias,
    below is bearish. Only meaningful intraday, so this reads the 1H slot."""
    vw = ((snap.get("vwap") or {}).get("1h"))
    price = snap.get("live_price")
    if not isinstance(vw, (int, float)) or not isinstance(price, (int, float)):
        return None
    if price > vw:
        return _ev("VWAP (1H)", "buy", _W["vwap"],
                   f"price {price} above VWAP {vw}")
    if price < vw:
        return _ev("VWAP (1H)", "sell", _W["vwap"],
                   f"price {price} below VWAP {vw}")
    return None


def _ev_rsi_divergence(snap):
    """RSI divergence (1H) — price makes a lower low while RSI makes a higher
    low (bullish hidden strength) or the mirror image. A stronger signal than
    RSI extreme alone, so it carries the RSI family's weight.
    """
    d = ((snap.get("rsi_divergence") or {}).get("1h")) or {}
    t = d.get("type")
    if t == "bullish":
        return _ev("RSI divergence (1H)", "buy", _W["rsi"],
                   d.get("detail") or "bullish divergence")
    if t == "bearish":
        return _ev("RSI divergence (1H)", "sell", _W["rsi"],
                   d.get("detail") or "bearish divergence")
    return None


# ═════════════════════════════════════════════════════════════════════════════
#  Evidence collection
# ═════════════════════════════════════════════════════════════════════════════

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

    # ── RSI divergence (stronger) OR RSI extreme (1H) ───────────────────────
    div = _ev_rsi_divergence(snap)
    if div is not None:
        ev.append(div)
    else:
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

    # ── MACD momentum (1H) ──────────────────────────────────────────────────
    m = _ev_macd(snap)
    if m is not None:
        ev.append(m)

    # ── Bollinger squeeze (1H) ───────────────────────────────────────────────
    b = _ev_bollinger(snap)
    if b is not None:
        ev.append(b)

    # ── Volume confirmation (1H) ─────────────────────────────────────────────
    v = _ev_volume(snap)
    if v is not None:
        ev.append(v)

    # ── VWAP position (1H) ───────────────────────────────────────────────────
    vw = _ev_vwap(snap)
    if vw is not None:
        ev.append(vw)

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
    """
    if side is None or quality < _WEAK_FLOOR:
        return "neutral", "NEUTRAL"
    direction = "buy" if side == "buy" else "sell"
    strength = "strong" if quality >= _STRONG else "moderate"
    word = "STRONG" if strength == "strong" else ""
    label = f"{word} {'BUY' if direction == 'buy' else 'SELL'}".strip()
    return strength, label
