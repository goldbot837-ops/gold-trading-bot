"""
Strategy Library — 2 XAUUSD Strategies
Strategies 1-37 (the original SMC/ICT institutional set) were removed
at the user's explicit request, keeping only the two most recently
built and verified strategies. Still recoverable from git history.
Each strategy has:
- get_signal(df_1h, df_5m, df_4h, df_daily) → signal dict
- ideal_conditions → what market conditions suit this strategy
- self-evolving win tracking per condition
"""

import pandas as pd
from datetime import datetime, timezone


def get_atr(df, period=14):
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]
    tr = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
    return float(tr.ewm(span=period, adjust=False).mean().iloc[-1])


def get_session():
    hour = datetime.now(timezone.utc).hour
    if 0  <= hour < 7:  return "ASIAN"
    if 7  <= hour < 12: return "LONDON"
    if 12 <= hour < 17: return "NEW_YORK"
    return "OFF"


def is_session(*sessions):
    return get_session() in sessions


# ── Refinement 1: Confirmation Candle ───────────────────────────
def has_confirmation_candle(df_5m: pd.DataFrame, direction: str) -> bool:
    """
    Checks if the last CLOSED 5min candle confirms the trade direction.
    LONG confirmation: candle closed bullish (close > open) with body > 40% of range
    SHORT confirmation: candle closed bearish (close < open) with body > 40% of range
    Never enters on the forming candle — always uses index -2 (last closed).
    """
    if len(df_5m) < 3:
        return False
    candle = df_5m.iloc[-2]  # last fully closed candle
    o = float(candle["Open"])
    h = float(candle["High"])
    l = float(candle["Low"])
    c = float(candle["Close"])
    candle_range = h - l
    if candle_range == 0:
        return False
    body = abs(c - o)
    body_pct = body / candle_range
    if body_pct < 0.40:
        return False  # indecision candle — not a confirmation
    if direction == "LONG":
        return c > o  # bullish close
    else:
        return c < o  # bearish close


# ── Refinement 2: Displacement Candle Detection ─────────────────
def has_displacement_candle(df_5m: pd.DataFrame, direction: str, lookback: int = 5) -> bool:
    """
    Detects a displacement candle — a strong, impulsive move candle that
    shows institutional participation. ICT requires this to confirm a real move.
    Criteria:
    - Body is at least 1.5x the average body of last 10 candles
    - Candle closed in the trade direction
    - Minimal wicks (body > 60% of range)
    """
    if len(df_5m) < lookback + 5:
        return False
    recent = df_5m.iloc[-(lookback+5):-1]
    avg_body = float((recent["Close"] - recent["Open"]).abs().mean())
    if avg_body == 0:
        return False
    for i in range(-lookback, -1):
        candle = df_5m.iloc[i]
        o = float(candle["Open"])
        h = float(candle["High"])
        l = float(candle["Low"])
        c = float(candle["Close"])
        body = abs(c - o)
        rng  = h - l
        if rng == 0:
            continue
        body_pct = body / rng
        is_displacement = (
            body > avg_body * 1.5 and
            body_pct > 0.60
        )
        if is_displacement:
            if direction == "LONG" and c > o:
                return True
            if direction == "SHORT" and c < o:
                return True
    return False


