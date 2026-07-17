"""
Agent 8 — Multi-Timeframe Confluence Agent
Top-down analysis: Daily → 4H → 1H → 5min
Self-evolving: learns which timeframe alignments actually win.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory


class MTFAgent:
    name = "MTF_AGENT"

    def analyze(self, df_daily, df_4h, df_1h, df_5m) -> dict:
        """
        Checks timeframe alignment top-down.
        Returns bias, confluence score, and trade permission.
        """
        result = {"bias": "NEUTRAL", "score": 0, "allow": False, "reason": "", "alignments": []}

        try:
            biases = []

            # Daily bias
            if df_daily is not None and len(df_daily) >= 20:
                d_bias = self._get_bias(df_daily)
                biases.append(("DAILY", d_bias))
                result["alignments"].append(f"Daily: {d_bias}")

            # 4H bias
            if df_4h is not None and len(df_4h) >= 20:
                h4_bias = self._get_bias(df_4h)
                biases.append(("4H", h4_bias))
                result["alignments"].append(f"4H: {h4_bias}")

            # 1H bias
            if df_1h is not None and len(df_1h) >= 20:
                h1_bias = self._get_bias(df_1h)
                biases.append(("1H", h1_bias))
                result["alignments"].append(f"1H: {h1_bias}")

            if not biases:
                result["allow"] = True
                result["reason"] = "No MTF data — allowing trade"
                return result

            bullish = sum(1 for _, b in biases if b == "BULLISH")
            bearish = sum(1 for _, b in biases if b == "BEARISH")
            total   = len(biases)

            if bullish == total:
                result["bias"] = "BULLISH"
                result["score"] = 100
                result["allow"] = True
                result["reason"] = f"Full MTF alignment BULLISH ({total}/{total} timeframes)"
            elif bearish == total:
                result["bias"] = "BEARISH"
                result["score"] = 100
                result["allow"] = True
                result["reason"] = f"Full MTF alignment BEARISH ({total}/{total} timeframes)"
            elif bullish > bearish:
                result["bias"] = "BULLISH"
                # round(), not int() truncation — with 3 timeframes, a genuine
                # 2/3 supermajority is 66.67%, which int() truncates to 66,
                # permanently failing a 67% threshold that was clearly set
                # assuming 2/3 WOULD round up to qualify. Confirmed live: this
                # blocked real 2/3-agreement cycles every single time.
                result["score"] = round(bullish / total * 100)
                min_score = self._get_evolved_min_score()
                result["allow"] = result["score"] >= min_score
                result["reason"] = f"Partial BULLISH alignment {bullish}/{total} (need {min_score}%+)"
            elif bearish > bullish:
                result["bias"] = "BEARISH"
                result["score"] = round(bearish / total * 100)
                min_score = self._get_evolved_min_score()
                result["allow"] = result["score"] >= min_score
                result["reason"] = f"Partial BEARISH alignment {bearish}/{total} (need {min_score}%+)"
            else:
                result["bias"] = "NEUTRAL"
                result["score"] = 0
                result["allow"] = False
                result["reason"] = "Conflicting MTF signals — no clear bias"

        except Exception as e:
            result["allow"] = True
            result["reason"] = f"MTF error: {e} — allowing trade"

        return result

    def _get_bias(self, df: pd.DataFrame) -> str:
        closes = df["Close"].values
        ema20  = pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1]
        ema50  = pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1]
        price  = float(closes[-1])
        if price > ema20 > ema50:
            return "BULLISH"
        elif price < ema20 < ema50:
            return "BEARISH"
        return "NEUTRAL"

    def _get_evolved_min_score(self) -> int:
        try:
            memory = load_memory("mtf_agent_evolution", {"min_score": 67})
            return int(memory.get("min_score", 67))
        except Exception:
            return 67

    def evolve(self, mtf_score: int, outcome: str):
        """
        Self-evolution: adjusts minimum score threshold based on outcomes.
        If high-score trades win more → keep/raise threshold
        If lower-score trades also win → lower threshold to capture more
        """
        try:
            memory = load_memory("mtf_agent_evolution", {"min_score": 67, "samples": []})
            samples = memory.get("samples", [])
            samples.append({"score": mtf_score, "outcome": outcome, "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]

            if len(samples) >= 20:
                threshold = memory["min_score"]
                high = [s for s in samples if s["score"] >= threshold]
                low  = [s for s in samples if s["score"] < threshold]

                if len(high) >= 8 and len(low) >= 8:
                    high_win = sum(1 for s in high if s["outcome"] == "WIN") / len(high)
                    low_win  = sum(1 for s in low if s["outcome"] == "WIN") / len(low)
                    old = memory["min_score"]
                    if high_win > low_win + 0.15:
                        memory["min_score"] = min(100, memory["min_score"] + 5)
                    elif low_win > high_win + 0.15:
                        memory["min_score"] = max(33, memory["min_score"] - 5)
                    if memory["min_score"] != old:
                        print(f"  [MTFAgent] Self-evolved min_score: {old} → {memory['min_score']}")

            memory["samples"] = samples
            save_memory("mtf_agent_evolution", memory)
        except Exception as e:
            print(f"  [MTFAgent] Evolution error: {e}")
