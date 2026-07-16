"""
Humanoid Layer 9 — False Signal Recognition
Builds a real database of false-signal patterns from the bot's own
trade history and current market microstructure, and checks every new
setup against it before entry — mirrors how an experienced trader
learns to recognize "this looks like it's about to get faked out"
rather than trading every technically-valid signal identically.

Three real, checkable pattern types:
  1. Time-of-day: which 30-minute UTC window a setup falls in, and that
     window's actual historical loss rate (auto-updated from every
     closed trade — no fabricated "well-known" false-breakout hours).
  2. Price level: is entry within 0.1% of a round number, PDH/PDL, or
     the weekly high/low — classic stop-hunt price zones.
  3. Candle quality: a small-body "breakout" candle with below-average
     volume, or one that formed during an unusually low-ATR period —
     the two textbook signatures of a setup that looks like a signal
     but has no real participation behind it.

Self-evolving: every closed trade updates its own 30-minute window's
real win/loss record, so the time-of-day pattern database grows from
the bot's actual experience rather than a fixed, hand-coded list.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class FalseSignalDetectorAgent:
    name = "FALSE_SIGNAL_DETECTOR"

    SCORE_THRESHOLD_REDUCE = 60         # % — above this, reduce size or skip
    ROUND_NUMBER_TOLERANCE_PCT = 0.001  # 0.1%
    LOW_ATR_PERCENTILE = 0.25

    def analyze(self, entry_price: float, df_5m, atr: float, pdh=None, pdl=None,
                weekly_high=None, weekly_low=None) -> dict:
        try:
            flags = []
            score = 0

            window = self._window_key(datetime.now(timezone.utc))
            window_stats = self._get_window_stats(window)
            if window_stats["trades"] >= 5:
                loss_rate = 1 - (window_stats["wins"] / window_stats["trades"])
                if loss_rate > 0.6:
                    score += 35
                    flags.append(f"{window} UTC window has a real {loss_rate*100:.0f}% historical loss rate ({window_stats['trades']} trades)")

            level_flags = self._check_price_levels(entry_price, pdh, pdl, weekly_high, weekly_low)
            if level_flags:
                score += 30
                flags.extend(level_flags)

            candle_flags = self._check_candle_quality(df_5m)
            if candle_flags:
                score += 35
                flags.extend(candle_flags)

            score = min(100, score)
            if score > self.SCORE_THRESHOLD_REDUCE:
                size_mult, action = 0.25, "REDUCE"
            elif score > 0:
                size_mult, action = 1.0, "WATCH"
            else:
                size_mult, action = 1.0, "CLEAR"

            result = {
                "false_signal_score": score, "action": action, "size_multiplier": size_mult,
                "flags": flags, "window": window,
                "reason": "; ".join(flags) if flags else "No known false-signal pattern matched",
                "time": datetime.now(timezone.utc).isoformat(),
            }
            save_memory("last_false_signal_check", result)
            return result
        except Exception as e:
            return {"false_signal_score": 0, "action": "CLEAR", "size_multiplier": 1.0, "flags": [],
                    "reason": f"False signal check error: {e} — not blocking",
                    "time": datetime.now(timezone.utc).isoformat()}

    def _window_key(self, dt) -> str:
        window_start_min = (dt.minute // 30) * 30
        return f"{dt.hour:02d}:{window_start_min:02d}"

    def _get_window_stats(self, window: str) -> dict:
        try:
            memory = load_memory("false_signal_time_windows", {})
            return memory.get(window, {"wins": 0, "trades": 0})
        except Exception:
            return {"wins": 0, "trades": 0}

    def _check_price_levels(self, entry_price, pdh, pdl, weekly_high, weekly_low) -> list:
        flags = []
        if not entry_price or entry_price <= 0:
            return flags
        tol = entry_price * self.ROUND_NUMBER_TOLERANCE_PCT

        nearest_10 = round(entry_price / 10) * 10
        if abs(entry_price - nearest_10) <= tol:
            flags.append(f"Entry ${entry_price:.2f} within 0.1% of round number ${nearest_10}")
        nearest_50 = round(entry_price / 50) * 50
        if abs(entry_price - nearest_50) <= tol and nearest_50 != nearest_10:
            flags.append(f"Entry ${entry_price:.2f} within 0.1% of round number ${nearest_50}")

        for label, level in [("PDH", pdh), ("PDL", pdl), ("weekly high", weekly_high), ("weekly low", weekly_low)]:
            if level is not None and abs(entry_price - level) <= tol:
                flags.append(f"Entry ${entry_price:.2f} within 0.1% of {label} (${level:.2f}) — classic stop-hunt zone")
        return flags

    def _check_candle_quality(self, df_5m) -> list:
        flags = []
        try:
            if df_5m is None or len(df_5m) < 15:
                return flags
            last = df_5m.iloc[-2]
            o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
            rng = h - l
            has_volume_col = "Volume" in df_5m.columns

            if rng > 0:
                body_pct = abs(c - o) / rng
                if has_volume_col:
                    vol = float(last.get("Volume", 0) or 0)
                    avg_vol = float(df_5m["Volume"].tail(15).mean())
                    if body_pct < 0.3 and avg_vol > 0 and vol < avg_vol * 0.5:
                        flags.append("Small-body breakout candle with below-average volume — low conviction move")

            recent_ranges = (df_5m["High"].tail(30) - df_5m["Low"].tail(30))
            if len(recent_ranges) >= 15:
                current_range_pctile = float((recent_ranges <= rng).mean())
                if current_range_pctile < self.LOW_ATR_PERCENTILE:
                    flags.append("Breakout candle formed during an unusually low-volatility period")
        except Exception:
            pass
        return flags

    def evolve(self, outcome: str, open_time_iso: str = None):
        """
        Updates the real win/loss record for the 30-minute UTC window
        the TRADE actually opened in (not whenever evolve() happens to
        be called, which is at close time and could be hours later).
        """
        try:
            if open_time_iso:
                dt = datetime.fromisoformat(str(open_time_iso).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = datetime.now(timezone.utc)
            window = self._window_key(dt)
            memory = load_memory("false_signal_time_windows", {})
            bucket = memory.setdefault(window, {"wins": 0, "trades": 0})
            bucket["trades"] += 1
            if outcome == "WIN":
                bucket["wins"] += 1
            save_memory("false_signal_time_windows", memory)
        except Exception as e:
            print(f"  [FalseSignalDetector] Evolution error: {e}")
