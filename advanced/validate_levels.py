"""
Validation layer for structural trade levels before they reach the Signal Board.

Catches levels that are impossible, internally inconsistent, or inappropriate
for the chart timeframe, and reports each problem so the pipeline can sanitize
or surface it. Levels come from the deterministic engine, LLM reasoning, or
chart vision — all three get checked here, so a hallucinated TP or a stale SL
never reaches the board unchecked.

Checks (all derived from the instrument's current price and ATR):
  1. Price-scale sanity   — every level within a factor of the live price.
  2. Monotonic ordering   — SL < entry < TP1 ≤ TP2 ≤ TP3 for a buy, mirrored
                            for a sell (a crossed SL==entry or TP≤entry is
                            invalid and gets sanitized or rejected).
  3. Volatility bounds    — SL distance within [0.05×, 3×] ATR; TP1 distance
                            within [0.3×, 12×] ATR. Closer or wider means
                            noise-stop or off-market target.
  4. Timeframe reach      — for intraday charts (incl. the button-flow default
                            of 1H), every target within the intraday cap
                            (2.5× ATR) so a distant HTF liquidity pool is never
                            sold as an intraday TP2/TP3.
  5. R:R defined          — a tradable direction must carry a numeric R:R at
                            or above the board's floor (MIN_RR, 1.3) after
                            sanitization; sub-floor setups are flagged so the
                            board applies its R:R quality penalty. The
                            validator rejects only when R:R can't even be
                            defined (no risk or no reward after fixing
                            ordering/volatility).
"""
import logging
import math

from .board_levels import MIN_RR
from .config import INTRADAY_TARGET_ATR as _INTRADAY_CAP_ATR

log = logging.getLogger("advanced.validate_levels")

# ── Bounds ──────────────────────────────────────────────────────────────────
# Min/max SL distance as multiples of ATR.
_SL_MIN_ATR = 0.05      # closer than this = noise-stop
_SL_MAX_ATR = 3.0       # wider than this = off-market
_TP_MIN_ATR = 0.3       # closer than this = too small to be meaningful
_TP_MAX_ATR = 12.0      # wider than this = aspirational / off-market
# Price-scale: reject outright if level is off by more than this factor.
_PRICE_SCALE_MIN = 0.1   # level < 10% of price
_PRICE_SCALE_MAX = 10.0  # level > 10× price
# Intraladder ordering tolerance (fraction of ATR for floating-point gaps)
_ORDERING_TOL_ATR = 0.01


def _round(price, decimals):
    if price is None:
        return None
    return round(float(price), decimals)


