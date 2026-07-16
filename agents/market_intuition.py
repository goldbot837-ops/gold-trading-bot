"""
Humanoid Layer 10 — Market Intuition
Three real, computable "feel for the tape" signals an experienced
trader tracks half-unconsciously, made explicit and checkable here:
  1. Momentum acceleration — is price moving faster or slower right now
     than over the last 5 candles? Accelerating in the trade's own
     direction raises conviction; decelerating lowers it.
  2. Pre-session bias — what the Asian session actually did today
     (ranged, trended up, trended down) and how that classification has
     historically predicted the following London session, tracked from
     real day-over-day outcomes, not a fabricated rule of thumb.
  3. Microstructure — are candles expanding (ranges growing) or
     contracting (shrinking)? Expansion in the trade's direction is
     supportive; expansion against it is a warning.
Composite intuition score (-100 to +100) combines all three and feeds
the orchestrator's final decision. Self-evolving: tracks each
component's real accuracy against trade outcomes and reweights them.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class MarketIntuitionAgent:
    name = "MARKET_INTUITION"
    DEFAULT_WEIGHTS = {"momentum": 1.0, "pre_session": 1.0, "microstructure": 1.0}

    def analyze(self, df_5m, direction: str) -> dict:
        try:
            weights = self._get_evolved_weights()
            momentum = self._momentum_acceleration(df_5m, direction)
            pre_session = self._pre_session_bias(direction)
            micro = self._microstructure(df_5m, direction)

            weighted_sum = (momentum["score"] * weights["momentum"] +
                            pre_session["score"] * weights["pre_session"] +
                            micro["score"] * weights["microstructure"])
            total_weight = sum(weights.values())
            composite = round(weighted_sum / total_weight) if total_weight else 0
            composite = max(-100, min(100, composite))

            result = {
                "composite_score": composite,
                "momentum": momentum, "pre_session": pre_session, "microstructure": micro,
                "reason": f"Momentum {momentum['score']:+d}, pre-session {pre_session['score']:+d}, microstructure {micro['score']:+d}",
                "time": datetime.now(timezone.utc).isoformat(),
            }
            save_memory("last_market_intuition", result)
            return result
        except Exception as e:
            return {"composite_score": 0, "momentum": {}, "pre_session": {}, "microstructure": {},
                    "reason": f"Market intuition error: {e}", "time": datetime.now(timezone.utc).isoformat()}

    def _momentum_acceleration(self, df_5m, direction) -> dict:
        try:
            if df_5m is None or len(df_5m) < 8:
                return {"score": 0, "reason": "Insufficient data"}
            closes = df_5m["Close"].values
            recent_velocity = closes[-1] - closes[-2]
            avg_velocity = float((closes[-2] - closes[-7]) / 5)
            sign = 1 if direction == "LONG" else -1

            if abs(avg_velocity) < 1e-9:
                return {"score": 0, "reason": "No prior momentum to compare against"}

            accel_ratio = (recent_velocity * sign) / abs(avg_velocity)
            if accel_ratio > 1.5:
                return {"score": 30, "reason": f"Accelerating in {direction} direction ({accel_ratio:.1f}x prior pace)"}
            if accel_ratio > 0.5:
                return {"score": 10, "reason": f"Moving with {direction} at a steady pace"}
            if accel_ratio < -0.5:
                return {"score": -20, "reason": f"Decelerating / moving against {direction}"}
            return {"score": 0, "reason": "Neutral momentum"}
        except Exception as e:
            return {"score": 0, "reason": f"Momentum error: {e}"}

    def _pre_session_bias(self, direction) -> dict:
        try:
            today_asian = load_memory("today_asian_classification", {})
            classification = today_asian.get("classification")
            if not classification:
                return {"score": 0, "reason": "No Asian session classification recorded yet today"}

            history = load_memory("pre_session_bias_evolution", {})
            stats = history.get(classification, {"london_up": 0, "london_down": 0, "total": 0})
            if stats["total"] < 5:
                return {"score": 0, "reason": f"Not enough historical samples for {classification} yet"}

            up_rate = stats["london_up"] / stats["total"]
            down_rate = stats["london_down"] / stats["total"]
            sign = 1 if direction == "LONG" else -1
            edge = (up_rate - down_rate) * sign
            score = round(max(-30, min(30, edge * 60)))
            return {"score": score,
                    "reason": f"Asian {classification} historically led to London UP {up_rate*100:.0f}% / DOWN {down_rate*100:.0f}% of {stats['total']} days"}
        except Exception as e:
            return {"score": 0, "reason": f"Pre-session bias error: {e}"}

    def _microstructure(self, df_5m, direction) -> dict:
        try:
            if df_5m is None or len(df_5m) < 12:
                return {"score": 0, "reason": "Insufficient data"}
            ranges = (df_5m["High"] - df_5m["Low"]).values
            recent_avg = float(ranges[-5:].mean())
            prior_avg = float(ranges[-10:-5].mean())
            if prior_avg <= 0:
                return {"score": 0, "reason": "No prior range to compare"}

            expansion_ratio = recent_avg / prior_avg
            closes = df_5m["Close"].values
            trend_sign = 1 if closes[-1] > closes[-6] else -1
            aligned = (1 if direction == "LONG" else -1) == trend_sign

            if expansion_ratio > 1.3:
                return {"score": 25 if aligned else -25,
                        "reason": f"Candles expanding ({expansion_ratio:.2f}x) {'in' if aligned else 'against'} trade direction"}
            if expansion_ratio < 0.7:
                return {"score": -10, "reason": f"Candles contracting ({expansion_ratio:.2f}x) — momentum fading"}
            return {"score": 0, "reason": "Normal candle size — no expansion/contraction signal"}
        except Exception as e:
            return {"score": 0, "reason": f"Microstructure error: {e}"}

    def classify_asian_session(self, df_5m) -> dict:
        """Called during/after Asian session to record today's real
        Asian-session character for tonight's/tomorrow's pre-session-
        bias lookups."""
        try:
            today = datetime.now(timezone.utc).date()
            idx = df_5m.index
            if idx.tz is not None:
                idx = idx.tz_convert("UTC")
            mask = (idx.date == today) & (idx.hour < 7)
            asian_bars = df_5m[mask]
            if len(asian_bars) < 5:
                return {"classification": None, "reason": "Not enough Asian session bars yet"}

            open_px = float(asian_bars["Open"].iloc[0])
            close_px = float(asian_bars["Close"].iloc[-1])
            high_px = float(asian_bars["High"].max())
            low_px = float(asian_bars["Low"].min())
            net_move_pct = (close_px - open_px) / open_px * 100
            range_pct = (high_px - low_px) / open_px * 100

            if abs(net_move_pct) < range_pct * 0.3:
                classification = "RANGED"
            elif net_move_pct > 0:
                classification = "TRENDED_UP"
            else:
                classification = "TRENDED_DOWN"

            save_memory("today_asian_classification", {
                "classification": classification, "net_move_pct": round(net_move_pct, 3),
                "range_pct": round(range_pct, 3), "date": str(today),
                "time": datetime.now(timezone.utc).isoformat(),
            })
            return {"classification": classification, "net_move_pct": round(net_move_pct, 3)}
        except Exception as e:
            return {"classification": None, "reason": f"Asian classification error: {e}"}

    def record_london_outcome(self, london_direction: str):
        """Once London's actual direction for the day is known, records
        it against today's Asian classification — builds the real
        conditional-probability table _pre_session_bias() reads from."""
        try:
            today_asian = load_memory("today_asian_classification", {})
            classification = today_asian.get("classification")
            if not classification:
                return
            history = load_memory("pre_session_bias_evolution", {})
            stats = history.setdefault(classification, {"london_up": 0, "london_down": 0, "total": 0})
            stats["total"] += 1
            if london_direction == "UP":
                stats["london_up"] += 1
            elif london_direction == "DOWN":
                stats["london_down"] += 1
            save_memory("pre_session_bias_evolution", history)
        except Exception as e:
            print(f"  [MarketIntuition] London outcome recording error: {e}")

    def _get_evolved_weights(self) -> dict:
        try:
            memory = load_memory("market_intuition_evolution", {"weights": dict(self.DEFAULT_WEIGHTS)})
            return {**self.DEFAULT_WEIGHTS, **memory.get("weights", {})}
        except Exception:
            return dict(self.DEFAULT_WEIGHTS)

    def evolve(self, momentum_score, pre_session_score, micro_score, outcome: str):
        """Tracks each component's real accuracy (did a positive score
        actually predict a win?) and nudges component weights."""
        try:
            memory = load_memory("market_intuition_evolution", {"weights": dict(self.DEFAULT_WEIGHTS), "samples": []})
            samples = memory.get("samples", [])
            samples.append({"momentum": momentum_score, "pre_session": pre_session_score,
                             "microstructure": micro_score, "outcome": outcome,
                             "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-150:]
            memory["samples"] = samples

            if len(samples) >= 30:
                weights = dict(memory.get("weights", self.DEFAULT_WEIGHTS))
                for factor in ["momentum", "pre_session", "microstructure"]:
                    positive = [s for s in samples if s.get(factor, 0) > 0]
                    negative = [s for s in samples if s.get(factor, 0) <= 0]
                    if len(positive) >= 8 and len(negative) >= 8:
                        pos_wr = sum(1 for s in positive if s["outcome"] == "WIN") / len(positive)
                        neg_wr = sum(1 for s in negative if s["outcome"] == "WIN") / len(negative)
                        old = weights.get(factor, 1.0)
                        if pos_wr > neg_wr + 0.15:
                            weights[factor] = min(2.0, old + 0.1)
                        elif neg_wr > pos_wr + 0.1:
                            weights[factor] = max(0.3, old - 0.1)
                memory["weights"] = weights
                print(f"  [MarketIntuition] Self-evolved component weights: {weights}")

            save_memory("market_intuition_evolution", memory)
        except Exception as e:
            print(f"  [MarketIntuition] Evolution error: {e}")
