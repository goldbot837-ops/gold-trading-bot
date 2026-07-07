"""
Agent 10 — Correlation Agent
Checks DXY (dollar index) and Gold correlation before every trade.
Real traders never go LONG gold when dollar is surging.
Self-evolving: learns which correlation thresholds actually matter.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory


class CorrelationAgent:
    name = "CORRELATION_AGENT"

    def analyze(self, signal_direction: str) -> dict:
        result = {"confirmed": True, "dxy_bias": "NEUTRAL", "reason": "", "dxy_change": 0}
        try:
            import yfinance as yf
            dxy = yf.download("DX-Y.NYB", period="5d", interval="1h", auto_adjust=True, progress=False)
            if isinstance(dxy.columns, pd.MultiIndex):
                dxy.columns = dxy.columns.get_level_values(0)
            dxy = dxy.dropna()

            if len(dxy) < 5:
                result["reason"] = "DXY data unavailable — not blocking"
                return result

            dxy_close = dxy["Close"].values
            dxy_change = ((dxy_close[-1] - dxy_close[-5]) / dxy_close[-5]) * 100
            result["dxy_change"] = round(float(dxy_change), 3)

            threshold = self._get_evolved_threshold()

            if dxy_change > threshold:
                result["dxy_bias"] = "STRONG_USD"
                if signal_direction == "LONG":
                    result["confirmed"] = False
                    result["reason"] = f"DXY rising {dxy_change:.2f}% — strong dollar conflicts with LONG gold"
                else:
                    result["reason"] = f"DXY rising {dxy_change:.2f}% — confirms SHORT gold"
            elif dxy_change < -threshold:
                result["dxy_bias"] = "WEAK_USD"
                if signal_direction == "SHORT":
                    result["confirmed"] = False
                    result["reason"] = f"DXY falling {dxy_change:.2f}% — weak dollar conflicts with SHORT gold"
                else:
                    result["reason"] = f"DXY falling {dxy_change:.2f}% — confirms LONG gold"
            else:
                result["dxy_bias"] = "NEUTRAL"
                result["reason"] = f"DXY flat ({dxy_change:.2f}%) — no correlation signal"

        except Exception as e:
            result["reason"] = f"Correlation check error: {e} — not blocking"
        return result

    def _get_evolved_threshold(self) -> float:
        try:
            memory = load_memory("correlation_agent_evolution", {"threshold": 0.3})
            return float(memory.get("threshold", 0.3))
        except Exception:
            return 0.3

    def evolve(self, dxy_change: float, signal_direction: str, outcome: str):
        try:
            memory = load_memory("correlation_agent_evolution", {"threshold": 0.3, "samples": []})
            samples = memory.get("samples", [])
            samples.append({
                "dxy_change": dxy_change,
                "direction": signal_direction,
                "outcome": outcome,
                "time": datetime.now(timezone.utc).isoformat()
            })
            samples = samples[-100:]

            if len(samples) >= 20:
                threshold = memory["threshold"]
                conflict = [s for s in samples if
                    (s["dxy_change"] > threshold and s["direction"] == "LONG") or
                    (s["dxy_change"] < -threshold and s["direction"] == "SHORT")]
                aligned = [s for s in samples if s not in conflict]

                if len(conflict) >= 8 and len(aligned) >= 8:
                    conflict_win = sum(1 for s in conflict if s["outcome"] == "WIN") / len(conflict)
                    aligned_win  = sum(1 for s in aligned if s["outcome"] == "WIN") / len(aligned)
                    old = memory["threshold"]
                    if aligned_win > conflict_win + 0.2:
                        memory["threshold"] = max(0.1, memory["threshold"] - 0.05)
                    elif conflict_win > aligned_win:
                        memory["threshold"] = min(1.0, memory["threshold"] + 0.05)
                    if memory["threshold"] != old:
                        print(f"  [CorrelationAgent] Self-evolved threshold: {old:.2f} → {memory['threshold']:.2f}%")

            memory["samples"] = samples
            save_memory("correlation_agent_evolution", memory)
        except Exception as e:
            print(f"  [CorrelationAgent] Evolution error: {e}")