def validate_levels(levels, *, side, price, atr, decimals, tf=None):
    """Validate and sanitize trade levels before they reach the Signal Board.

    Parameters
    ----------
    levels : dict | None
        Levels dict with keys: entry_zone{low, high}, stop_loss, invalidation,
        target_1, target_2, target_3, reward_risk, rr_value, rr_ok.
        Pass None to return early (nothing to validate).
    side : str
        ``"buy"`` or ``"sell"``.
    price : float
        Live market price (or chart price when screenshot flow is primary).
    atr : float
        Active ATR for the chart's timeframe.
    decimals : int
        Rounding precision for price-level output.
    tf : str | None
        Chart timeframe (``"5m"`` / ``"15m"`` / ``"30m"`` / ``"1h"`` / ``None``).
        ``None`` (button flow, no chart) is treated as the intraday 1H default
        so chartless analyses get the same 2.5×ATR target cap as 1H charts.

    Returns
    -------
    (levels_sanitized, issues) : (dict | None, list[str])
        `levels_sanitized` is the same dict structure with corrected values, or
        ``None`` when levels are irrecoverably broken (too far off-price for a
        safe recalculation). `issues` is a list of human-readable problem
        descriptions — empty when levels were already clean.
    """
    if not levels or not isinstance(levels, dict):
        return levels, []
    if not side or side not in ("buy", "sell"):
        return levels, []

    issues = []
    L = dict(levels)  # shallow copy; we mutate level values only
    ez = L.get("entry_zone") if isinstance(L.get("entry_zone"), dict) else {}
    entry_low = ez.get("low")
    entry_high = ez.get("high")
    sl = L.get("stop_loss")
    inv = L.get("invalidation")
    t1 = L.get("target_1")
    t2 = L.get("target_2")
    t3 = L.get("target_3")

    # ── 0. Type sanity ─────────────────────────────────────────────────────
    # Every level must be numeric (int/float) or None. A dict/object where a
    # price is expected (an LLM emitted an object for a number field) can never
    # be a valid level — it would poison every arithmetic check below with a
    # TypeError. Reject the whole levels set the same way as a price-scale
    # hallucination so the caller reports WAIT instead of crashing. This runs
    # before the ATR early-return on purpose: a non-numeric level is invalid
    # even when there is no ATR to judge volatility against.
    _bad = [name for name, v in (
        ("entry_low", entry_low), ("entry_high", entry_high),
        ("stop_loss", sl), ("invalidation", inv),
        ("target_1", t1), ("target_2", t2), ("target_3", t3),
    ) if v is not None and not isinstance(v, (int, float))]
    if _bad:
        return None, ["Non-numeric level: " + "; ".join(_bad)]

    if not price or price <= 0 or not atr or atr <= 0:
        return levels, []

    # Button flow (tf None/"") is the intraday engine's default entry — treat it
    # as 1H intraday so chartless analyses get the intraday target cap too.
    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h", "")
    # ATR-aware rounding: the caller's decimals may be too coarse for the small
    # ATR-scaled offsets we apply during sanitization (e.g. 0.65×ATR for SL,
    # 1.2×ATR for a displaced TP1). Round to the same granularity as
    # board_levels so every offset survives rounding — never rounds back onto
    # the entry price the way a flat 2dp does for EUR/USD at ATR 0.0035.
    try:
        round_dec = max(decimals,
                        -int(math.floor(math.log10(atr))) + 2)
    except (ValueError, OverflowError):
        round_dec = decimals

    # ── 1. Price-scale sanity ───────────────────────────────────────────────
    def _price_ok(v):
        if v is None:
            return True
        r = v / price
        return _PRICE_SCALE_MIN <= r <= _PRICE_SCALE_MAX

    off_price = []
    for name, v in [("entry_low", entry_low), ("entry_high", entry_high),
                    ("stop_loss", sl), ("target_1", t1),
                    ("target_2", t2), ("target_3", t3)]:
        if not _price_ok(v) and v is not None:
            off_price.append(f"{name}={v} (factor {v/price:.1f}× off price)")

    if off_price:
        # Levels are irrecoverably off-price — the LLM hallucinated a number
        # orders of magnitude away, or there's a unit mix-up. Drop the levels
        # entirely; the board should report WAIT for this direction.
        return None, ["Price-scale violation: " + "; ".join(off_price)]

    # ── 2. Ordering ─────────────────────────────────────────────────────────
    if side == "buy":
        # SL must be strictly below entry; TPs must be strictly above entry.
        if sl is not None and entry_low is not None:
            if sl >= entry_low:
                new_sl = _round(entry_low - max(_SL_MIN_ATR, 0.65 * atr), round_dec)
                issues.append(f"SL ({sl}) on/above entry ({entry_low}) — "
                              f"sanitized to {new_sl}")
                sl = new_sl
        # Each TP must be above entry_high.
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None and entry_high is not None and v <= entry_high:
                # Replace with an ATR step above the rung below — the entry for
                # target_1, the prior target for the rest (never the top rung).
                prev = entry_high if i == 1 else ([t1, t2][i - 2] or entry_high)
                new_v = _round(prev + atr * (0.8 + 0.4 * i), round_dec)
                issues.append(f"target_{i} ({v}) below entry ({entry_high}) — "
                              f"sanitized to {new_v}")
                if i == 1: t1 = new_v
                elif i == 2: t2 = new_v
                else: t3 = new_v
        # Enforce non-decreasing TP order.
        vals = [t1, t2, t3]
        for i in range(1, 3):
            if vals[i] is not None and vals[i - 1] is not None:
                if vals[i] < vals[i - 1]:
                    # Swap or lift — lift current to previous + ATR step
                    vals[i] = _round(vals[i - 1] + atr * 0.8, round_dec)
                    issues.append(f"target_{i + 1} ({vals[i]}) below "
                                  f"target_{i} — lifted to {vals[i]}")
        t1, t2, t3 = vals
    else:
        # Sell mirror: SL must be strictly above entry; TPs below.
        if sl is not None and entry_high is not None:
            if sl <= entry_high:
                new_sl = _round(entry_high + max(_SL_MIN_ATR, 0.65 * atr), round_dec)
                issues.append(f"SL ({sl}) on/below entry ({entry_high}) — "
                              f"sanitized to {new_sl}")
                sl = new_sl
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None and entry_low is not None and v >= entry_low:
                prev = entry_low if i == 1 else ([t1, t2][i - 2] or entry_low)
                new_v = _round(prev - atr * (0.8 + 0.4 * i), round_dec)
                issues.append(f"target_{i} ({v}) above entry ({entry_low}) — "
                              f"sanitized to {new_v}")
                if i == 1: t1 = new_v
                elif i == 2: t2 = new_v
                else: t3 = new_v
        vals = [t1, t2, t3]
        for i in range(1, 3):
            if vals[i] is not None and vals[i - 1] is not None:
                if vals[i] > vals[i - 1]:
                    vals[i] = _round(vals[i - 1] - atr * 0.8, round_dec)
                    issues.append(f"target_{i + 1} ({vals[i]}) above "
                                  f"target_{i} — lowered to {vals[i]}")
        t1, t2, t3 = vals

    # ── 3. Volatility bounds ────────────────────────────────────────────────
    if sl is not None and entry_low is not None and entry_high is not None:
        if side == "buy":
            sl_dist = entry_low - sl
        else:
            sl_dist = sl - entry_high
        if sl_dist < _SL_MIN_ATR * atr:
            offset = _SL_MIN_ATR * atr
            if side == "buy":
                new_sl = _round(entry_low - offset, round_dec)
            else:
                new_sl = _round(entry_high + offset, round_dec)
            issues.append(f"SL distance ({sl_dist:.4g}) < {_SL_MIN_ATR}×ATR "
                          f"({offset:.4g}) — noise stop; raised to {new_sl}")
            sl = new_sl
        elif sl_dist > _SL_MAX_ATR * atr:
            offset = _SL_MAX_ATR * atr
            if side == "buy":
                new_sl = _round(entry_low - offset, round_dec)
            else:
                new_sl = _round(entry_high + offset, round_dec)
            issues.append(f"SL distance ({sl_dist:.4g}) > {_SL_MAX_ATR}×ATR "
                          f"({offset:.4g}) — off-market stop; clipped to {new_sl}")
            sl = new_sl

    if t1 is not None:
        if side == "buy":
            tp_dist = t1 - entry_high
        else:
            tp_dist = entry_low - t1
        if tp_dist < _TP_MIN_ATR * atr and tp_dist > 0:
            offset = _TP_MIN_ATR * atr
            if side == "buy":
                new_t1 = _round(entry_high + offset, round_dec)
            else:
                new_t1 = _round(entry_low - offset, round_dec)
            issues.append(f"TP1 distance ({tp_dist:.4g}) < {_TP_MIN_ATR}×ATR — "
                          f"too small; adjusted to {new_t1}")
            t1 = new_t1
        elif tp_dist > _TP_MAX_ATR * atr:
            offset = _TP_MAX_ATR * atr
            if side == "buy":
                new_t1 = _round(entry_high + offset, round_dec)
            else:
                new_t1 = _round(entry_low - offset, round_dec)
            issues.append(f"TP1 distance ({tp_dist:.4g}) > {_TP_MAX_ATR}×ATR — "
                          f"too wide; clipped to {new_t1}")
            t1 = new_t1

    # ── 4. Timeframe reach (intraday cap) ───────────────────────────────────
    if intraday:
        cap = _INTRADAY_CAP_ATR * atr
        # Rounding the clip can nudge it a fraction of a pip PAST the cap (e.g.
        # round(1.0945+0.002625, 5) = 1.09713 > cap). Never exceed the cap: if
        # the rounded value still overshoots, step it down one display quantum.
        q = 10.0 ** -round_dec
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None:
                if side == "buy":
                    dist = v - entry_high
                    if dist > cap:
                        new_v = _round(entry_high + cap, round_dec)
                        if new_v - entry_high > cap:
                            new_v = _round(new_v - q, round_dec)
                        issues.append(f"target_{i} ({v}) exceeds intraday cap "
                                      f"({cap:.4g}) — clipped to {new_v}")
                        v = new_v
                else:
                    dist = entry_low - v
                    if dist > cap:
                        new_v = _round(entry_low - cap, round_dec)
                        if entry_low - new_v > cap:
                            new_v = _round(new_v + q, round_dec)
                        issues.append(f"target_{i} ({v}) exceeds intraday cap "
                                      f"({cap:.4g}) — clipped to {new_v}")
                        v = new_v
                if i == 1: t1 = v
                elif i == 2: t2 = v
                else: t3 = v

    # ── 5. Recompute R:R after sanitization ─────────────────────────────────
    if side == "buy":
        risk = abs(entry_high - sl) if (entry_high is not None and sl is not None) else None
        reward = abs(t1 - entry_high) if (t1 is not None and entry_high is not None) else None
    else:
        risk = abs(sl - entry_high) if (sl is not None and entry_high is not None) else None
        reward = abs(entry_low - t1) if (t1 is not None and entry_low is not None) else None

    rr_val = round(reward / risk, 2) if (reward is not None and risk and risk > 0) else None
    rr_str = f"1:{rr_val}" if rr_val else None
    # Same floor as the board's quality scoring (board_levels.MIN_RR) — a
    # sub-floor setup is reported as not-ok so the board can apply its R:R
    # penalty; the validator itself never rejects on R:R alone.
    rr_ok = rr_val is not None and rr_val >= MIN_RR

    # Build sanitized output
    ez_out = {"low": entry_low, "high": entry_high}
    return {
        "entry_zone": ez_out,
        "entry_kind": L.get("entry_kind"),
        "entry_note": L.get("entry_note", ""),
        "stop_loss": sl,
        "invalidation": inv,
        "target_1": t1,
        "target_2": t2,
        "target_3": t3,
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_ok,
        "extreme_rr": rr_val is not None and rr_val > 10,
    }, issues