# ── Refinement 3: HTF Bias Alignment Check ──────────────────────
def check_htf_bias(df_1h: pd.DataFrame, df_4h: pd.DataFrame, direction: str) -> dict:
    """
    Checks if 1H and 4H timeframes agree with the trade direction.
    Returns {"aligned": bool, "score": int, "reason": str}
    Score: 2 = both agree, 1 = one agrees, 0 = both conflict
    """
    score  = 0
    checks = []

    def get_bias(df):
        if df is None or len(df) < 20:
            return "NEUTRAL"
        closes = df["Close"].values
        ema20  = float(pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1])
        ema50  = float(pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1])
        price  = float(closes[-1])
        if price > ema20 > ema50:
            return "BULLISH"
        elif price < ema20 < ema50:
            return "BEARISH"
        return "NEUTRAL"

    bias_1h = get_bias(df_1h)
    bias_4h = get_bias(df_4h)

    if direction == "LONG":
        if bias_1h == "BULLISH":
            score += 1; checks.append("1H bullish")
        elif bias_1h == "BEARISH":
            checks.append("1H bearish — conflict")
        if bias_4h == "BULLISH":
            score += 1; checks.append("4H bullish")
        elif bias_4h == "BEARISH":
            checks.append("4H bearish — conflict")
    else:
        if bias_1h == "BEARISH":
            score += 1; checks.append("1H bearish")
        elif bias_1h == "BULLISH":
            checks.append("1H bullish — conflict")
        if bias_4h == "BEARISH":
            score += 1; checks.append("4H bearish")
        elif bias_4h == "BULLISH":
            checks.append("4H bullish — conflict")

    return {
        "aligned": score >= 1,  # at least one HTF agrees
        "score":   score,
        "reason":  " | ".join(checks) if checks else "No HTF data"
    }


# ── Minimum ATR Filter ───────────────────────────────────────────
def market_is_active(df_5m: pd.DataFrame, min_atr: float = 2.0) -> bool:
    """
    Returns False if market is too quiet to trade reliably.
    Gold minimum ATR of $2 filters out dead/weekend-adjacent sessions.
    """
    try:
        atr = get_atr(df_5m)
        return atr >= min_atr
    except Exception:
        return True  # fail open — don't block if check fails


# ── Strategy 38: EMA 20/50 Cross + Asymmetric Retest ────────────
class EMA2050RetestStrategy:
    """
    User-specified rule set:
    1. Wait for the 20 EMA to cross the 50 EMA.
    2. Do not enter on the cross itself.
    3. Wait for price to retest the EMA zone.
    4. Buys require the 3rd retest; sells require only the 1st.
    5. SL ~20 pips beyond the 50 EMA (gold: 1 pip taken as $0.10, a
       common retail-broker convention for XAUUSD — 20 pips = $2.00).
    6. Exit is a genuine trend-invalidation exit (a close through the 50
       EMA), not a fixed take-profit — handled separately in
       gold_autotrader.py's per-cycle stop-check loop, since that needs
       to run against every open position regardless of which cycle
       opened it, the same way breakeven/trailing management already
       does. get_signal() below sets a generous fallback TP purely so
       this strategy satisfies the same RiskAgent/consensus machinery
       every other strategy goes through; in practice the EMA-close
       exit should trigger first almost every time.

    Stateless by design: re-derives the most recent cross and every
    retest since it directly from the available H1 history each call,
    rather than persisting retest-count state that could desync from
    reality after a restart or a data gap.
    """
    name = "EMA_20_50_RETEST"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 15,
    }

    SL_BUFFER_USD = 2.0
    ZONE_TOLERANCE_ATR_MULT = 0.15
    REQUIRED_RETESTS = {"BULLISH": 3, "BEARISH": 1}

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if not is_session("LONDON", "NEW_YORK"):
                return {"signal": "NONE", "reason": "Outside London/NY session"}
            if df_1h is None or len(df_1h) < 60:
                return {"signal": "NONE", "reason": "Insufficient H1 data"}

            closes = df_1h["Close"]
            ema20 = closes.ewm(span=20, adjust=False).mean()
            ema50 = closes.ewm(span=50, adjust=False).mean()
            atr = get_atr(df_1h)
            tol = atr * self.ZONE_TOLERANCE_ATR_MULT

            diff = (ema20 - ema50).values
            sign = [1 if d > 0 else (-1 if d < 0 else 0) for d in diff]

            cross_i = None
            for i in range(len(sign) - 2, 0, -1):
                if sign[i] != 0 and sign[i] != sign[i - 1] and sign[i - 1] != 0:
                    cross_i = i
                    break
            if cross_i is None or cross_i >= len(sign) - 1:
                return {"signal": "NONE", "reason": "No recent EMA20/50 cross found"}

            direction = "BULLISH" if sign[cross_i] > 0 else "BEARISH"
            required = self.REQUIRED_RETESTS[direction]

            was_away = False
            retest_count = 0
            retest_bar_idx = None
            for i in range(cross_i, len(closes)):
                lo = min(ema20.iloc[i], ema50.iloc[i]) - tol
                hi = max(ema20.iloc[i], ema50.iloc[i]) + tol
                px = closes.iloc[i]
                in_zone = lo <= px <= hi
                if not in_zone:
                    was_away = True
                elif in_zone and was_away:
                    retest_count += 1
                    retest_bar_idx = i
                    was_away = False

            # Exact match, not >= : firing on every retest past the Nth would
            # mean a "sell on the 1st retest" rule kept re-firing on the 2nd,
            # 3rd, etc. of the same ongoing trend instead of only the first.
            if retest_count != required:
                return {"signal": "NONE", "reason": f"{direction} cross — {retest_count}/{required} retests so far"}
            if retest_bar_idx != len(closes) - 1:
                return {"signal": "NONE", "reason": f"{direction} cross — {required}th retest already completed earlier, waiting for a new cross"}

            side = "LONG" if direction == "BULLISH" else "SHORT"
            price = float(closes.iloc[-1])
            ema50_now = float(ema50.iloc[-1])
            sl = ema50_now - self.SL_BUFFER_USD if side == "LONG" else ema50_now + self.SL_BUFFER_USD
            risk = abs(price - sl)
            if risk <= 0:
                return {"signal": "NONE", "reason": "Degenerate SL distance"}
            tp = price + risk * 6 if side == "LONG" else price - risk * 6

            return {
                "signal": side, "entry": price, "sl": sl, "tp": tp, "rr": 6.0,
                "reason": f"{direction} EMA20/50 cross, {required}th retest confirmed — will exit on 50 EMA close-through",
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"EMA retest error: {e}"}


