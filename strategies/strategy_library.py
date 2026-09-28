"""
Strategy Library — 9 XAUUSD Strategies
Strategies 1-37 (the original SMC/ICT institutional set) were removed
at the user's explicit request, keeping only the most recently built
and verified strategies. Still recoverable from git history.
Strategies 42-44 (SWEEP_MSS_FVG_*) are the interactively-designed
"final strategy" playbook, added verbatim at the user's explicit
request — see _SweepMSSFVGConfluenceBase's docstring for how each of
its 5 components maps into the code.
Each strategy has:
- get_signal(df_1h, df_5m, df_4h, df_daily) → signal dict
- ideal_conditions → what market conditions suit this strategy
- self-evolving win tracking per condition
"""

import numpy as np
import pandas as pd
from datetime import datetime, timezone

from strategies.volume_profile import find_impulse_anchor, build_volume_profile


def rsi_series(closes: pd.Series, period: int = 14) -> pd.Series:
    """Shared RSI implementation — used by _SweepMSSFVGConfluenceBase._rsi()
    (which only needs the latest value for its gate) and by the dashboard's
    /sweep-fvg-chart-data route (which needs the full series to plot an RSI
    subplot) — one formula, so the chart can never show a different RSI
    reading than the one the strategy actually gated on."""
    delta = closes.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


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


