"""
Hourly Candle Engine
Triggers once per new H1 candle close and evaluates 10 confluence factors
before taking an ICT-style sweep -> MSS -> FVG -> retracement entry.
Self-evolving: tracks win rate per confluence agree-count and per exact
combination of agreeing factors, and adjusts the minimum confluence bar
(default 7 of 10) based on which counts actually win.
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
from datetime import datetime, timezone

from database import load_memory, save_memory
from news_guard import is_news_blackout
from strategies.strategy_library import (
    get_atr, is_session, market_is_active, check_htf_bias,
    has_confirmation_candle, has_displacement_candle,
)

STATE_KEY     = "hourly_engine_state"
EVOLUTION_KEY = "hourly_engine_evolution"

FACTOR_NAMES = [
    "HTF_TREND", "LIQUIDITY_SWEEP", "OPENING_RANGE_BREAKOUT", "MSS",
    "FVG_RETRACEMENT", "VOLUME_PROFILE", "VWAP", "VOLATILITY",
    "SESSION", "NEWS",
]


def _ema_bias(df) -> str:
    if df is None or len(df) < 20:
        return "NEUTRAL"
    closes = df["Close"].values
    ema20  = float(pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1])
    ema50  = float(pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1])
    price  = float(closes[-1])
    if price > ema20 > ema50:
        return "BULLISH"
    if price < ema20 < ema50:
        return "BEARISH"
    return "NEUTRAL"


def _swings(df, window: int = 3, lookback: int = 60) -> list:
    """Simple fractal swing-point detection, same style used by the S/R strategy."""
    found = []
    if df is None or len(df) < lookback:
        return found
    highs = df["High"].values[-lookback:]
    lows  = df["Low"].values[-lookback:]
    for i in range(window, len(highs) - window):
        seg_h = highs[i - window:i + window + 1]
        if highs[i] == max(seg_h):
            found.append({"idx": i, "price": float(highs[i]), "type": "HIGH"})
        seg_l = lows[i - window:i + window + 1]
        if lows[i] == min(seg_l):
            found.append({"idx": i, "price": float(lows[i]), "type": "LOW"})
    return found


def _find_fvgs(df, lookback: int = 30) -> list:
    """3-candle fair-value-gap detection (same pattern as MarketAgent._find_fvgs)."""
    fvgs = []
    if df is None or len(df) < lookback:
        return fvgs
    data = df.iloc[-lookback:]
    for i in range(len(data) - 2):
        c1 = data.iloc[i]
        c3 = data.iloc[i + 2]
        if float(c1["High"]) < float(c3["Low"]):
            fvgs.append({"type": "BULLISH", "high": float(c3["Low"]), "low": float(c1["High"])})
        elif float(c1["Low"]) > float(c3["High"]):
            fvgs.append({"type": "BEARISH", "high": float(c1["Low"]), "low": float(c3["High"])})
    return fvgs


class HourlyEngine:
    name = "HOURLY_ENGINE"

    def check_new_candle(self, df_1h) -> bool:
        """
        Returns True exactly once per newly-closed H1 bar. The main loop calls
        this every 5 minutes; comparing the last CLOSED bar's timestamp (index
        -2, since the last row is usually still forming) against what we saw
        last time is enough resolution to catch every hourly boundary without
        a dedicated hourly scheduler.
        """
        try:
            if df_1h is None or len(df_1h) < 2:
                return False
            latest_closed = str(df_1h.index[-2])
            state = load_memory(STATE_KEY, {"last_processed": None})
            if state.get("last_processed") == latest_closed:
                return False
            state["last_processed"] = latest_closed
            save_memory(STATE_KEY, state)
            return True
        except Exception as e:
            print(f"  [HourlyEngine] check_new_candle error: {e}")
            return False

    # ── 10 confluence factors ────────────────────────────────────

    def _factor_htf_trend(self, df_4h, df_daily):
        bias_4h = _ema_bias(df_4h)
        bias_d  = _ema_bias(df_daily)
        if bias_4h == bias_d and bias_4h != "NEUTRAL":
            return True, bias_4h, f"4H/D1 aligned {bias_4h}"
        return False, "NEUTRAL", f"4H={bias_4h} D1={bias_d} not aligned"

    def _factor_liquidity_sweep(self, df_1h, direction):
        """Previous H1 candle wicks beyond the one before it and closes back
        inside, matching direction. Returns (agree, swept_level, detail)."""
        if df_1h is None or len(df_1h) < 4:
            return False, None, "Insufficient H1 data"
        prior  = df_1h.iloc[-3]   # candle before the one being swept
        swept  = df_1h.iloc[-2]   # last CLOSED H1 candle
        p_high, p_low = float(prior["High"]), float(prior["Low"])
        s_high, s_low = float(swept["High"]), float(swept["Low"])
        s_close       = float(swept["Close"])
        if direction == "LONG" and s_low < p_low and s_close > p_low:
            return True, p_low, f"Swept sell-side liquidity below {p_low:.2f}"
        if direction == "SHORT" and s_high > p_high and s_close < p_high:
            return True, p_high, f"Swept buy-side liquidity above {p_high:.2f}"
        return False, None, "No liquidity sweep of previous H1 level"

    def _factor_orb(self, df_5m, direction):
        """First 5 minutes of the current (forming) H1 hour vs. breakout."""
        if df_5m is None or len(df_5m) < 13:
            return False, "Insufficient 5m data"
        current_hour = df_5m.index[-1].floor("h")
        hour_bars = df_5m[df_5m.index >= current_hour]
        if len(hour_bars) < 1:
            return False, "No bars yet in current hour"
        opening = hour_bars.iloc[0]
        o_high, o_low = float(opening["High"]), float(opening["Low"])
        price = float(df_5m["Close"].iloc[-1])
        if direction == "LONG" and price > o_high:
            return True, f"Broke opening range high {o_high:.2f}"
        if direction == "SHORT" and price < o_low:
            return True, f"Broke opening range low {o_low:.2f}"
        return False, f"Inside opening range [{o_low:.2f}, {o_high:.2f}]"

    def _factor_mss(self, df_1h, direction):
        """Market Structure Shift: after the sweep, price breaks the most
        recent opposing swing point."""
        swings = _swings(df_1h, window=2, lookback=40)
        if not swings:
            return False, "No swing points found"
        price = float(df_1h["Close"].iloc[-2])
        if direction == "LONG":
            opposing_highs = [s for s in swings if s["type"] == "HIGH"]
            if not opposing_highs:
                return False, "No prior swing high to break"
            last_high = opposing_highs[-1]["price"]
            if price > last_high:
                return True, f"Bullish MSS — broke swing high {last_high:.2f}"
            return False, f"Price has not broken swing high {last_high:.2f}"
        else:
            opposing_lows = [s for s in swings if s["type"] == "LOW"]
            if not opposing_lows:
                return False, "No prior swing low to break"
            last_low = opposing_lows[-1]["price"]
            if price < last_low:
                return True, f"Bearish MSS — broke swing low {last_low:.2f}"
            return False, f"Price has not broken swing low {last_low:.2f}"

    def _factor_fvg_retracement(self, df_5m, direction):
        fvgs = _find_fvgs(df_5m, lookback=30)
        if not fvgs:
            return False, None, "No FVG formed"
        wanted = "BULLISH" if direction == "LONG" else "BEARISH"
        matching = [g for g in fvgs if g["type"] == wanted]
        if not matching:
            return False, None, f"No {wanted} FVG formed"
        price = float(df_5m["Close"].iloc[-1])
        # Check most-recent-first for the gap price has actually retraced into
        for gap in reversed(matching):
            if gap["low"] <= price <= gap["high"]:
                return True, gap, f"Price retraced into {wanted} FVG [{gap['low']:.2f}, {gap['high']:.2f}]"
        latest = matching[-1]
        return False, latest, f"Price not yet in {wanted} FVG [{latest['low']:.2f}, {latest['high']:.2f}]"

    def _factor_volume_profile(self, df_5m, direction):
        if df_5m is None or "Volume" not in df_5m.columns or len(df_5m) < 50:
            return False, "Insufficient volume data"
        closes = df_5m["Close"].values[-50:]
        vols   = df_5m["Volume"].values[-50:]
        atr    = get_atr(df_5m)
        if atr == 0:
            return False, "Zero ATR"
        bucket_size = atr * 0.5
        buckets = {}
        for c, v in zip(closes, vols):
            b = round(c / bucket_size) * bucket_size
            buckets[b] = buckets.get(b, 0) + v
        poc = max(buckets, key=buckets.get)
        total_vol = sum(buckets.values())
        # Value area: expand outward from POC until ~70% of volume captured
        sorted_b = sorted(buckets.keys(), key=lambda b: abs(b - poc))
        captured, va_levels = 0.0, []
        for b in sorted_b:
            captured += buckets[b]
            va_levels.append(b)
            if captured >= total_vol * 0.70:
                break
        vah, val = max(va_levels), min(va_levels)
        price = float(closes[-1])
        if direction == "LONG" and price <= val + bucket_size:
            return True, f"Rotating off VAL {val:.2f} (POC {poc:.2f})"
        if direction == "SHORT" and price >= vah - bucket_size:
            return True, f"Rotating off VAH {vah:.2f} (POC {poc:.2f})"
        return False, f"Price mid-range (VAL {val:.2f} / POC {poc:.2f} / VAH {vah:.2f})"

    def _factor_vwap(self, df_5m, direction):
        if df_5m is None or "Volume" not in df_5m.columns or len(df_5m) < 30:
            return False, "Insufficient data for VWAP"
        recent = df_5m.iloc[-30:]
        typical = (recent["High"] + recent["Low"] + recent["Close"]) / 3.0
        cum_vol = recent["Volume"].cumsum()
        cum_pv  = (typical * recent["Volume"]).cumsum()
        vwap_series = cum_pv / cum_vol.replace(0, float("nan"))
        vwap_now  = float(vwap_series.iloc[-1])
        vwap_prev = float(vwap_series.iloc[-6]) if len(vwap_series) > 6 else vwap_now
        price = float(recent["Close"].iloc[-1])
        slope_up = vwap_now >= vwap_prev
        if direction == "LONG" and price > vwap_now and slope_up:
            return True, f"Above rising VWAP {vwap_now:.2f}"
        if direction == "SHORT" and price < vwap_now and not slope_up:
            return True, f"Below falling VWAP {vwap_now:.2f}"
        return False, f"VWAP {vwap_now:.2f} not aligned with {direction}"

    def _factor_volatility(self, df_5m):
        ok = market_is_active(df_5m, min_atr=2.0)
        return ok, f"ATR {'>=' if ok else '<'} 2.0"

    def _factor_session(self):
        ok = is_session("LONDON", "NEW_YORK")
        return ok, "London/NY session" if ok else "Outside London/NY session"

    def _factor_news(self):
        blackout, reason = is_news_blackout()
        return (not blackout), (reason if blackout else "No high-impact news blackout")

    # ── Self-evolution ────────────────────────────────────────────

    def _get_evolved_min_confluence(self) -> int:
        try:
            memory = load_memory(EVOLUTION_KEY, {"min_confluence": 7})
            return int(memory.get("min_confluence", 7))
        except Exception:
            return 7

    def record_outcome(self, agree_count: int, agreeing_factors: list, outcome: str):
        """
        Self-evolution: tracks win rate per agree-count (adjusts min_confluence,
        floor 6 / ceiling 9) and per exact combination of agreeing factors
        (answers "which confluence combinations win most", via get_stats()).
        """
        try:
            memory = load_memory(EVOLUTION_KEY, {"min_confluence": 7, "by_count": {}, "by_combo": {}})
            memory.setdefault("min_confluence", 7)
            memory.setdefault("by_count", {})
            memory.setdefault("by_combo", {})

            count_key = str(agree_count)
            bc = memory["by_count"].setdefault(count_key, {"wins": 0, "trades": 0})
            bc["trades"] += 1
            if outcome == "WIN":
                bc["wins"] += 1

            combo_key = ",".join(sorted(agreeing_factors))
            bx = memory["by_combo"].setdefault(combo_key, {"wins": 0, "trades": 0})
            bx["trades"] += 1
            if outcome == "WIN":
                bx["wins"] += 1

            # Every recorded trade already met the threshold in force when it was
            # taken (run() gates on it), so a trade with count < current
            # threshold basically never occurs going forward — comparing
            # "below vs at/above" would starve the "below" bucket forever and
            # the bar could only ever ratchet up. Instead compare marginal
            # trades (agree_count exactly at the threshold) against comfortable
            # trades (above it): if marginal trades hold up fine, ease the bar
            # down a notch to explore; if they underperform, tighten it.
            threshold = memory["min_confluence"]
            marginal, comfortable = [], []
            for k, v in memory["by_count"].items():
                cnt = int(k)
                if cnt < threshold:
                    continue
                (marginal if cnt == threshold else comfortable).append(v)

            def _win_rate(bucket):
                trades = sum(b["trades"] for b in bucket)
                wins   = sum(b["wins"] for b in bucket)
                return (wins / trades, trades) if trades else (0.0, 0)

            wr_marginal, n_marginal = _win_rate(marginal)
            wr_comfortable, n_comfortable = _win_rate(comfortable)
            if n_marginal >= 8 and n_comfortable >= 8:
                old = threshold
                if wr_comfortable > wr_marginal + 0.15 and threshold < 9:
                    memory["min_confluence"] = threshold + 1
                elif wr_marginal >= wr_comfortable - 0.05 and threshold > 6:
                    memory["min_confluence"] = threshold - 1
                if memory["min_confluence"] != old:
                    print(f"  [HourlyEngine] Self-evolved min_confluence: {old} -> {memory['min_confluence']}")

            save_memory(EVOLUTION_KEY, memory)
        except Exception as e:
            print(f"  [HourlyEngine] Evolution error: {e}")

    def get_stats(self) -> dict:
        try:
            memory = load_memory(EVOLUTION_KEY, {"min_confluence": 7, "by_count": {}, "by_combo": {}})
            def _with_rate(d):
                out = {}
                for k, v in d.items():
                    trades, wins = v.get("trades", 0), v.get("wins", 0)
                    out[k] = {"trades": trades, "wins": wins,
                              "win_rate": round(wins / trades * 100, 1) if trades else 0}
                return out
            return {
                "min_confluence": memory.get("min_confluence", 7),
                "by_count": _with_rate(memory.get("by_count", {})),
                "by_combo": _with_rate(memory.get("by_combo", {})),
            }
        except Exception as e:
            return {"error": str(e)}

    # ── Main entry point ─────────────────────────────────────────

    def run(self, df_1h, df_5m, df_4h=None, df_daily=None, portfolio_value: float = 10000.0) -> dict:
        try:
            if df_1h is None or len(df_1h) < 40 or df_5m is None or len(df_5m) < 50:
                return {"signal": "NONE", "reason": "Insufficient data for hourly engine"}

            htf_agree, htf_dir, htf_detail = self._factor_htf_trend(df_4h, df_daily)
            if not htf_agree:
                return {"signal": "NONE", "reason": f"No clear HTF trend: {htf_detail}"}
            direction = "LONG" if htf_dir == "BULLISH" else "SHORT"

            atr = get_atr(df_5m)
            if atr == 0:
                return {"signal": "NONE", "reason": "Zero ATR — cannot size stop"}

            sweep_agree, swept_level, sweep_detail = self._factor_liquidity_sweep(df_1h, direction)
            orb_agree, orb_detail = self._factor_orb(df_5m, direction)
            mss_agree, mss_detail = self._factor_mss(df_1h, direction)
            fvg_agree, fvg_gap, fvg_detail = self._factor_fvg_retracement(df_5m, direction)
            vp_agree, vp_detail = self._factor_volume_profile(df_5m, direction)
            vwap_agree, vwap_detail = self._factor_vwap(df_5m, direction)
            vol_agree, vol_detail = self._factor_volatility(df_5m)
            sess_agree, sess_detail = self._factor_session()
            news_agree, news_detail = self._factor_news()

            votes = {
                "HTF_TREND": True,  # gated above
                "LIQUIDITY_SWEEP": sweep_agree,
                "OPENING_RANGE_BREAKOUT": orb_agree,
                "MSS": mss_agree,
                "FVG_RETRACEMENT": fvg_agree,
                "VOLUME_PROFILE": vp_agree,
                "VWAP": vwap_agree,
                "VOLATILITY": vol_agree,
                "SESSION": sess_agree,
                "NEWS": news_agree,
            }
            agree_count = sum(1 for v in votes.values() if v)
            agreeing_factors = [k for k, v in votes.items() if v]
            min_confluence = self._get_evolved_min_confluence()

            detail_str = " | ".join(f"{k}={'Y' if v else 'N'}" for k, v in votes.items())

            if agree_count < min_confluence:
                return {"signal": "NONE",
                        "reason": f"Confluence {agree_count}/10 (need {min_confluence}) — {detail_str}"}

            # The ICT entry mechanics themselves (sweep -> MSS -> FVG -> retracement)
            # are mandatory regardless of overall confluence score — they're the
            # actual trigger, not just three of the ten votes.
            if not (sweep_agree and mss_agree and fvg_agree):
                return {"signal": "NONE",
                        "reason": f"Confluence {agree_count}/10 met, but ICT entry chain incomplete "
                                  f"(sweep={sweep_agree}, mss={mss_agree}, fvg={fvg_agree})"}

            if not has_confirmation_candle(df_5m, direction):
                return {"signal": "NONE", "reason": "No confirmation candle — waiting for close"}
            if not has_displacement_candle(df_5m, direction):
                return {"signal": "NONE", "reason": "No displacement candle — weak institutional move"}

            price = float(df_5m["Close"].iloc[-1])
            sl = swept_level - atr * 1.2 if direction == "LONG" else swept_level + atr * 1.2
            risk = abs(price - sl)
            if risk == 0:
                return {"signal": "NONE", "reason": "Zero risk distance — invalid setup"}

            swings = _swings(df_1h, window=2, lookback=40)
            if direction == "LONG":
                opposite = [s for s in swings if s["type"] == "HIGH" and s["price"] > price]
                target_level = min(opposite, key=lambda s: s["price"])["price"] if opposite else None
            else:
                opposite = [s for s in swings if s["type"] == "LOW" and s["price"] < price]
                target_level = max(opposite, key=lambda s: s["price"])["price"] if opposite else None

            tp = target_level if target_level is not None else (
                price + risk * 1.5 if direction == "LONG" else price - risk * 1.5)
            rr = abs(tp - price) / risk
            if rr < 1.5:
                tp = price + risk * 1.5 if direction == "LONG" else price - risk * 1.5
                rr = 1.5

            return {
                "signal": direction, "entry": price, "sl": sl, "tp": tp, "rr": round(rr, 2),
                "reason": f"Hourly engine {direction} — confluence {agree_count}/10 — {sweep_detail}, {mss_detail}",
                "confluence_count": agree_count,
                "agreeing_factors": agreeing_factors,
                "detail": detail_str,
            }
        except Exception as e:
            return {"signal": "NONE", "reason": f"Hourly engine error: {e}"}