# ── Strategy 39: Previous Day Liquidity Reclaim ─────────────────
class PreviousDayLiquidityReclaimStrategy:
    """
    Sweep of the previous day's high/low, reclaim, market-structure
    confirmation, then entry — never trades the first breakout.

    Architecture note on the original spec: it asked for nine separate
    classes (PreviousDayLevelDetector, LiquiditySweepDetector,
    ReclaimDetector, MarketStructureDetector, EntryManager,
    PositionManager, RiskManager, TradeLogger, ConfigurationManager) plus
    per-strategy session/news/spread/daily-loss/daily-trade-cap/one-
    position-at-a-time filters. This bot already has exactly those last
    six as real, working, bot-wide systems every one of the other 38
    strategies goes through (circuit_breaker.py = daily loss limit + daily
    trade cap + price-spike pause, news_guard.py = news filter,
    MarketConditionsAgent = spread, has_pos()/db_has_pos() = one position
    at a time, TPSLAgent/RiskAgent = risk management, database.py's
    save_trade/get_all_trades = trade logging, config.py + the
    load_memory/save_memory self-tuning pattern used everywhere in this
    file = configuration). Rebuilding separate versions of those six
    specifically for this strategy would fragment risk management into
    two systems that could disagree, instead of the one that already
    governs every trade this bot places. What genuinely IS specific to
    this strategy — previous-day levels, the sweep, the reclaim, the
    market-structure confirmation, the entry/SL/TP decision — is kept
    modular below as clearly separated private methods (one per
    concern), which gets the spec's actual goal (easy to extend with a
    new confirmation type, or an FVG/order-block filter, without
    touching the rest) without the architecture mismatch.

    Also: the spec's execution timeframe is M1. This bot has no M1
    fetcher anywhere — 5m is the finest granularity available (matching
    every other strategy in this file) — so 5m is used instead. Still
    fine-grained enough to resolve sweep → reclaim → confirmation
    sequencing within a trading day.

    Stateless by design, like EMA2050RetestStrategy: the "state machine"
    (IDLE → WAIT_FOR_SWEEP → WAIT_FOR_RECLAIM → WAIT_FOR_CONFIRMATION →
    ENTER_TRADE) is re-derived from today's actual 5-minute bars every
    call rather than persisted, so a restart or data gap can't leave it
    stuck in a stale state — "which state are we in" is just "what does
    today's price action actually show so far."
    """
    name = "PDH_PDL_LIQUIDITY_RECLAIM"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    # Configuration knobs (spec: "avoid hard-coded values, all thresholds
    # configurable") — kept as class attributes rather than a separate
    # ConfigurationManager so they're trivially overridable
    # (PreviousDayLiquidityReclaimStrategy.TP_MODE = "fixed_rr") without
    # another indirection layer.
    CONFIRMATION_MODE = "any"     # "mss", "engulfing", "displacement", or "any"
    TP_MODE = "previous_level"    # "previous_level" or "fixed_rr"
    FIXED_RR = 2.0
    ATR_SL_BUFFER_MULT = 0.25
    SWING_WINDOW = 3              # bars either side for a local swing point

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if not is_session("LONDON", "NEW_YORK"):
                return {"signal": "NONE", "reason": "Off session"}

            levels = self._get_previous_day_levels(df_daily)
            if levels is None:
                return {"signal": "NONE", "reason": "Insufficient daily data for PDH/PDL"}
            pdh, pdl = levels

            today = self._todays_bars(df_5m)
            if today is None or len(today) < 5:
                return {"signal": "NONE", "reason": "Not enough of today's bars yet"}

            sweep = self._detect_liquidity_sweep(today, pdh, pdl)
            if sweep is None:
                return {"signal": "NONE", "reason": f"No liquidity sweep of PDH ${pdh:.2f} / PDL ${pdl:.2f} yet today"}
            direction, sweep_price, sweep_idx = sweep

            reclaim_idx = self._detect_reclaim(today, direction, pdh, pdl, sweep_idx)
            if reclaim_idx is None:
                return {"signal": "NONE", "reason": f"{direction} sweep at ${sweep_price:.2f} — waiting for reclaim close"}

            confirm_idx, confirm_label = self._detect_confirmation(today, direction, reclaim_idx)
            if confirm_idx is None:
                return {"signal": "NONE", "reason": f"{direction} reclaim confirmed at bar {reclaim_idx} — waiting for market structure confirmation"}

            # Only fire on the bar the confirmation itself completed, not
            # every bar afterward — this is what makes ENTER_TRADE a single
            # state transition instead of a re-firing condition.
            if confirm_idx != len(today) - 1:
                return {"signal": "NONE", "reason": f"{direction} setup already confirmed earlier today ({confirm_label}) — waiting for a fresh sweep"}

            price = float(today["Close"].iloc[-1])
            atr = get_atr(df_5m)
            if direction == "LONG":
                sl = sweep_price - atr * self.ATR_SL_BUFFER_MULT
                tp = pdh if self.TP_MODE == "previous_level" else None
            else:
                sl = sweep_price + atr * self.ATR_SL_BUFFER_MULT
                tp = pdl if self.TP_MODE == "previous_level" else None

            risk = abs(price - sl)
            if risk <= 0:
                return {"signal": "NONE", "reason": "Degenerate SL distance"}
            if tp is None or abs(tp - price) <= 0:
                tp = price + risk * self.FIXED_RR if direction == "LONG" else price - risk * self.FIXED_RR
            rr = round(abs(tp - price) / risk, 2)

            return {
                "signal": direction, "entry": price, "sl": sl, "tp": tp, "rr": rr,
                "reason": f"{direction} PDH/PDL sweep (${sweep_price:.2f}) + reclaim + {confirm_label} confirmation",
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"PDH/PDL reclaim error: {e}"}

    def _get_previous_day_levels(self, df_daily):
        """Yesterday's completed daily candle — df_daily's last row is
        today's still-forming bar, same convention used elsewhere in this
        file (see AdvancedSupportResistanceStrategy._find_levels)."""
        if df_daily is None or len(df_daily) < 2:
            return None
        return float(df_daily["High"].iloc[-2]), float(df_daily["Low"].iloc[-2])

    def _todays_bars(self, df_5m):
        """
        Yahoo Finance returns intraday gold bars indexed in America/New_York,
        not UTC — comparing that directly against a UTC "today" would be
        wrong for the ~8 hours a day where the NY calendar date and the UTC
        calendar date disagree (roughly 20:00-04:00 UTC). Normalize to UTC
        first so "today" means the same day for both the index and "now".
        """
        if df_5m is None or df_5m.empty:
            return None
        idx = df_5m.index
        if idx.tz is not None:
            idx = idx.tz_convert("UTC")
        today_date = datetime.now(timezone.utc).date()
        mask = idx.date == today_date
        return df_5m[mask]

    def _detect_liquidity_sweep(self, today, pdh, pdl):
        """Most recent bar today where price traded through PDH or PDL —
        "most recent" so a strategy that already ran its full cycle once
        today can still pick up a fresh sweep later in the same session."""
        best = None
        for i in range(len(today)):
            bar = today.iloc[i]
            if float(bar["Low"]) < pdl:
                best = ("LONG", float(bar["Low"]), i)
            if float(bar["High"]) > pdh:
                best = ("SHORT", float(bar["High"]), i)
        return best

    def _detect_reclaim(self, today, direction, pdh, pdl, sweep_idx):
        """First close back inside the range after the sweep bar."""
        for i in range(sweep_idx + 1, len(today)):
            close = float(today["Close"].iloc[i])
            if direction == "LONG" and close > pdl:
                return i
            if direction == "SHORT" and close < pdh:
                return i
        return None

    def _detect_confirmation(self, today, direction, reclaim_idx):
        """
        Checks (in order) for whichever confirmation type(s)
        CONFIRMATION_MODE allows, on each bar after the reclaim. Returns
        (bar_index, label) for the first bar where a confirmation fires,
        or (None, None).
        """
        want_mss = self.CONFIRMATION_MODE in ("mss", "any")
        want_engulf = self.CONFIRMATION_MODE in ("engulfing", "any")
        want_displacement = self.CONFIRMATION_MODE in ("displacement", "any")

        for i in range(reclaim_idx, len(today)):
            if want_mss and self._is_structure_shift(today, direction, i):
                return i, "MSS/CHOCH"
            if want_engulf and self._is_engulfing(today, direction, i):
                return i, "engulfing candle"
            if want_displacement and i >= 1:
                window = today.iloc[max(0, i - 6):i + 1]
                if len(window) >= 6 and has_displacement_candle(window, direction):
                    return i, "displacement candle"
        return None, None

    def _is_structure_shift(self, today, direction, i):
        """MSS/CHOCH: a break of the most recent local swing point in the
        anticipated new direction — the standard SMC/ICT definition."""
        w = self.SWING_WINDOW
        if i < w * 2 + 1:
            return False
        highs = today["High"].values[:i + 1]
        lows = today["Low"].values[:i + 1]
        swing_high = swing_low = None
        for j in range(len(highs) - w - 1, w, -1):
            seg_h = highs[j - w:j + w + 1]
            if highs[j] == max(seg_h) and swing_high is None:
                swing_high = highs[j]
            seg_l = lows[j - w:j + w + 1]
            if lows[j] == min(seg_l) and swing_low is None:
                swing_low = lows[j]
            if swing_high is not None and swing_low is not None:
                break
        close = float(today["Close"].iloc[i])
        if direction == "LONG" and swing_high is not None:
            return close > swing_high
        if direction == "SHORT" and swing_low is not None:
            return close < swing_low
        return False

    def _is_engulfing(self, today, direction, i):
        if i < 1:
            return False
        prev, cur = today.iloc[i - 1], today.iloc[i]
        p_o, p_c = float(prev["Open"]), float(prev["Close"])
        c_o, c_c = float(cur["Open"]), float(cur["Close"])
        if direction == "LONG":
            return p_c < p_o and c_c > c_o and c_o <= p_c and c_c >= p_o
        else:
            return p_c > p_o and c_c < c_o and c_o >= p_c and c_c <= p_o


# ── Strategy Registry ────────────────────────────────────────────
# Strategies 1-37 (the original SMC/ICT institutional set) were removed
# at the user's explicit request — kept only the two newest, most
# recently built and verified strategies. Still in git history if ever
# needed again.
ALL_STRATEGIES = [
    EMA2050RetestStrategy(),
    PreviousDayLiquidityReclaimStrategy(),
]

STRATEGY_MAP = {s.name: s for s in ALL_STRATEGIES}