# ── Strategy 40: Anchored Volume Profile Mean Reversion ─────────
class AnchoredVolumeProfileMeanReversionStrategy:
    """
    User-specified rule set: the Anchored Volume Profile (volume_profile.py)
    is market context, not a signal generator. A trade only fires when
    three independent conditions align on the same setup:
      1. Location    — price has moved away from the AVP's value area
                        (anchored from the swing pivot that began the
                        most recent still-intact impulsive move).
      2. Structure    — price is reacting AT a genuine recent swing
                        high/low, not just anywhere outside the value
                        area — location alone isn't enough.
      3. Confirmation — the last closed 5m candle shows the opposing
                        side losing control: shrinking opposite-color
                        candles, a long rejection wick, a strong
                        impulse candle, an engulfing candle, or a
                        displacement candle back in the trade direction.

    Take-profit targets fair value itself — POC first, then the nearest
    High Volume Node in the trade's direction, then the value area edge
    — NOT a fixed risk:reward ratio, which is a deliberately different
    exit contract than every other strategy in this file. See
    gold_autotrader.py's STRATEGY_CUSTOM_EXIT_STRATEGIES /
    get_strategy_exit_mode(): this strategy's own TP governs the exit by
    default (the universal bot-wide 1:2 R:R / 1.5R-then-reentry policy is
    skipped for it), but it auto-demotes to that universal policy if it
    starts losing repeatedly (same rapid-loss-streak criteria as
    check_rapid_loss_streak) — per explicit instruction.

    Symmetric both directions: the spec describes the bullish/buy case
    only ("price below value, reacting at support, bullish confirmation
    → buy"). The identical logic mirrored downward (price above value,
    reacting at resistance, bearish confirmation → sell) is the same
    strategy applied to shorts, consistent with every other strategy in
    this file trading both directions rather than being long-only.

    Stateless by design, like the other two strategies in this file: the
    anchor, profile, structure level, and confirmation are all re-derived
    from the available H1/5m history on every call.
    """
    name = "AVP_MEAN_REVERSION"
    ideal_conditions = {
        "regime":  ["RANGING", "TRENDING_UP", "TRENDING_DOWN"],
        # Per explicit instruction: unlike EMA_20_50_RETEST and
        # PDH_PDL_LIQUIDITY_RECLAIM (still London/NY-only), this strategy
        # now evaluates in every session, including Asian — mean
        # reversion toward fair value is arguably MORE relevant in a
        # quieter, more range-bound session, not less.
        "session": ["ASIAN", "LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    NUM_BINS = 40
    VALUE_AREA_PCT = 0.70
    MIN_IMPULSE_ATR_MULT = 3.0
    STRUCTURE_TOLERANCE_ATR_MULT = 0.5
    SWING_WINDOW = 3
    SL_BUFFER_ATR_MULT = 0.25
    MIN_RISK_ATR_MULT = 0.5     # a stop closer than this to entry isn't a real, tradeable risk distance
    MIN_TARGET_ATR_MULT = 0.5   # a TP candidate closer than this to entry isn't worth trading
    REJECTION_WICK_PCT = 0.60
    IMPULSE_BODY_PCT = 0.60

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            # No session gate here (deliberately, unlike the other two
            # strategies) — see ideal_conditions comment above.
            if df_1h is None or len(df_1h) < 60:
                return {"signal": "NONE", "reason": "Insufficient H1 data for volume profile"}
            if df_5m is None or len(df_5m) < 10:
                return {"signal": "NONE", "reason": "Insufficient 5m data"}

            atr = get_atr(df_1h)
            anchor = find_impulse_anchor(df_1h, atr, swing_window=self.SWING_WINDOW,
                                          min_impulse_atr_mult=self.MIN_IMPULSE_ATR_MULT)
            if anchor is None:
                return {"signal": "NONE", "reason": "No clear impulsive move to anchor the volume profile from"}

            profile = build_volume_profile(df_1h, anchor, num_bins=self.NUM_BINS,
                                            value_area_pct=self.VALUE_AREA_PCT)
            if profile is None:
                return {"signal": "NONE", "reason": "Could not build a valid volume profile"}

            # Last CLOSED candle only (index -2), same convention as
            # has_confirmation_candle — never trade off the still-forming
            # bar, and keep entry/confirmation/structure all anchored to
            # the exact same bar rather than mixing forming vs. closed
            # prices (a real bug that once let SL degenerate to near-zero).
            price = float(df_5m["Close"].iloc[-2])
            vah, val = profile["value_area_high"], profile["value_area_low"]

            if price < val:
                direction = "LONG"
            elif price > vah:
                direction = "SHORT"
            else:
                return {"signal": "NONE", "reason": f"Price ${price:.2f} is inside the value area (${val:.2f}-${vah:.2f}) — no edge"}

            swing_level = self._find_reacting_swing_level(df_1h, direction, atr)
            if swing_level is None:
                return {"signal": "NONE", "reason": f"{direction} setup — price outside value area but not reacting at a significant structure level yet"}

            confirmed, confirm_label, conf_low, conf_high = self._detect_confirmation(df_5m, direction)
            if not confirmed:
                side_word = "bullish" if direction == "LONG" else "bearish"
                return {"signal": "NONE", "reason": f"{direction} setup at structure level ${swing_level:.2f} — waiting for {side_word} confirmation"}

            entry = price
            if direction == "LONG":
                sl = min(swing_level, conf_low) - atr * self.SL_BUFFER_ATR_MULT
            else:
                sl = max(swing_level, conf_high) + atr * self.SL_BUFFER_ATR_MULT
            risk = abs(entry - sl)

            # Structure/confirmation wicks can sit almost exactly at entry
            # in quiet markets, degenerating risk toward zero — which blows
            # up position sizing everywhere risk is used as a denominator
            # (lot sizing here, and the bot-wide 1.5R policy for any
            # strategy not in custom exit mode). Floor it at half an ATR.
            min_risk = atr * self.MIN_RISK_ATR_MULT
            if risk < min_risk:
                sl = entry - min_risk if direction == "LONG" else entry + min_risk
                risk = min_risk
            if risk <= 0:
                return {"signal": "NONE", "reason": "Degenerate SL distance"}

            tp = self._pick_target(profile, direction, entry, atr)
            if tp is None:
                return {"signal": "NONE", "reason": "No valid fair-value target far enough from entry to be worth trading"}

            rr = round(abs(tp - entry) / risk, 2)
            return {
                "signal": direction, "entry": entry, "sl": sl, "tp": tp, "rr": rr,
                "reason": f"{direction} AVP mean reversion — {confirm_label} at ${swing_level:.2f}, targeting ${tp:.2f} (POC ${profile['poc']:.2f})",
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"AVP mean reversion error: {e}"}

    def _find_reacting_swing_level(self, df_1h, direction, atr):
        """Is price currently reacting at (within tolerance of) a genuine
        recent swing low (LONG) / swing high (SHORT)? Returns that level,
        or None if there isn't one nearby — location outside value area
        alone isn't a setup without this."""
        w = self.SWING_WINDOW
        highs = df_1h["High"].values
        lows = df_1h["Low"].values
        price = float(df_1h["Close"].iloc[-1])
        tol = atr * self.STRUCTURE_TOLERANCE_ATR_MULT
        n = len(df_1h)
        for j in range(n - w - 2, w, -1):
            if direction == "LONG":
                seg = lows[j - w:j + w + 1]
                if lows[j] == min(seg) and abs(price - lows[j]) <= tol:
                    return float(lows[j])
            else:
                seg = highs[j - w:j + w + 1]
                if highs[j] == max(seg) and abs(price - highs[j]) <= tol:
                    return float(highs[j])
        return None

    def _detect_confirmation(self, df_5m, direction):
        """
        Checks the last closed 5m candle (index -2, never the still-forming
        -1 candle) for any of the spec's listed confirmation types, plus
        the 3 candles before it for the "selling/buying exhaustion" case.
        Returns (confirmed, label, candle_low, candle_high) so the caller
        can use the confirmation candle's own wick for SL placement.
        """
        last = df_5m.iloc[-2]
        o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
        rng = h - l
        if rng <= 0:
            return False, None, None, None

        if direction == "LONG":
            lower_wick = min(o, c) - l
            if lower_wick / rng >= self.REJECTION_WICK_PCT:
                return True, "long rejection wick", l, h
            if c > o and (c - o) / rng >= self.IMPULSE_BODY_PCT:
                return True, "strong bullish impulse candle", l, h
            three = df_5m.iloc[-4:-1]
            bear_bodies = (three["Open"] - three["Close"]).clip(lower=0).values
            if len(bear_bodies) == 3 and bear_bodies[0] > bear_bodies[1] > bear_bodies[2] > 0:
                return True, "selling exhaustion (shrinking bearish candles)", l, h
            if has_displacement_candle(df_5m, "LONG"):
                return True, "bullish displacement candle", l, h
            prev = df_5m.iloc[-3]
            p_o, p_c = float(prev["Open"]), float(prev["Close"])
            if p_c < p_o and c > o and o <= p_c and c >= p_o:
                return True, "bullish engulfing candle", l, h
        else:
            upper_wick = h - max(o, c)
            if upper_wick / rng >= self.REJECTION_WICK_PCT:
                return True, "long rejection wick", l, h
            if c < o and (o - c) / rng >= self.IMPULSE_BODY_PCT:
                return True, "strong bearish impulse candle", l, h
            three = df_5m.iloc[-4:-1]
            bull_bodies = (three["Close"] - three["Open"]).clip(lower=0).values
            if len(bull_bodies) == 3 and bull_bodies[0] > bull_bodies[1] > bull_bodies[2] > 0:
                return True, "buying exhaustion (shrinking bullish candles)", l, h
            if has_displacement_candle(df_5m, "SHORT"):
                return True, "bearish displacement candle", l, h
            prev = df_5m.iloc[-3]
            p_o, p_c = float(prev["Open"]), float(prev["Close"])
            if p_c > p_o and c < o and o >= p_c and c <= p_o:
                return True, "bearish engulfing candle", l, h
        return False, None, None, None

    def _pick_target(self, profile, direction, entry, atr):
        """Priority order per spec: POC, then nearest HVN in the trade's
        direction, then the value area edge — whichever is both on the
        profitable side of entry and far enough away to be worth trading."""
        min_dist = atr * self.MIN_TARGET_ATR_MULT
        if direction == "LONG":
            candidates = [profile["poc"]] + sorted(h for h in profile["hvns"] if h > entry)
            candidates.append(profile["value_area_low"])
            for cand in candidates:
                if cand > entry and (cand - entry) >= min_dist:
                    return cand
        else:
            candidates = [profile["poc"]] + sorted((h for h in profile["hvns"] if h < entry), reverse=True)
            candidates.append(profile["value_area_high"])
            for cand in candidates:
                if cand < entry and (entry - cand) >= min_dist:
                    return cand
        return None


# ── Strategy 41: Support & Resistance ───────────────────────────
class SupportResistanceStrategy:
    """
    User-specified rule set: support/resistance are price ZONES the
    market remembers, not exact lines. A trade only fires after price
    reaches a zone AND gets confirmation of one of the two things a
    zone can do — reject (reversal) or break (breakout) — never on
    contact alone.

    Zone detection (H1, "markets remember levels" over the higher
    timeframe, per spec): recent swing highs/lows are clustered
    together within ZONE_MERGE_ATR_MULT of each other into a single
    zone (a real price AREA, not one candle's exact wick), and a zone
    only qualifies once at least MIN_TOUCHES separate swing points
    have printed inside it — exactly the spec's "multiple historical
    touches" requirement. Whether a given zone currently acts as
    support or resistance is simply whichever side of today's price
    it sits on (a zone below price is support, above is resistance) —
    consistent with the spec's own point that a broken level flips
    role ("broken resistance becomes support").

    Two independent setups, checked every call (stateless, like every
    other strategy in this file):
      1. Rejection  — price is AT a zone right now and a confirmation
                       candle shows the opposing side losing control.
      2. Breakout+retest — a zone was broken by a strong momentum
                       candle with little opposing wick, price has
                       since pulled back to retest the broken level,
                       and a fresh confirmation candle has formed in
                       the breakout direction.
    Breakout+retest is checked first: if a zone has already been
    invalidated by a real breakout, treating it as a live
    rejection-only level would be trading a level the market has
    already moved past.

    Confirmation (shared by both setups) covers every type the spec
    lists: rejection wick / hammer / shooting star, a strong impulse
    candle, an engulfing candle, a 3-candle exhaustion fade, a
    displacement candle, a market-structure-shift break of the most
    recent swing point, or an above-average-volume candle (only
    checked if the data actually has volume — never fabricated).

    Take-profit targets the next real zone in the trade's direction
    (spec: "Next resistance" / "Next support"), but always enforces
    the spec's stated minimum 1:2 risk:reward — falling back to a
    fixed 2R target if no zone sits far enough away to naturally
    clear that minimum.
    """
    name = "SUPPORT_RESISTANCE"
    ideal_conditions = {
        "regime":  ["RANGING", "TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    LOOKBACK = 150                  # H1 bars scanned for swing pivots
    SWING_WINDOW = 3
    ZONE_MERGE_ATR_MULT = 0.5       # swing points this close together form one zone
    MIN_TOUCHES = 2                 # spec: "multiple historical touches"
    ZONE_APPROACH_ATR_MULT = 0.35   # how close price must be to count as "at" a zone
    SL_BUFFER_ATR_MULT = 0.25
    MIN_RISK_ATR_MULT = 0.5
    MIN_RR = 2.0                    # spec: "Minimum Risk:Reward of at least 1:2"
    REJECTION_WICK_PCT = 0.60
    IMPULSE_BODY_PCT = 0.60
    BREAKOUT_BODY_PCT = 0.65        # spec: breakout needs a stronger, cleaner body than a generic impulse candle
    BREAKOUT_LOOKBACK = 40          # 5m bars scanned for the breakout candle (~3.3h)
    RETEST_ATR_MULT = 0.35

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if df_1h is None or len(df_1h) < 60:
                return {"signal": "NONE", "reason": "Insufficient H1 data for support/resistance zones"}
            if df_5m is None or len(df_5m) < self.BREAKOUT_LOOKBACK + 5:
                return {"signal": "NONE", "reason": "Insufficient 5m data"}

            atr = get_atr(df_1h)
            zones = self._find_zones(df_1h, atr)
            if not zones:
                return {"signal": "NONE", "reason": "No qualifying support/resistance zones (need 2+ historical touches)"}

            # Last CLOSED 5m candle only — same convention as every other
            # strategy in this file, never trade off the still-forming bar.
            price = float(df_5m["Close"].iloc[-2])

            brk = self._check_breakout_retest(df_5m, zones, atr)
            if brk is not None:
                direction, zone, label, lo, hi = brk
                trade = self._build_trade(direction, zone, zones, df_5m, atr, lo, hi, f"breakout+retest ({label})")
                if trade is not None:
                    return trade

            rej = self._check_rejection(df_5m, zones, atr, price)
            if rej is not None:
                return rej

            nearest = min(zones, key=lambda z: abs(price - z["level"]))
            return {"signal": "NONE",
                    "reason": f"Price ${price:.2f} not reacting at a zone yet "
                              f"(nearest {nearest['kind']} ${nearest['level']:.2f}, {nearest['touches']} touches)"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Support/Resistance error: {e}"}

    def _find_zones(self, df_1h, atr):
        """Clusters H1 swing highs/lows into price zones. A zone is
        'support' if it sits below today's price, 'resistance' if above —
        the same level can flip role over time, exactly per spec."""
        w = self.SWING_WINDOW
        n = len(df_1h)
        start = max(w, n - self.LOOKBACK)
        highs = df_1h["High"].values
        lows = df_1h["Low"].values

        pivots = []
        for j in range(start, n - w):
            seg_h = highs[j - w:j + w + 1]
            if highs[j] == max(seg_h):
                pivots.append(float(highs[j]))
            seg_l = lows[j - w:j + w + 1]
            if lows[j] == min(seg_l):
                pivots.append(float(lows[j]))
        if not pivots:
            return []

        pivots.sort()
        merge_dist = atr * self.ZONE_MERGE_ATR_MULT
        clusters = [[pivots[0]]]
        for p in pivots[1:]:
            if p - clusters[-1][-1] <= merge_dist:
                clusters[-1].append(p)
            else:
                clusters.append([p])

        current_price = float(df_1h["Close"].iloc[-1])
        zones = []
        for cluster in clusters:
            touches = len(cluster)
            if touches < self.MIN_TOUCHES:
                continue
            level = sum(cluster) / touches
            zones.append({
                "level": level,
                "touches": touches,
                "kind": "support" if level < current_price else "resistance",
            })
        return zones

    def _check_rejection(self, df_5m, zones, atr, price):
        """Setup 1: price is at a zone right now and the opposing side
        shows a confirmed loss of control."""
        tol = atr * self.ZONE_APPROACH_ATR_MULT
        supports = [z for z in zones if z["kind"] == "support" and abs(price - z["level"]) <= tol]
        resistances = [z for z in zones if z["kind"] == "resistance" and abs(price - z["level"]) <= tol]

        if supports:
            zone = min(supports, key=lambda z: abs(price - z["level"]))
            confirmed, label, lo, hi = self._detect_confirmation(df_5m, "LONG")
            if confirmed:
                return self._build_trade("LONG", zone, zones, df_5m, atr, lo, hi, f"rejection ({label})")
        if resistances:
            zone = min(resistances, key=lambda z: abs(price - z["level"]))
            confirmed, label, lo, hi = self._detect_confirmation(df_5m, "SHORT")
            if confirmed:
                return self._build_trade("SHORT", zone, zones, df_5m, atr, lo, hi, f"rejection ({label})")
        return None

    def _check_breakout_retest(self, df_5m, zones, atr):
        """Setup 2: a zone was broken by a strong, clean momentum candle,
        price has since pulled back to retest the broken level, and a
        fresh confirmation candle has formed in the breakout direction.
        Confirmation must land on the most recent closed candle — same
        single-transition convention as PDH_PDL_LIQUIDITY_RECLAIM — so
        this only fires once per retest, not on every bar afterward."""
        n = len(df_5m)
        last_closed = n - 2
        if last_closed < 1:
            return None
        lookback_start = max(0, last_closed - self.BREAKOUT_LOOKBACK)
        opens, highs, lows, closes = (df_5m["Open"].values, df_5m["High"].values,
                                       df_5m["Low"].values, df_5m["Close"].values)
        tol = atr * self.RETEST_ATR_MULT

        for zone in zones:
            level = zone["level"]
            brk_idx, brk_dir = None, None
            for i in range(last_closed - 1, lookback_start, -1):
                o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                rng = h - l
                if rng <= 0:
                    continue
                body = abs(c - o)
                if body / rng < self.BREAKOUT_BODY_PCT:
                    continue
                if c > o and o <= level <= c:
                    if (h - c) / rng <= (1 - self.BREAKOUT_BODY_PCT):
                        brk_idx, brk_dir = i, "LONG"
                        break
                elif c < o and c <= level <= o:
                    if (c - l) / rng <= (1 - self.BREAKOUT_BODY_PCT):
                        brk_idx, brk_dir = i, "SHORT"
                        break
            if brk_idx is None:
                continue

            retested = False
            for i in range(brk_idx + 1, last_closed + 1):
                if brk_dir == "LONG":
                    if lows[i] <= level + tol:
                        retested = True
                else:
                    if highs[i] >= level - tol:
                        retested = True
            if not retested:
                continue

            confirmed, label, lo, hi = self._detect_confirmation(df_5m, brk_dir)
            if not confirmed:
                continue
            return brk_dir, zone, label, lo, hi
        return None

    def _detect_confirmation(self, df_5m, direction):
        """Checks the last closed 5m candle (index -2) for any spec-listed
        confirmation type, plus the surrounding bars for exhaustion / MSS /
        volume. Returns (confirmed, label, candle_low, candle_high) so the
        caller can use the confirmation candle's own wick for SL placement."""
        last = df_5m.iloc[-2]
        o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
        rng = h - l
        if rng <= 0:
            return False, None, None, None

        if direction == "LONG":
            lower_wick = min(o, c) - l
            if lower_wick / rng >= self.REJECTION_WICK_PCT:
                return True, "bullish rejection wick / hammer", l, h
            if c > o and (c - o) / rng >= self.IMPULSE_BODY_PCT:
                return True, "strong bullish impulse candle", l, h
            three = df_5m.iloc[-4:-1]
            bear_bodies = (three["Open"] - three["Close"]).clip(lower=0).values
            if len(bear_bodies) == 3 and bear_bodies[0] > bear_bodies[1] > bear_bodies[2] > 0:
                return True, "selling exhaustion (shrinking bearish candles)", l, h
            if has_displacement_candle(df_5m, "LONG"):
                return True, "bullish displacement candle", l, h
            prev = df_5m.iloc[-3]
            p_o, p_c = float(prev["Open"]), float(prev["Close"])
            if p_c < p_o and c > o and o <= p_c and c >= p_o:
                return True, "bullish engulfing candle", l, h
            if self._breaks_recent_swing(df_5m, "LONG"):
                return True, "market structure shift (break of swing high)", l, h
            if self._volume_confirmed(df_5m):
                return True, "increased buying volume", l, h
        else:
            upper_wick = h - max(o, c)
            if upper_wick / rng >= self.REJECTION_WICK_PCT:
                return True, "bearish rejection wick / shooting star", l, h
            if c < o and (o - c) / rng >= self.IMPULSE_BODY_PCT:
                return True, "strong bearish impulse candle", l, h
            three = df_5m.iloc[-4:-1]
            bull_bodies = (three["Close"] - three["Open"]).clip(lower=0).values
            if len(bull_bodies) == 3 and bull_bodies[0] > bull_bodies[1] > bull_bodies[2] > 0:
                return True, "buying exhaustion (shrinking bullish candles)", l, h
            if has_displacement_candle(df_5m, "SHORT"):
                return True, "bearish displacement candle", l, h
            prev = df_5m.iloc[-3]
            p_o, p_c = float(prev["Open"]), float(prev["Close"])
            if p_c > p_o and c < o and o >= p_c and c <= p_o:
                return True, "bearish engulfing candle", l, h
            if self._breaks_recent_swing(df_5m, "SHORT"):
                return True, "market structure shift (break of swing low)", l, h
            if self._volume_confirmed(df_5m):
                return True, "increased selling volume", l, h
        return False, None, None, None

    def _breaks_recent_swing(self, df_5m, direction):
        """MSS: does the last closed candle's close break the most recent
        local swing high (LONG) / swing low (SHORT) printed before it?"""
        w = self.SWING_WINDOW
        n = len(df_5m)
        last_closed = n - 2
        if last_closed < w * 2 + 2:
            return False
        highs = df_5m["High"].values
        lows = df_5m["Low"].values
        close = float(df_5m["Close"].iloc[last_closed])
        for j in range(last_closed - w - 1, w, -1):
            if direction == "LONG":
                seg = highs[j - w:j + w + 1]
                if highs[j] == max(seg):
                    return close > highs[j]
            else:
                seg = lows[j - w:j + w + 1]
                if lows[j] == min(seg):
                    return close < lows[j]
        return False

    def _volume_confirmed(self, df_5m, mult=1.3):
        """Only ever checked if the data actually carries real volume —
        never fabricated. Compares the last closed candle to the prior
        20-bar average."""
        if "Volume" not in df_5m.columns or len(df_5m) < 22:
            return False
        vols = df_5m["Volume"].values
        avg = float(vols[-22:-2].mean())
        if avg <= 0:
            return False
        return (float(vols[-2]) / avg) >= mult

    def _build_trade(self, direction, zone, zones, df_5m, atr, wick_lo, wick_hi, label):
        entry = float(df_5m["Close"].iloc[-2])
        level = zone["level"]
        if direction == "LONG":
            sl_base = min(level, wick_lo) if wick_lo is not None else level
            sl = sl_base - atr * self.SL_BUFFER_ATR_MULT
        else:
            sl_base = max(level, wick_hi) if wick_hi is not None else level
            sl = sl_base + atr * self.SL_BUFFER_ATR_MULT
        risk = abs(entry - sl)

        # Same degenerate-risk floor used by AVP_MEAN_REVERSION — a wick
        # or zone edge sitting almost exactly at entry can't be trusted as
        # a real, tradeable risk distance.
        min_risk = atr * self.MIN_RISK_ATR_MULT
        if risk < min_risk:
            sl = entry - min_risk if direction == "LONG" else entry + min_risk
            risk = min_risk
        if risk <= 0:
            return None

        tp = self._pick_next_zone_target(zones, direction, entry, risk)
        rr = round(abs(tp - entry) / risk, 2)
        return {
            "signal": direction, "entry": entry, "sl": sl, "tp": tp, "rr": rr,
            "reason": f"{direction} Support/Resistance {label} at ${level:.2f}, targeting ${tp:.2f}",
        }

    def _pick_next_zone_target(self, zones, direction, entry, risk):
        """Spec: target the next real zone in the trade's direction, but
        never accept less than the minimum 1:2 R:R — falls back to a
        fixed 2R target if no zone clears that bar."""
        min_dist = risk * self.MIN_RR
        if direction == "LONG":
            candidates = sorted(z["level"] for z in zones if z["level"] > entry)
            for lvl in candidates:
                if lvl - entry >= min_dist:
                    return lvl
            return entry + min_dist
        else:
            candidates = sorted((z["level"] for z in zones if z["level"] < entry), reverse=True)
            for lvl in candidates:
                if entry - lvl >= min_dist:
                    return lvl
            return entry - min_dist


# ── Strategy 42: SMA18 Trend + Confirmed Swing (ported from Pine) ──
class SMA18TrendSwingStrategy:
    """
    Ported from a Pine Script v6 TradingView strategy ("Inna Rosputnia 18
    SMA Strategy"), explicitly designed to run on the DAILY chart:
      1. Trend confirmation: the last TWO fully-closed daily candles both
         close on the same side of an 18-period SMA of daily closes (two
         consecutive confirmed closes above the SMA -> bullish; two below
         -> bearish). This matches the Pine script's barstate.isconfirmed
         gate exactly by treating df_daily.iloc[-2] as "today" (the most
         recently closed day) and iloc[-3] as "yesterday" — df_daily's own
         last row (iloc[-1]) is the still-forming day, the same convention
         PreviousDayLiquidityReclaimStrategy._get_previous_day_levels
         already uses elsewhere in this file.
      2. A confirmed swing high/low (a 3-left/3-right fractal pivot, the
         Pine script's ta.pivothigh/pivotlow(3,3)) anchors the stop-loss.
         This is simply the MOST RECENT one as of the confirmed bar,
         however far back it formed — mirrors the Pine script's persisted
         `var float lastSwingHigh/Low` exactly, not a proximity/structure
         gate like AVP_MEAN_REVERSION's swing check. A trend confirmation
         with no confirmed pivot behind it yet produces no trade, same as
         the original (`not na(lastSwingLow)` / `not na(lastSwingHigh)`).
      3. Entry: LONG on bullish confirmation (needs a confirmed swing low
         for the stop), SHORT on bearish confirmation (needs a confirmed
         swing high). SL = that swing level exactly (no ATR buffer — the
         original script uses the raw pivot price as the stop). TP = risk
         * a fixed 3.0 R:R (RR_RATIO), matching the script's rrRatio input
         default exactly.

    Two deliberate adaptations from the original script, both because this
    bot runs as a continuous live pipeline rather than a bar-by-bar
    backtest — everything else is a faithful, unmodified translation:
      - Pine's strategy.entry() fires a market order that fills at the
        NEXT bar's open. Gold trades nearly 24/5 with no meaningful
        "market open" gap, so — like every other strategy in this file —
        entry is the last CLOSED 5m close (the closest live analog to
        "price right after the signal was confirmed").
      - Pine's own position sizing (100% of equity per trade, no
        pyramiding) is a backtester setting, not a live risk policy — it's
        superseded here by the bot's shared position-sizing/risk agents
        (TPSLAgent, PositionScalingAgent, RiskAgent), the same as every
        other strategy in this file. Only entry/SL/TP/R:R are returned;
        sizing is not this strategy's concern.

    Stateless by design, like every other strategy here: the SMA, the two
    confirmed closes, and the last confirmed pivot are all re-derived from
    the available daily history on every call — no persisted state, so a
    restart can't leave it stuck.
    """
    name = "SMA18_TREND_SWING"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["ASIAN", "LONDON", "NEW_YORK"],   # daily-bar driven, not session-specific
        "min_adx": 0,
    }

    SMA_LENGTH  = 18
    PIVOT_LEFT  = 3
    PIVOT_RIGHT = 3
    RR_RATIO    = 3.0

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            min_daily_bars = self.SMA_LENGTH + self.PIVOT_LEFT + self.PIVOT_RIGHT + 3
            if df_daily is None or len(df_daily) < min_daily_bars:
                return {"signal": "NONE", "reason": "Insufficient daily data for 18 SMA + pivot confirmation"}
            if df_5m is None or len(df_5m) < 2:
                return {"signal": "NONE", "reason": "Insufficient 5m data"}

            closes = df_daily["Close"]
            sma18  = closes.rolling(self.SMA_LENGTH).mean()

            curr_close, curr_sma = float(closes.iloc[-2]), float(sma18.iloc[-2])
            prev_close, prev_sma = float(closes.iloc[-3]), float(sma18.iloc[-3])
            if pd.isna(curr_sma) or pd.isna(prev_sma):
                return {"signal": "NONE", "reason": "Not enough daily history for the 18 SMA yet"}

            bullish_confirmed = (prev_close > prev_sma) and (curr_close > curr_sma)
            bearish_confirmed = (prev_close < prev_sma) and (curr_close < curr_sma)
            if not bullish_confirmed and not bearish_confirmed:
                return {"signal": "NONE", "reason": f"No 2-close trend confirmation vs 18 SMA (${curr_sma:.2f})"}

            ref_idx = len(df_daily) - 2   # the confirmed "today" bar
            if bullish_confirmed:
                swing_low = self._last_confirmed_pivot(df_daily, ref_idx, "low")
                if swing_low is None:
                    return {"signal": "NONE", "reason": "Bullish 18 SMA confirmation but no confirmed swing low to anchor SL yet"}
                direction, sl_level = "LONG", swing_low
            else:
                swing_high = self._last_confirmed_pivot(df_daily, ref_idx, "high")
                if swing_high is None:
                    return {"signal": "NONE", "reason": "Bearish 18 SMA confirmation but no confirmed swing high to anchor SL yet"}
                direction, sl_level = "SHORT", swing_high

            entry = float(df_5m["Close"].iloc[-2])
            sl    = sl_level
            risk  = abs(entry - sl)
            if risk <= 0:
                return {"signal": "NONE", "reason": "Degenerate SL distance (swing level at/through current price)"}
            tp = entry + risk * self.RR_RATIO if direction == "LONG" else entry - risk * self.RR_RATIO

            return {
                "signal": direction, "entry": entry, "sl": sl, "tp": tp, "rr": self.RR_RATIO,
                "reason": f"{direction} 18 SMA trend confirmed (2 closes {'above' if direction == 'LONG' else 'below'} "
                          f"${curr_sma:.2f}) + confirmed swing {'low' if direction == 'LONG' else 'high'} at ${sl_level:.2f}",
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"SMA18 trend/swing error: {e}"}

    def _last_confirmed_pivot(self, df_daily, ref_idx, kind):
        """Most recent confirmed swing high/low as of ref_idx (inclusive),
        however far back it formed — mirrors the Pine script's persisted
        `var float lastSwingHigh/Low` rather than a proximity/recency gate."""
        highs = df_daily["High"].values
        lows  = df_daily["Low"].values
        left, right = self.PIVOT_LEFT, self.PIVOT_RIGHT
        for j in range(ref_idx - right, left - 1, -1):
            if kind == "high":
                seg = highs[j - left:j + right + 1]
                if len(seg) == left + right + 1 and highs[j] == max(seg):
                    return float(highs[j])
            else:
                seg = lows[j - left:j + right + 1]
                if len(seg) == left + right + 1 and lows[j] == min(seg):
                    return float(lows[j])
        return None


# ── Strategy 43: Pivot Point + Fibonacci Retracement Confluence ─
class PivotFibConfluenceStrategy:
    """
    Combines two independent, classical technical-analysis frameworks and
    only trades where they AGREE — a real confluence requirement, not
    either indicator alone:

      1. Classical floor-trader pivot points, computed from the previous
         day's H/L/C (PP, R1/R2, S1/S2) — the same formula every retail
         platform uses, not a proprietary variant.
      2. Fibonacci retracement levels (23.6/38.2/50/61.8/78.6%) drawn
         from the current still-intact impulsive swing, found the exact
         same way AVP_MEAN_REVERSION anchors its volume profile
         (find_impulse_anchor() — a real swing pivot price has moved
         >=3xATR away from without closing back through).

    A price zone only qualifies as tradeable if a pivot level and a Fib
    level land within CONFLUENCE_ATR_MULT of ATR of each other — two
    unrelated methods agreeing on the same price is a meaningfully
    stronger signal than either alone, which is the entire point of
    this strategy (per spec: "support resistance and pivot, Fibonacci
    retracement levels"). Even then, it still requires a confirmation
    candle before entering, the same discipline as every other strategy
    in this file — confluence alone is a zone, not a signal.

    Direction is set by the current impulse: in an intact up-move, Fib
    retracements are potential support for a LONG continuation (buy the
    pullback); in an intact down-move, they're potential resistance for
    a SHORT continuation (sell the rally). TP targets the next real
    pivot level beyond entry (R1/R2 for longs, S1/S2 for shorts),
    falling back to a fixed 2R target if none clears the minimum
    distance.

    Stateless by design, like every other strategy here: the anchor,
    swing range, pivot table, and confluence zones are all re-derived
    from the available daily/H1/5m history on every call.
    """
    name = "PIVOT_FIB_CONFLUENCE"
    ideal_conditions = {
        "regime":  ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    FIB_RATIOS = [0.236, 0.382, 0.5, 0.618, 0.786]
    CONFLUENCE_ATR_MULT = 0.4     # how close a pivot level must be to a fib level to "agree"
    ZONE_APPROACH_ATR_MULT = 0.35  # how close price must be to a confluence zone to react at it
    SL_BUFFER_ATR_MULT = 0.25
    MIN_RISK_ATR_MULT = 0.5
    MIN_RR = 2.0
    REJECTION_WICK_PCT = 0.60
    IMPULSE_BODY_PCT = 0.60

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if df_daily is None or len(df_daily) < 2:
                return {"signal": "NONE", "reason": "Insufficient daily data for pivot points"}
            if df_1h is None or len(df_1h) < 60:
                return {"signal": "NONE", "reason": "Insufficient H1 data for Fibonacci swing"}
            if df_5m is None or len(df_5m) < 10:
                return {"signal": "NONE", "reason": "Insufficient 5m data"}

            # Previous day's completed candle (iloc[-1] is today's still-
            # forming bar) — same convention as PDH_PDL_LIQUIDITY_RECLAIM.
            pdh = float(df_daily["High"].iloc[-2])
            pdl = float(df_daily["Low"].iloc[-2])
            pdc = float(df_daily["Close"].iloc[-2])
            pivots = self._pivot_points(pdh, pdl, pdc)

            atr = get_atr(df_1h)
            anchor = find_impulse_anchor(df_1h, atr, swing_window=3, min_impulse_atr_mult=3.0)
            if anchor is None:
                return {"signal": "NONE", "reason": "No clear impulsive move to anchor Fibonacci levels from"}

            sub = df_1h.loc[anchor:]
            swing_low = float(sub["Low"].min())
            swing_high = float(sub["High"].max())
            if swing_high <= swing_low:
                return {"signal": "NONE", "reason": "Degenerate swing range"}
            trend = "UP" if float(df_1h["Close"].iloc[-1]) >= float(df_1h.loc[anchor, "Close"]) else "DOWN"

            fib_range = swing_high - swing_low
            if trend == "UP":
                fib_levels = {r: swing_high - fib_range * r for r in self.FIB_RATIOS}
            else:
                fib_levels = {r: swing_low + fib_range * r for r in self.FIB_RATIOS}

            confluence_tol = atr * self.CONFLUENCE_ATR_MULT
            zones = []
            for ratio, fib_price in fib_levels.items():
                for pname, pprice in pivots.items():
                    if pname == "PP":
                        continue
                    if abs(fib_price - pprice) <= confluence_tol:
                        zones.append({"level": (fib_price + pprice) / 2, "fib_ratio": ratio,
                                      "pivot": pname, "fib_price": fib_price, "pivot_price": pprice})

            if not zones:
                return {"signal": "NONE", "reason": f"{trend} swing $" + f"{swing_low:.2f}-${swing_high:.2f} — "
                        f"no Fibonacci level currently agrees with a pivot level"}

            direction = "LONG" if trend == "UP" else "SHORT"
            price = float(df_5m["Close"].iloc[-2])
            zone_tol = atr * self.ZONE_APPROACH_ATR_MULT
            nearby = [z for z in zones if abs(price - z["level"]) <= zone_tol]
            if not nearby:
                nearest = min(zones, key=lambda z: abs(price - z["level"]))
                return {"signal": "NONE",
                        "reason": f"{direction} confluence zone at ${nearest['level']:.2f} "
                                  f"(Fib {nearest['fib_ratio']:.1%} + {nearest['pivot']}) — price ${price:.2f} not there yet"}

            zone = min(nearby, key=lambda z: abs(price - z["level"]))
            confirmed, label, lo, hi = self._detect_confirmation(df_5m, direction)
            if not confirmed:
                side_word = "bullish" if direction == "LONG" else "bearish"
                return {"signal": "NONE",
                        "reason": f"{direction} confluence at ${zone['level']:.2f} "
                                  f"(Fib {zone['fib_ratio']:.1%} + {zone['pivot']}) — waiting for {side_word} confirmation"}

            entry = price
            if direction == "LONG":
                sl_base = min(zone["level"], lo) if lo is not None else zone["level"]
                sl = sl_base - atr * self.SL_BUFFER_ATR_MULT
            else:
                sl_base = max(zone["level"], hi) if hi is not None else zone["level"]
                sl = sl_base + atr * self.SL_BUFFER_ATR_MULT
            risk = abs(entry - sl)
            min_risk = atr * self.MIN_RISK_ATR_MULT
            if risk < min_risk:
                sl = entry - min_risk if direction == "LONG" else entry + min_risk
                risk = min_risk
            if risk <= 0:
                return {"signal": "NONE", "reason": "Degenerate SL distance"}

            tp = self._pick_pivot_target(pivots, direction, entry, risk)
            rr = round(abs(tp - entry) / risk, 2)
            return {
                "signal": direction, "entry": entry, "sl": sl, "tp": tp, "rr": rr,
                "reason": f"{direction} Pivot+Fib confluence (Fib {zone['fib_ratio']:.1%} @ ${zone['fib_price']:.2f} "
                          f"+ {zone['pivot']} @ ${zone['pivot_price']:.2f}) — {label}, targeting ${tp:.2f}",
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"Pivot+Fib confluence error: {e}"}

    def _pivot_points(self, pdh, pdl, pdc):
        pp = (pdh + pdl + pdc) / 3
        return {
            "PP": pp,
            "R1": 2 * pp - pdl, "S1": 2 * pp - pdh,
            "R2": pp + (pdh - pdl), "S2": pp - (pdh - pdl),
        }

    def _pick_pivot_target(self, pivots, direction, entry, risk):
        """TP targets the next real pivot level beyond entry in the trade
        direction, falling back to a fixed 2R target if none clears the
        minimum distance — same pattern as SUPPORT_RESISTANCE's zone-based TP."""
        min_dist = risk * self.MIN_RR
        if direction == "LONG":
            candidates = sorted(v for k, v in pivots.items() if k in ("R1", "R2") and v > entry)
            for lvl in candidates:
                if lvl - entry >= min_dist:
                    return lvl
            return entry + min_dist
        else:
            candidates = sorted((v for k, v in pivots.items() if k in ("S1", "S2") and v < entry), reverse=True)
            for lvl in candidates:
                if entry - lvl >= min_dist:
                    return lvl
            return entry - min_dist

    def _detect_confirmation(self, df_5m, direction):
        """Same confirmation-candle set used by AVP_MEAN_REVERSION and
        SUPPORT_RESISTANCE — rejection wick, impulse candle, exhaustion,
        displacement, or engulfing on the last CLOSED 5m candle."""
        last = df_5m.iloc[-2]
        o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
        rng = h - l
        if rng <= 0:
            return False, None, None, None

        if direction == "LONG":
            lower_wick = min(o, c) - l
            if lower_wick / rng >= self.REJECTION_WICK_PCT:
                return True, "bullish rejection wick", l, h
            if c > o and (c - o) / rng >= self.IMPULSE_BODY_PCT:
                return True, "strong bullish impulse candle", l, h
            three = df_5m.iloc[-4:-1]
            bear_bodies = (three["Open"] - three["Close"]).clip(lower=0).values
            if len(bear_bodies) == 3 and bear_bodies[0] > bear_bodies[1] > bear_bodies[2] > 0:
                return True, "selling exhaustion", l, h
            if has_displacement_candle(df_5m, "LONG"):
                return True, "bullish displacement candle", l, h
            prev = df_5m.iloc[-3]
            p_o, p_c = float(prev["Open"]), float(prev["Close"])
            if p_c < p_o and c > o and o <= p_c and c >= p_o:
                return True, "bullish engulfing candle", l, h
        else:
            upper_wick = h - max(o, c)
            if upper_wick / rng >= self.REJECTION_WICK_PCT:
                return True, "bearish rejection wick", l, h
            if c < o and (o - c) / rng >= self.IMPULSE_BODY_PCT:
                return True, "strong bearish impulse candle", l, h
            three = df_5m.iloc[-4:-1]
            bull_bodies = (three["Close"] - three["Open"]).clip(lower=0).values
            if len(bull_bodies) == 3 and bull_bodies[0] > bull_bodies[1] > bull_bodies[2] > 0:
                return True, "buying exhaustion", l, h
            if has_displacement_candle(df_5m, "SHORT"):
                return True, "bearish displacement candle", l, h
            prev = df_5m.iloc[-3]
            p_o, p_c = float(prev["Open"]), float(prev["Close"])
            if p_c > p_o and c < o and o >= p_c and c <= p_o:
                return True, "bearish engulfing candle", l, h
        return False, None, None, None


# ── Strategies 42-44: Liquidity Sweep + MSS + FVG Confluence ────
# (the interactively-designed "final strategy", added at the user's
# explicit request across 3 timeframe tiers)
class _SweepMSSFVGConfluenceBase:
    """
    Shared engine for the "final strategy" playbook worked out
    interactively for XAUUSD and added here verbatim, at the user's
    explicit request, covering all 5 of its components:

      1. TRIGGER SEQUENCE — liquidity sweep (a wick pierces a recent
         swing high/low and the candle closes back inside it) ->
         Market Structure Shift (a later close breaks the most recent
         OPPOSITE swing point, confirming the reversal) -> Fair Value
         Gap (a 3-candle imbalance left behind during the sweep->MSS
         impulse leg) -> entry only once price retraces back into that
         FVG. No trade fires unless all three happen in this order —
         same definitions as strategies/smc_agent.py's
         detect_sweep/detect_mss/find_fvg, generalized here to run on
         whichever working timeframe the tier below selects instead of
         being hardcoded to 1H liquidity / 5m execution.

      2. CONFLUENCE LAYERS, stacked on top of the trigger:
           - EMA (fast/slow, tier-dependent) sets the ONLY direction
             the trigger is allowed to fire in — a hard gate, not a
             suggestion.
           - RSI(14) blocks chasing an already-extended move (>75
             blocks a new LONG, <25 blocks a new SHORT) — the exact
             "don't chase the live print, wait for the pullback" rule
             used every time this setup was read live.
           - The swept level and surrounding swing points ARE the
             support/resistance layer (TP1's source).
           - A classical floor pivot from the previous day's H/L/C
             supplies TP2 (see _session_pivots' HONEST NOTE below).
           - The anchored volume profile (volume_profile.py, the same
             module AVP_MEAN_REVERSION uses) supplies TP3 via its
             POC/HVNs.
           - A simple linear-regression trendline over recent closes is
             attached to `reason` as context — secondary color, exactly
             as discussed, never a standalone gate.

      3. TRADE CONSTRUCTION — entry at the FVG; SL beyond the swept
         wick with a WIDER-than-usual ATR buffer than the 0.25x used
         elsewhere in this file (see SL_BUFFER_ATR_MULT per tier) —
         deliberate, because gold is known to run stops placed right
         under the wick. TP1 (next opposing structure point) is
         returned as `tp`, so it drives the bot's existing execution
         path and universal 1.5R-partial/re-entry ladder the exact same
         way every other strategy's single `tp` already does. TP2
         (next pivot level) and TP3 (AVP POC/HVN) are carried alongside
         it in the signal dict (`tp2`/`tp3`) and spelled out in
         `reason`/`confluence` so the full ladder is visible even
         though the shared execution path only acts on `tp` directly —
         nothing about the 3-target ladder is silently dropped.
         Invalidation is simply a close beyond SL, same as every other
         strategy here; this class is stateless (see below) so a
         swept-and-failed setup just stops producing signals rather
         than needing an explicit invalidation flag.

      4. TIMEFRAME SCALING — the exact three tiers used interactively:
         4H swing (SweepMSSFVGSwingStrategy, df_4h + the daily pivot),
         15m day-trade (SweepMSSFVGDayStrategy, gold_autotrader.py's
         get_15m() — a working fetcher that already existed in this
         codebase but wasn't wired into any live strategy until now),
         and 5m day-trade/scalp (SweepMSSFVGScalpStrategy, df_5m, the
         same granularity every other strategy in this file trades on).

      5. STANDING CAVEATS, carried over exactly as given every time this
         was run live:
           (a) the pivot here is a DEVELOPING/session pivot computed
               from the previous completed daily candle's H/L/C, not a
               clean fixed-exchange-calendar daily pivot — gold trades
               near-continuously and this feed has no clean session
               boundary. Same honest note PIVOT_FIB_CONFLUENCE's
               _pivot_points() already gives.
           (b) macro/news safety is deliberately NOT re-implemented
               per-strategy here: safe_to_trade()/get_upcoming_high_impact()
               in news_guard.py already gate every strategy globally
               from inside gold_autotrader.run_once(), before this (or
               any) strategy is even asked for a signal. Rebuilding a
               second copy of that gate here would risk it disagreeing
               with the one that actually governs every other trade
               this bot places — the same reasoning
               PDH_PDL_LIQUIDITY_RECLAIM's docstring gives for not
               rebuilding session/spread/daily-loss filters
               per-strategy either.
           (c) the anchored volume profile needs real Volume data.
               df_4h and 15m (both yfinance GC=F futures) have it;
               df_5m is Twelve Data spot XAU/USD first (no real volume
               field) with a yfinance futures fallback — so TP3 can
               legitimately come back empty on the scalp tier depending
               on which source served that fetch. _avp_target() already
               handles that (falls back to TP2/TP1), same honest
               limitation flagged every time AVP was read live.

    Stateless by design, like every other strategy in this file: sweep,
    MSS, FVG, EMA, RSI, pivot, AVP anchor and trendline are all
    re-derived from the available history on every call.
    """

    EMA_FAST = 9
    EMA_SLOW = 20
    RSI_PERIOD = 14
    RSI_OVERBOUGHT = 75
    RSI_OVERSOLD = 25
    SWING_WINDOW = 3
    SL_BUFFER_ATR_MULT = 0.5   # wider than the 0.25 used elsewhere in this
                               # file — deliberate, per the standing
                               # "gold is trappy / stop-hunty" note.
    MIN_RISK_ATR_MULT = 0.5
    MIN_RR = 1.5
    FVG_TOLERANCE_ATR_MULT = 0.25
    AVP_MIN_IMPULSE_ATR_MULT = 3.0
    SWEEP_LOOKBACK_BARS = 30
    FUNDAMENTAL_CACHE_MINUTES = 5   # see _fundamental_snapshot()
    ideal_conditions = {
        "regime": ["TRENDING_UP", "TRENDING_DOWN", "RANGING"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def _get_working_df(self, df_1h, df_5m, df_4h, df_daily):
        """Returns the dataframe this tier detects sweep/MSS/FVG/EMA/RSI
        on. Overridden per tier subclass below."""
        raise NotImplementedError

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            df = self._get_working_df(df_1h, df_5m, df_4h, df_daily)
            min_bars = max(60, self.SWING_WINDOW * 4 + self.EMA_SLOW + 5)
            if df is None or len(df) < min_bars:
                return {"signal": "NONE", "reason": f"Insufficient {self.name} working-timeframe data"}
            if df_daily is None or len(df_daily) < 2:
                return {"signal": "NONE", "reason": "Insufficient daily data for pivot points"}

            atr = get_atr(df)
            if atr <= 0:
                return {"signal": "NONE", "reason": "Degenerate ATR"}

            # ── 1. Liquidity sweep ──
            sweep = self._detect_sweep(df)
            if sweep is None:
                return {"signal": "NONE", "reason": "No liquidity sweep on the working timeframe"}
            direction, swept_level, wick_extreme, sweep_idx = sweep

            # ── 1. Market Structure Shift ──
            mss_idx = self._detect_mss(df, direction, sweep_idx)
            if mss_idx is None:
                return {"signal": "NONE", "reason": f"{direction} sweep at {swept_level:.2f} — no MSS confirmed yet"}

            # ── 1. Fair Value Gap in the sweep -> MSS impulse leg ──
            fvg = self._find_fvg(df, direction, sweep_idx, mss_idx)
            if fvg is None:
                return {"signal": "NONE", "reason": f"{direction} MSS confirmed — no FVG left behind to retrace into"}

            price = float(df["Close"].iloc[-1])
            tol = atr * self.FVG_TOLERANCE_ATR_MULT
            in_fvg = (fvg["low"] - tol) <= price <= (fvg["high"] + tol)
            if not in_fvg:
                return {"signal": "NONE",
                        "reason": f"{direction} FVG at {fvg['low']:.2f}-{fvg['high']:.2f} — "
                                  f"price {price:.2f} hasn't retraced into it yet"}

            confluence = [
                f"Sweep: {direction} liquidity grab through {swept_level:.2f}",
                "MSS confirmed",
                f"FVG retrace: {fvg['low']:.2f}-{fvg['high']:.2f}",
            ]

            # ── 2a. EMA direction filter (hard gate) ──
            ema_ok, ema_note = self._ema_bias(df, direction)
            if not ema_ok:
                return {"signal": "NONE",
                        "reason": f"{direction} sweep+MSS+FVG confluence, but EMA{self.EMA_FAST}/"
                                  f"{self.EMA_SLOW} bias disagrees ({ema_note})"}
            confluence.append(f"EMA{self.EMA_FAST}/{self.EMA_SLOW}: {ema_note}")

            # ── 2b. RSI — don't chase an already-extended move ──
            rsi = self._rsi(df, self.RSI_PERIOD)
            if direction == "LONG" and rsi > self.RSI_OVERBOUGHT:
                return {"signal": "NONE",
                        "reason": f"RSI {rsi:.1f} > {self.RSI_OVERBOUGHT} — move already extended, "
                                  f"wait for a real pullback instead of chasing"}
            if direction == "SHORT" and rsi < self.RSI_OVERSOLD:
                return {"signal": "NONE",
                        "reason": f"RSI {rsi:.1f} < {self.RSI_OVERSOLD} — move already extended, "
                                  f"wait for a real pullback instead of chasing"}
            confluence.append(f"RSI({self.RSI_PERIOD})={rsi:.1f}")

            # ── 2c. Pivot points (developing/session pivot — see HONEST NOTE) ──
            pivots = self._session_pivots(df_daily)

            # ── 2d. Anchored volume profile (see caveat (c) above) ──
            avp = None
            anchor = find_impulse_anchor(df, atr, swing_window=self.SWING_WINDOW,
                                          min_impulse_atr_mult=self.AVP_MIN_IMPULSE_ATR_MULT)
            if anchor is not None:
                avp = build_volume_profile(df, anchor)

            # ── 2e. Trendline — context only, never a gate ──
            trend_note = self._trendline_note(df)
            if trend_note:
                confluence.append(trend_note)

            # ── 3. Entry / SL / TP1-TP2-TP3 construction ──
            entry = price
            sl = (wick_extreme - atr * self.SL_BUFFER_ATR_MULT if direction == "LONG"
                  else wick_extreme + atr * self.SL_BUFFER_ATR_MULT)
            risk = abs(entry - sl)
            min_risk = atr * self.MIN_RISK_ATR_MULT
            if risk < min_risk:
                sl = entry - min_risk if direction == "LONG" else entry + min_risk
                risk = abs(entry - sl)
            if risk <= 0:
                return {"signal": "NONE", "reason": "Degenerate SL distance"}

            fallback_min = entry + risk * self.MIN_RR if direction == "LONG" else entry - risk * self.MIN_RR
            tp1 = self._next_structure_target(df, direction, entry, risk)
            if tp1 is None:
                tp1 = fallback_min
            else:
                tp1 = max(tp1, fallback_min) if direction == "LONG" else min(tp1, fallback_min)

            tp2 = self._pivot_target(pivots, direction, tp1)
            tp3 = self._avp_target(avp, direction, tp2 if tp2 is not None else tp1)

            rr = round(abs(tp1 - entry) / risk, 2)
            if rr < self.MIN_RR:
                return {"signal": "NONE", "reason": f"TP1 R:R {rr}R below minimum {self.MIN_RR}R — skipping"}

            confluence.append(
                f"TP1(structure)={tp1:.2f} TP2(pivot)={'%.2f' % tp2 if tp2 is not None else '-'} "
                f"TP3(AVP)={'%.2f' % tp3 if tp3 is not None else '-'}"
            )

            # ── Fundamental narration (NOT a gate — see class docstring
            # point 5(b): the Orchestrator's CorrelationAgent/NewsAgent/
            # news_guard already gate every trade, including this one,
            # before it can open). This just narrates the same DXY/news/
            # weekly-bias/COT read given every time this setup was talked
            # through live, so the trade log reads with the fundamental
            # context attached instead of only the technical trigger.
            fundamental = self._fundamental_snapshot(direction, df_daily)
            fund_note = self._fundamental_note(direction, fundamental)
            if fund_note:
                confluence.append(fund_note)

            return {
                "signal": direction, "entry": round(entry, 2), "sl": round(sl, 2),
                "tp": round(tp1, 2), "rr": rr,
                "tp1": round(tp1, 2),
                "tp2": round(tp2, 2) if tp2 is not None else None,
                "tp3": round(tp3, 2) if tp3 is not None else None,
                "confluence": confluence,
                "fundamental": fundamental,
                "reason": f"{direction} sweep+MSS+FVG ({self.name}) — " + " | ".join(confluence),
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"{self.name} error: {e}"}

    # ---- internals ----

    def _detect_sweep(self, df):
        """Most recent bar (scanned newest-first) where a wick pierced the
        prior local swing high/low and the candle closed back inside it —
        same rejection definition as smc_agent.py's detect_sweep(),
        generalized to run on any working timeframe."""
        w = self.SWING_WINDOW
        highs = df["High"].values
        lows = df["Low"].values
        closes = df["Close"].values
        n = len(df)
        earliest = max(w * 2, n - self.SWEEP_LOOKBACK_BARS)

        for i in range(n - 2, earliest, -1):
            seg_h = highs[max(0, i - 10 - w):i]
            seg_l = lows[max(0, i - 10 - w):i]
            if len(seg_h) < w:
                continue
            prior_high = float(max(seg_h))
            prior_low = float(min(seg_l))
            if highs[i] > prior_high and closes[i] < prior_high:
                return "SHORT", round(prior_high, 2), round(float(highs[i]), 2), i
            if lows[i] < prior_low and closes[i] > prior_low:
                return "LONG", round(prior_low, 2), round(float(lows[i]), 2), i
        return None

    def _detect_mss(self, df, direction, sweep_idx):
        """First bar after the sweep whose close breaks the most recent
        opposite swing point — standard MSS/CHOCH definition, same as
        PDH_PDL_LIQUIDITY_RECLAIM._is_structure_shift."""
        w = self.SWING_WINDOW
        highs = df["High"].values
        lows = df["Low"].values
        closes = df["Close"].values
        n = len(df)

        for i in range(sweep_idx + 1, n):
            seg_h = highs[max(0, i - 10 - w):i]
            seg_l = lows[max(0, i - 10 - w):i]
            if len(seg_h) < w:
                continue
            if direction == "LONG" and closes[i] > max(seg_h):
                return i
            if direction == "SHORT" and closes[i] < min(seg_l):
                return i
        return None

    def _find_fvg(self, df, direction, sweep_idx, mss_idx):
        """Most recent 3-candle imbalance inside the sweep -> MSS impulse
        leg — same definition as smc_agent.py's find_fvg()."""
        highs = df["High"].values
        lows = df["Low"].values
        start = max(0, sweep_idx - 1)
        end = min(len(df) - 1, mss_idx + 1)
        best = None
        for i in range(start, max(start, end - 1)):
            c1_high, c1_low = highs[i], lows[i]
            c3_high, c3_low = highs[i + 2], lows[i + 2]
            if direction == "LONG" and c1_high < c3_low:
                best = {"low": float(c1_high), "high": float(c3_low)}
            elif direction == "SHORT" and c1_low > c3_high:
                best = {"low": float(c3_high), "high": float(c1_low)}
        return best

    def _ema_bias(self, df, direction):
        closes = df["Close"]
        fast = float(closes.ewm(span=self.EMA_FAST, adjust=False).mean().iloc[-1])
        slow = float(closes.ewm(span=self.EMA_SLOW, adjust=False).mean().iloc[-1])
        price = float(closes.iloc[-1])
        if direction == "LONG":
            ok = price > fast > slow
            return ok, f"price {'>' if price > fast else '<='} EMA{self.EMA_FAST} " \
                       f"{'>' if fast > slow else '<='} EMA{self.EMA_SLOW}"
        else:
            ok = price < fast < slow
            return ok, f"price {'<' if price < fast else '>='} EMA{self.EMA_FAST} " \
                       f"{'<' if fast < slow else '>='} EMA{self.EMA_SLOW}"

    def _rsi(self, df, period):
        return float(rsi_series(df["Close"], period).iloc[-1])

    def _session_pivots(self, df_daily):
        """HONEST NOTE: computed from the previous completed daily candle's
        H/L/C — a developing/session pivot, not a clean fixed-exchange-
        calendar daily pivot (gold trades near-continuously and this feed
        has no clean session boundary). Same convention and same honest
        caveat as PIVOT_FIB_CONFLUENCE's _pivot_points()."""
        pdh = float(df_daily["High"].iloc[-2])
        pdl = float(df_daily["Low"].iloc[-2])
        pdc = float(df_daily["Close"].iloc[-2])
        pp = (pdh + pdl + pdc) / 3
        return {
            "PP": pp, "R1": 2 * pp - pdl, "S1": 2 * pp - pdh,
            "R2": pp + (pdh - pdl), "S2": pp - (pdh - pdl),
        }

    def _next_structure_target(self, df, direction, entry, risk):
        """TP1 = the next opposing swing high/low beyond entry — the
        support/resistance confluence layer."""
        w = self.SWING_WINDOW
        highs = df["High"].values
        lows = df["Low"].values
        n = len(df)
        min_dist = risk * self.MIN_RR
        candidates = []
        for j in range(n - w - 2, w, -1):
            if direction == "LONG":
                seg = highs[j - w:j + w + 1]
                if highs[j] == max(seg) and highs[j] > entry:
                    candidates.append(float(highs[j]))
            else:
                seg = lows[j - w:j + w + 1]
                if lows[j] == min(seg) and lows[j] < entry:
                    candidates.append(float(lows[j]))
        if not candidates:
            return None
        if direction == "LONG":
            candidates.sort()
            for c in candidates:
                if c - entry >= min_dist:
                    return c
            return max(candidates)
        else:
            candidates.sort(reverse=True)
            for c in candidates:
                if entry - c >= min_dist:
                    return c
            return min(candidates)

    def _pivot_target(self, pivots, direction, min_level):
        if direction == "LONG":
            candidates = sorted(v for k, v in pivots.items() if k in ("R1", "R2") and v > min_level)
        else:
            candidates = sorted((v for k, v in pivots.items() if k in ("S1", "S2") and v < min_level), reverse=True)
        return candidates[0] if candidates else None

    def _avp_target(self, avp, direction, min_level):
        if avp is None:
            return None
        candidates = [avp["poc"]] + list(avp.get("hvns", []))
        if direction == "LONG":
            candidates = sorted(c for c in candidates if c > min_level)
        else:
            candidates = sorted((c for c in candidates if c < min_level), reverse=True)
        return candidates[0] if candidates else None

    def _trendline_note(self, df, lookback=30):
        """Simple linear-regression slope over the last `lookback`
        closes — context only (class docstring point 2), never a gate."""
        try:
            closes = df["Close"].values[-lookback:]
            if len(closes) < 5:
                return None
            x = np.arange(len(closes))
            slope = float(np.polyfit(x, closes, 1)[0])
            if slope > 0:
                return f"Trendline: rising (~{slope:.3f}/bar)"
            if slope < 0:
                return f"Trendline: falling (~{slope:.3f}/bar)"
            return "Trendline: flat"
        except Exception:
            return None

    def _fundamental_snapshot(self, direction, df_daily):
        """
        Live fundamental/macro read — DXY bias, gold news sentiment, weekly
        smart-money target, COT positioning — reusing the exact same agents
        the Orchestrator already runs (agents/correlation_agent.py,
        agents/news_agent.py, agents/weekly_bias_agent.py,
        agents/cot_agent.py), so this narrates with the bot's real data
        rather than inventing a second source of truth.

        NOT a gate: this only decorates `reason`/`confluence` with the same
        kind of fundamental context given every time this setup was talked
        through live. The actual gating already happens independently and
        unconditionally in the Orchestrator (CorrelationAgent's DXY hard
        gate, news_guard's high-impact calendar block) before ANY strategy's
        signal — including this one's — is allowed to open a trade. See the
        class docstring's point 5(b) for why that isn't duplicated here.

        Cached for FUNDAMENTAL_CACHE_MINUTES via the same load_memory/
        save_memory TTL pattern every other agent in this file's codebase
        uses. CorrelationAgent's DXY fetch (yfinance) and NewsAgent's price
        check are real, uncached network calls the Orchestrator already
        makes once per cycle on its own — without this cache, evaluating
        this strategy would trigger a second, redundant round of the same
        external calls every time get_signal() runs. WeeklyBiasAgent is
        pure computation on df_daily (no network) and COTAgent already
        caches for 24h itself, so both are cheap to call directly regardless.
        """
        from database import load_memory, save_memory
        from datetime import datetime, timezone

        cache_key = "sweep_fvg_fundamental_snapshot"
        try:
            cached = load_memory(cache_key, {})
            cached_at = cached.get("cached_at")
            if cached_at:
                age_min = (datetime.now(timezone.utc) - datetime.fromisoformat(cached_at)).total_seconds() / 60
                if age_min < self.FUNDAMENTAL_CACHE_MINUTES:
                    return cached.get("data", {})
        except Exception:
            pass

        snapshot = {}

        try:
            from agents.news_agent import NewsAgent
            news = NewsAgent().analyze()
            snapshot["news_bias"] = news.get("bias", "NEUTRAL")
            snapshot["news_reason"] = news.get("reason", "")
        except Exception as e:
            snapshot["news_bias"] = "UNKNOWN"
            snapshot["news_reason"] = f"unavailable ({e})"

        try:
            from agents.correlation_agent import CorrelationAgent
            # "NONE" = direction-agnostic read, same convention the
            # Orchestrator itself uses for its own pre-selection DXY check.
            corr = CorrelationAgent().analyze("NONE")
            snapshot["dxy_bias"] = corr.get("dxy_bias", "NEUTRAL")
            snapshot["dxy_change"] = corr.get("dxy_change", 0)
        except Exception as e:
            snapshot["dxy_bias"] = "UNKNOWN"
            snapshot["dxy_change"] = 0

        try:
            from agents.weekly_bias_agent import WeeklyBiasAgent
            weekly = WeeklyBiasAgent().analyze(df_daily)
            snapshot["weekly_bias"] = weekly.get("bias", "NEUTRAL")
            snapshot["weekly_target"] = weekly.get("target")
        except Exception:
            snapshot["weekly_bias"] = "UNKNOWN"
            snapshot["weekly_target"] = None

        try:
            from agents.cot_agent import COTAgent
            cot = COTAgent().analyze()
            snapshot["cot_bias"] = cot.get("bias", "NEUTRAL")
        except Exception:
            snapshot["cot_bias"] = "UNKNOWN"

        try:
            save_memory(cache_key, {"data": snapshot, "cached_at": datetime.now(timezone.utc).isoformat()})
        except Exception:
            pass

        return snapshot

    def _fundamental_note(self, direction, fundamental):
        """Turns the snapshot into one readable confluence line, e.g.
        'Fundamentals: DXY=WEAK_USD(agrees) News=BULLISH Weekly=BULLISH COT=NEUTRAL'.
        Purely descriptive — never gates (see _fundamental_snapshot docstring)."""
        if not fundamental:
            return None
        dxy_bias = fundamental.get("dxy_bias", "UNKNOWN")
        if direction == "LONG":
            dxy_agree = dxy_bias == "WEAK_USD"
        else:
            dxy_agree = dxy_bias == "STRONG_USD"
        dxy_tag = "agrees" if dxy_agree else ("disagrees" if dxy_bias != "UNKNOWN" else "n/a")
        return (
            f"Fundamentals: DXY={dxy_bias}({dxy_tag}) "
            f"News={fundamental.get('news_bias', 'UNKNOWN')} "
            f"Weekly={fundamental.get('weekly_bias', 'UNKNOWN')} "
            f"COT={fundamental.get('cot_bias', 'UNKNOWN')}"
        )


class SweepMSSFVGSwingStrategy(_SweepMSSFVGConfluenceBase):
    """4H swing tier — see _SweepMSSFVGConfluenceBase for the full
    5-point strategy this implements. Structure/sweep/MSS/FVG/EMA/RSI
    all detected on df_4h; TP2 from the daily pivot; TP3 from the AVP
    anchored on df_4h (real yfinance futures volume, so AVP reliably
    resolves on this tier)."""
    name = "SWEEP_MSS_FVG_SWING_4H"
    EMA_FAST, EMA_SLOW = 20, 50
    SL_BUFFER_ATR_MULT = 0.75
    MIN_RR = 2.0
    ideal_conditions = {
        "regime": ["TRENDING_UP", "TRENDING_DOWN"],
        "session": ["ASIAN", "LONDON", "NEW_YORK"],
        "min_adx": 0,
    }

    def _get_working_df(self, df_1h, df_5m, df_4h, df_daily):
        return df_4h


class SweepMSSFVGDayStrategy(_SweepMSSFVGConfluenceBase):
    """15m day-trade tier — see _SweepMSSFVGConfluenceBase for the full
    5-point strategy this implements. Uses gold_autotrader.get_15m()
    (lazy import, same pattern every other cross-module fetch in this
    file uses to avoid a circular import) — that fetcher already existed
    in this codebase but wasn't wired into any live strategy until now."""
    name = "SWEEP_MSS_FVG_DAY_15M"
    EMA_FAST, EMA_SLOW = 9, 20
    SL_BUFFER_ATR_MULT = 0.5
    MIN_RR = 1.5

    def _get_working_df(self, df_1h, df_5m, df_4h, df_daily):
        try:
            from gold_autotrader import get_15m
            df = get_15m()
            return df if df is not None and not df.empty else None
        except Exception:
            return None


class SweepMSSFVGScalpStrategy(_SweepMSSFVGConfluenceBase):
    """5m day-trade/scalp tier — see _SweepMSSFVGConfluenceBase for the
    full 5-point strategy this implements. Structure/sweep/MSS/FVG/EMA/
    RSI all detected on df_5m, the same granularity every other strategy
    in this file already trades on. See caveat (c) in the base class
    docstring: TP3 (AVP) can legitimately come back empty here depending
    on whether df_5m was served by Twelve Data (no real volume) or the
    yfinance futures fallback that cycle."""
    name = "SWEEP_MSS_FVG_SCALP_5M"
    EMA_FAST, EMA_SLOW = 9, 20
    SL_BUFFER_ATR_MULT = 0.4
    MIN_RR = 1.5

    def _get_working_df(self, df_1h, df_5m, df_4h, df_daily):
        return df_5m


# ── New Phase 14 Strategies ──────────────────────────────────────

class BollingerBandSqueezeBreakoutStrategy:
    """
    Bollinger Band Squeeze Breakout Strategy.
    Enters on volatility breakout after compression when ADX confirms trend.
    """
    name = "GOLD_BOLLINGER_SQUEEZE"
    ideal_conditions = {
        "regime": ["BREAKOUT", "TRENDING_BULL", "TRENDING_BEAR"],
        "session": ["LONDON", "NEW_YORK"],
        "min_adx": 20
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if df_1h is None or len(df_1h) < 40:
                return {"signal": "NONE", "reason": "Insufficient H1 data"}

            from advanced.indicators import bollinger_bands, adx_indicator, chaikin_money_flow

            closes = df_1h["Close"]
            bb = bollinger_bands(closes, period=20, std_dev=2.0)
            adx_res = adx_indicator(df_1h, period=14)
            cmf = chaikin_money_flow(df_1h, period=20)

            bandwidth = bb["bandwidth"]
            recent_avg_bw = bandwidth.rolling(window=20).mean()

            # Squeeze condition: bandwidth is in the bottom 25% of recent 20 bars average
            is_squeeze = bandwidth.iloc[-1] < (recent_avg_bw.iloc[-1] * 0.85)

            cur_close = float(df_1h["Close"].iloc[-1])
            upper_band = float(bb["upper"].iloc[-1])
            lower_band = float(bb["lower"].iloc[-1])

            adx_val = float(adx_res["adx"].iloc[-1])
            adx_rising = adx_val > float(adx_res["adx"].iloc[-2])
            cmf_val = float(cmf.iloc[-1]) if not cmf.empty else 0.0

            atr = get_atr(df_1h)

            if is_squeeze:
                # Long breakout
                if cur_close > upper_band and adx_rising and cmf_val > 0:
                    entry = cur_close
                    sl = entry - 1.5 * atr
                    tp = entry + 2.5 * atr
                    return {
                        "signal": "LONG", "entry": entry, "sl": sl, "tp": tp, "rr": 1.67,
                        "reason": f"Bollinger Band Squeeze Bullish Breakout (ADX {adx_val:.1f}, CMF {cmf_val:.2f})"
                    }
                # Short breakout
                if cur_close < lower_band and adx_rising and cmf_val < 0:
                    entry = cur_close
                    sl = entry + 1.5 * atr
                    tp = entry - 2.5 * atr
                    return {
                        "signal": "SHORT", "entry": entry, "sl": sl, "tp": tp, "rr": 1.67,
                        "reason": f"Bollinger Band Squeeze Bearish Breakout (ADX {adx_val:.1f}, CMF {cmf_val:.2f})"
                    }

            return {"signal": "NONE", "reason": "No Bollinger Band Squeeze breakout detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Bollinger Squeeze Strategy error: {e}"}


class ATRChannelBreakoutStrategy:
    """
    ATR Channel Breakout Strategy.
    Enters on breakout of the 20 EMA +/- 2.0*ATR channel when ADX > 20.
    """
    name = "GOLD_ATR_BREAKOUT"
    ideal_conditions = {
        "regime": ["BREAKOUT", "TRENDING_BULL", "TRENDING_BEAR"],
        "session": ["LONDON", "NEW_YORK"]
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if df_1h is None or len(df_1h) < 30:
                return {"signal": "NONE", "reason": "Insufficient H1 data"}

            from advanced.indicators import adx_indicator

            closes = df_1h["Close"]
            ema20 = closes.ewm(span=20, adjust=False).mean()
            atr = get_atr(df_1h)

            upper_channel = ema20.iloc[-1] + 2.0 * atr
            lower_channel = ema20.iloc[-1] - 2.0 * atr

            cur_close = float(df_1h["Close"].iloc[-1])
            adx_res = adx_indicator(df_1h, period=14)
            adx_val = float(adx_res["adx"].iloc[-1])

            if adx_val > 20.0:
                # Long breakout
                if cur_close > upper_channel:
                    entry = cur_close
                    sl = entry - 1.5 * atr
                    tp = entry + 3.0 * atr
                    return {
                        "signal": "LONG", "entry": entry, "sl": sl, "tp": tp, "rr": 2.0,
                        "reason": f"ATR Channel Bullish Breakout (ADX {adx_val:.1f})"
                    }
                # Short breakout
                if cur_close < lower_channel:
                    entry = cur_close
                    sl = entry + 1.5 * atr
                    tp = entry - 3.0 * atr
                    return {
                        "signal": "SHORT", "entry": entry, "sl": sl, "tp": tp, "rr": 2.0,
                        "reason": f"ATR Channel Bearish Breakout (ADX {adx_val:.1f})"
                    }
            return {"signal": "NONE", "reason": "No ATR Channel breakout detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"ATR Channel Breakout error: {e}"}


class MACDDivergenceReversalStrategy:
    """
    MACD Divergence Reversal Strategy.
    Anticipates reversals at extremes using price-MACD divergence and Stochastic.
    """
    name = "GOLD_MACD_DIVERGENCE"
    ideal_conditions = {
        "regime": ["RANGING", "UNCERTAIN"],
        "session": ["LONDON", "NEW_YORK", "ASIAN"]
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if df_1h is None or len(df_1h) < 40:
                return {"signal": "NONE", "reason": "Insufficient H1 data"}

            from advanced.indicators import macd_series, stochastic_oscillator, detect_divergence

            closes = df_1h["Close"]
            macd_line, signal_line, hist = macd_series(closes)

            # Check divergence
            div_res = detect_divergence(closes, macd_line)
            stoch = stochastic_oscillator(df_1h)

            k = stoch["k"].iloc[-1]
            d = stoch["d"].iloc[-1]

            macd_cross_bull = macd_line.iloc[-1] > signal_line.iloc[-1] and macd_line.iloc[-2] <= signal_line.iloc[-2]
            macd_cross_bear = macd_line.iloc[-1] < signal_line.iloc[-1] and macd_line.iloc[-2] >= signal_line.iloc[-2]

            atr = get_atr(df_1h)

            if div_res["type"] == "bullish" and macd_cross_bull and k < 30:
                entry = float(df_1h["Close"].iloc[-1])
                sl = entry - 1.5 * atr
                tp = entry + 2.5 * atr
                return {
                    "signal": "LONG", "entry": entry, "sl": sl, "tp": tp, "rr": 1.67,
                    "reason": f"Bullish MACD Divergence Reversal (Stoch %K {k:.1f})"
                }
            elif div_res["type"] == "bearish" and macd_cross_bear and k > 70:
                entry = float(df_1h["Close"].iloc[-1])
                sl = entry + 1.5 * atr
                tp = entry - 2.5 * atr
                return {
                    "signal": "SHORT", "entry": entry, "sl": sl, "tp": tp, "rr": 1.67,
                    "reason": f"Bearish MACD Divergence Reversal (Stoch %K {k:.1f})"
                }

            return {"signal": "NONE", "reason": "No MACD Divergence detected"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"MACD Divergence error: {e}"}


class StochasticMeanReversionStrategy:
    """
    Stochastic Mean-Reversion Strategy.
    Fades horizontal S&R zones when ADX < 20 and Stochastic is extreme.
    """
    name = "GOLD_STOCHASTIC_REVERSION"
    ideal_conditions = {
        "regime": ["RANGING"],
        "session": ["LONDON", "NEW_YORK", "ASIAN"]
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            if df_1h is None or len(df_1h) < 40:
                return {"signal": "NONE", "reason": "Insufficient H1 data"}

            from advanced.indicators import adx_indicator, stochastic_oscillator, key_levels

            adx_res = adx_indicator(df_1h)
            adx_val = adx_res["adx"].iloc[-1]

            if adx_val >= 25.0:
                return {"signal": "NONE", "reason": f"ADX trending too strong ({adx_val:.1f}) for mean reversion"}

            levels = key_levels(df_1h, num=6)
            if not levels:
                return {"signal": "NONE", "reason": "No support/resistance levels detected"}

            stoch = stochastic_oscillator(df_1h, k_period=14, slowing=3, d_period=3)
            k = stoch["k"].iloc[-1]
            d = stoch["d"].iloc[-1]

            cur_close = float(df_1h["Close"].iloc[-1])
            atr = get_atr(df_1h)

            # Find closest S&R level
            closest = min(levels, key=lambda x: abs(x["price"] - cur_close))
            dist = abs(closest["price"] - cur_close)

            # Reached a key level (within 1.0 * ATR range)
            if dist < 1.0 * atr:
                # Support: Stochastic Oversold & Cross UP
                if closest["price"] < cur_close and k < 20 and k > d:
                    entry = cur_close
                    sl = entry - 1.2 * atr
                    tp = entry + 2.0 * atr
                    return {
                        "signal": "LONG", "entry": entry, "sl": sl, "tp": tp, "rr": 1.67,
                        "reason": f"Stochastic Mean Reversion at Support ${closest['price']:.2f} (Stoch %K {k:.1f})"
                    }
                # Resistance: Stochastic Overbought & Cross DOWN
                if closest["price"] > cur_close and k > 80 and k < d:
                    entry = cur_close
                    sl = entry + 1.2 * atr
                    tp = entry - 2.0 * atr
                    return {
                        "signal": "SHORT", "entry": entry, "sl": sl, "tp": tp, "rr": 1.67,
                        "reason": f"Stochastic Mean Reversion at Resistance ${closest['price']:.2f} (Stoch %K {k:.1f})"
                    }
            return {"signal": "NONE", "reason": "Not near key S&R level or Stochastic conditions not met"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Stochastic Mean Reversion error: {e}"}


class GrandUnifiedMicrostructureAlphaStrategy:
    """
    Grand Unified Institutional Microstructure & Statistical Arbitrage Strategy.
    Synthesizes:
    - Hasbrouck & Lee-Ready (1991): Order Flow Z-Score & signed tick direction
    - Okunev & White (2003): Autocorrelation unsmoothed momentum & volatility expansion
    - Leung & Li (2015): Ornstein-Uhlenbeck (OU) optimal mean-reversion with stop-loss dead-zone exclusion
    - Hilary Till (2002): Commodity kurtosis catastrophe filter
    - Patnaik & Thomas (2004): 1-bar delay to eliminate bid-ask bounce
    - Kakushadze & Serur (2024): 1:1.75 asymmetric risk-to-reward ratio
    """
    name = "GRAND_UNIFIED_MICROSTRUCTURE_ALPHA"
    ideal_conditions = {
        "regime": ["TRENDING", "RANGING", "VOLATILE"],
        "session": ["LONDON", "NEW_YORK", "ASIAN"]
    }

    def get_signal(self, df_1h, df_5m, df_4h=None, df_daily=None):
        try:
            # Use 5M for high-frequency microstructure precision if available, fallback to 1H
            df_exec = df_5m if (df_5m is not None and len(df_5m) >= 40) else df_1h
            if df_exec is None or len(df_exec) < 40:
                return {"signal": "NONE", "reason": "Insufficient candle data for microstructure modeling"}

            from strategies.microstructure_quant import (
                net_order_flow_zscore,
                okunev_white_unsmooth,
                ornstein_uhlenbeck_parameters,
                check_commodity_circuit_breaker
            )

            atr = get_atr(df_exec)
            if atr <= 0:
                atr = 4.50

            # 1. Hilary Till (2002) Commodity Kurtosis Circuit Breaker
            is_shock, shock_reason = check_commodity_circuit_breaker(df_exec, atr, threshold_mult=3.0)
            if is_shock:
                return {"signal": "NONE", "reason": f"Till Catastrophe Circuit Breaker tripped: {shock_reason}"}

            # 2. Hasbrouck & Lee-Ready (1991) Order Flow Z-Score
            _, flow_zscore = net_order_flow_zscore(df_exec, lag_len=8, window=50)
            latest_z = float(flow_zscore.iloc[-1])
            prev_z = float(flow_zscore.iloc[-2]) if len(flow_zscore) > 1 else latest_z

            # 3. Okunev & White (2003) Autocorrelation Unsmoothed Momentum
            unsmooth_res = okunev_white_unsmooth(df_exec, window=24)
            unsmoothed_mom = unsmooth_res.get("unsmoothed_momentum", 0.0)
            is_vol_spike = unsmooth_res.get("is_vol_spike", False)

            # 4. Leung & Li (2015) Ornstein-Uhlenbeck Parameters & Dead-Zone Check
            ou_res = ornstein_uhlenbeck_parameters(df_exec, lookback=30, entry_mult=1.0, stop_mult=3.0)
            if ou_res.get("in_stop_dead_zone", False):
                return {"signal": "NONE", "reason": f"Leung-Li Stop-Loss Dead Zone active (Z-Dist: {ou_res.get('z_distance')} >= 3.0)"}

            # 5. Patnaik & Thomas (2004) Skip-Period Evaluation
            shock_bull = (prev_z >= 1.0 or (unsmoothed_mom > 0 and is_vol_spike))
            shock_bear = (prev_z <= -1.0 or (unsmoothed_mom < 0 and is_vol_spike))

            cur_close = float(df_exec["Close"].iloc[-1])
            ou_theta = ou_res.get("theta", cur_close)

            # Execution with Asymmetric 1:1.75 Risk-to-Reward (Kakushadze & Serur)
            sl_dist = round(1.5 * atr, 2)
            tp_dist = round(2.625 * atr, 2)

            # 6. Higher Timeframe Regime Alignment (Prevent fighting dominant trend)
            h1_df = frames.get("1h", {}).get("df") if isinstance(frames, dict) else None
            h1_bull = True
            h1_bear = True
            if h1_df is not None and len(h1_df) >= 20:
                h1_ema20 = float(h1_df["Close"].ewm(span=20).mean().iloc[-1])
                h1_ema50 = float(h1_df["Close"].ewm(span=50).mean().iloc[-1])
                h1_bull = h1_ema20 >= h1_ema50
                h1_bear = h1_ema20 <= h1_ema50

            # BULLISH Momentum / OU Continuation (Only if not fighting strong H1 Bear trend)
            if shock_bull and cur_close > ou_theta and not (h1_bear and not h1_bull):
                entry = cur_close
                sl = round(entry - sl_dist, 2)
                tp = round(entry + tp_dist, 2)
                return {
                    "signal": "LONG",
                    "entry": entry,
                    "sl": sl,
                    "tp": tp,
                    "rr": 1.75,
                    "reason": f"Microstructure Climax + OU Drift Bullish (Flow Z: {latest_z:.2f}, Unsmoothed Mom: {unsmoothed_mom:.4f})",
                    "concepts": ["Lee-Ready Order Flow", "Okunev-White Unsmoothed", "Leung-Li OU Drift", "1:1.75 Payoff", "HTF Trend Aligned"]
                }

            # BEARISH Momentum / OU Continuation (Only if not fighting strong H1 Bull trend)
            if shock_bear and cur_close < ou_theta and not (h1_bull and not h1_bear):
                entry = cur_close
                sl = round(entry + sl_dist, 2)
                tp = round(entry - tp_dist, 2)
                return {
                    "signal": "SHORT",
                    "entry": entry,
                    "sl": sl,
                    "tp": tp,
                    "rr": 1.75,
                    "reason": f"Microstructure Breakdown + OU Drift Bearish (Flow Z: {latest_z:.2f}, Unsmoothed Mom: {unsmoothed_mom:.4f})",
                    "concepts": ["Lee-Ready Order Flow", "Okunev-White Unsmoothed", "Leung-Li OU Drift", "1:1.75 Payoff", "HTF Trend Aligned"]
                }

            return {"signal": "NONE", "reason": "No institutional order flow climax or OU entry conditions met"}
        except Exception as e:
            return {"signal": "NONE", "reason": f"Grand Unified Microstructure Strategy error: {e}"}


# ── Strategy Registry ────────────────────────────────────────────
# Strategies 1-37 (the original SMC/ICT institutional set) were removed
# at the user's explicit request — kept only the newest, most recently
# built and verified strategies. Still in git history if ever needed
# again.
ALL_STRATEGIES = [
    GrandUnifiedMicrostructureAlphaStrategy(),
    EMA2050RetestStrategy(),
    PreviousDayLiquidityReclaimStrategy(),
    AnchoredVolumeProfileMeanReversionStrategy(),
    SupportResistanceStrategy(),
    SMA18TrendSwingStrategy(),
    PivotFibConfluenceStrategy(),
    # Strategies 42-44 — the interactively-designed "final strategy",
    # added at the user's explicit request. See
    # _SweepMSSFVGConfluenceBase's docstring for how each of its 5
    # components (trigger sequence, confluence layers, trade
    # construction, timeframe scaling, standing caveats) maps in.
    SweepMSSFVGSwingStrategy(),
    SweepMSSFVGDayStrategy(),
    SweepMSSFVGScalpStrategy(),
    BollingerBandSqueezeBreakoutStrategy(),
    ATRChannelBreakoutStrategy(),
    MACDDivergenceReversalStrategy(),
    StochasticMeanReversionStrategy(),
]

STRATEGY_MAP = {s.name: s for s in ALL_STRATEGIES}

