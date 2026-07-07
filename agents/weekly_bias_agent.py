"""
Agent 11 — Weekly Bias Agent
Identifies which side smart money is targeting this week.
Real traders know: every week, one side (BSL or SSL) gets hunted first.
Self-evolving: learns weekly patterns from outcomes.
"""
import pandas as pd
from datetime import datetime, timezone, timedelta
from database import load_memory, save_memory


class WeeklyBiasAgent:
    name = "WEEKLY_BIAS_AGENT"

    def analyze(self, df_daily: pd.DataFrame) -> dict:
        result = {"bias": "NEUTRAL", "target": None, "confidence": 0, "reason": ""}
        try:
            if df_daily is None or len(df_daily) < 10:
                result["reason"] = "Insufficient daily data"
                return result

            # Get current week's high and low so far
            now = datetime.now(timezone.utc)
            week_start = now - timedelta(days=now.weekday())
            closes = df_daily["Close"].values
            highs  = df_daily["High"].values
            lows   = df_daily["Low"].values

            # Previous week's high and low (BSL and SSL targets)
            prev_week_high = float(max(highs[-7:-2])) if len(highs) >= 7 else float(max(highs))
            prev_week_low  = float(min(lows[-7:-2]))  if len(lows)  >= 7 else float(min(lows))
            current_price  = float(closes[-1])

            # Has current week already taken BSL or SSL?
            week_high = float(max(highs[-2:]))
            week_low  = float(min(lows[-2:]))

            bsl_taken = week_high > prev_week_high
            ssl_taken = week_low  < prev_week_low

            if bsl_taken and not ssl_taken:
                result["bias"]      = "BEARISH"
                result["target"]    = round(prev_week_low, 2)
                result["confidence"] = 75
                result["reason"]    = f"BSL taken (${prev_week_high:.2f}) — weekly bias now BEARISH, targeting SSL ${prev_week_low:.2f}"
            elif ssl_taken and not bsl_taken:
                result["bias"]      = "BULLISH"
                result["target"]    = round(prev_week_high, 2)
                result["confidence"] = 75
                result["reason"]    = f"SSL taken (${prev_week_low:.2f}) — weekly bias now BULLISH, targeting BSL ${prev_week_high:.2f}"
            elif bsl_taken and ssl_taken:
                result["bias"]      = "NEUTRAL"
                result["confidence"] = 20
                result["reason"]    = "Both BSL and SSL taken this week — no clear weekly bias"
            else:
                # Neither taken — predict which side based on price position
                mid = (prev_week_high + prev_week_low) / 2
                if current_price > mid:
                    result["bias"]      = "BEARISH"
                    result["target"]    = round(prev_week_low, 2)
                    result["confidence"] = 40
                    result["reason"]    = f"Price above midpoint — SSL ${prev_week_low:.2f} likely target this week"
                else:
                    result["bias"]      = "BULLISH"
                    result["target"]    = round(prev_week_high, 2)
                    result["confidence"] = 40
                    result["reason"]    = f"Price below midpoint — BSL ${prev_week_high:.2f} likely target this week"

            min_confidence = self._get_evolved_min_confidence()
            result["allow"] = result["confidence"] >= min_confidence

        except Exception as e:
            result["reason"] = f"Weekly bias error: {e}"
            result["allow"]  = True
        return result

    def _get_evolved_min_confidence(self) -> int:
        try:
            memory = load_memory("weekly_bias_evolution", {"min_confidence": 40})
            return int(memory.get("min_confidence", 40))
        except Exception:
            return 40

    def evolve(self, confidence: int, bias: str, outcome: str):
        try:
            memory = load_memory("weekly_bias_evolution", {"min_confidence": 40, "samples": []})
            samples = memory.get("samples", [])
            samples.append({"confidence": confidence, "bias": bias, "outcome": outcome,
                           "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]

            if len(samples) >= 20:
                threshold = memory["min_confidence"]
                high_conf = [s for s in samples if s["confidence"] >= threshold]
                low_conf  = [s for s in samples if s["confidence"] < threshold]
                if len(high_conf) >= 8 and len(low_conf) >= 8:
                    hc_win = sum(1 for s in high_conf if s["outcome"] == "WIN") / len(high_conf)
                    lc_win = sum(1 for s in low_conf  if s["outcome"] == "WIN") / len(low_conf)
                    old = memory["min_confidence"]
                    if hc_win > lc_win + 0.15:
                        memory["min_confidence"] = min(75, memory["min_confidence"] + 5)
                    elif lc_win > hc_win + 0.15:
                        memory["min_confidence"] = max(20, memory["min_confidence"] - 5)
                    if memory["min_confidence"] != old:
                        print(f"  [WeeklyBias] Self-evolved min_confidence: {old} → {memory['min_confidence']}")

            memory["samples"] = samples
            save_memory("weekly_bias_evolution", memory)
        except Exception as e:
            print(f"  [WeeklyBias] Evolution error: {e}")
