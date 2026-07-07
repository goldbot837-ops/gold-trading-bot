"""
Agent 7 — Volume Analysis Agent
Confirms or rejects SMC signals based on volume at sweep candles.
Self-evolving: learns which volume thresholds actually predict wins.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class VolumeAgent:
    name = "VOLUME_AGENT"

    def analyze(self, df_5m, sweep_candle_idx: int = -2) -> dict:
        """
        Checks if the sweep candle had above-average volume.
        Returns confidence score and recommendation.
        """
        result = {"confirmed": False, "confidence": 0, "reason": "", "volume_ratio": 0}

        try:
            if "Volume" not in df_5m.columns or len(df_5m) < 20:
                result["reason"] = "No volume data available"
                result["confirmed"] = True  # don't block if no data
                return result

            volumes = df_5m["Volume"].values
            avg_volume = float(volumes[-20:].mean())
            sweep_volume = float(volumes[sweep_candle_idx])

            if avg_volume == 0:
                result["confirmed"] = True
                result["reason"] = "Zero average volume — cannot assess"
                return result

            volume_ratio = sweep_volume / avg_volume
            result["volume_ratio"] = round(volume_ratio, 2)

            # Get self-evolved threshold from memory
            threshold = self._get_evolved_threshold()

            if volume_ratio >= threshold:
                result["confirmed"] = True
                result["confidence"] = min(100, int(volume_ratio * 30))
                result["reason"] = f"Volume confirmed: {volume_ratio:.1f}x average (threshold: {threshold:.1f}x)"
            else:
                result["confirmed"] = False
                result["confidence"] = 0
                result["reason"] = f"Weak volume: {volume_ratio:.1f}x average (need {threshold:.1f}x+) — low conviction sweep"

        except Exception as e:
            result["confirmed"] = True  # fail open on error
            result["reason"] = f"Volume check error: {e}"

        return result

    def _get_evolved_threshold(self) -> float:
        """Returns the self-evolved volume threshold based on past outcomes."""
        try:
            memory = load_memory("volume_agent_evolution", {"threshold": 1.5, "samples": []})
            return float(memory.get("threshold", 1.5))
        except Exception:
            return 1.5

    def evolve(self, volume_ratio: float, outcome: str):
        """
        Self-evolution: adjusts threshold based on what actually worked.
        If high volume trades win more → keep threshold
        If low volume trades also win → lower threshold
        If high volume trades still lose → raise threshold
        """
        try:
            memory = load_memory("volume_agent_evolution", {"threshold": 1.5, "samples": []})
            samples = memory.get("samples", [])
            samples.append({"volume_ratio": volume_ratio, "outcome": outcome, "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]

            if len(samples) >= 20:
                high_vol = [s for s in samples if s["volume_ratio"] >= memory["threshold"]]
                low_vol  = [s for s in samples if s["volume_ratio"] < memory["threshold"]]

                if len(high_vol) >= 10 and len(low_vol) >= 10:
                    high_win = sum(1 for s in high_vol if s["outcome"] == "WIN") / len(high_vol)
                    low_win  = sum(1 for s in low_vol if s["outcome"] == "WIN") / len(low_vol)

                    old_threshold = memory["threshold"]
                    if high_win > low_win + 0.15:
                        memory["threshold"] = min(3.0, memory["threshold"] + 0.1)
                    elif low_win > high_win + 0.15:
                        memory["threshold"] = max(1.0, memory["threshold"] - 0.1)

                    if memory["threshold"] != old_threshold:
                        print(f"  [VolumeAgent] Self-evolved threshold: {old_threshold:.1f} → {memory['threshold']:.1f}")

            memory["samples"] = samples
            save_memory("volume_agent_evolution", memory)
        except Exception as e:
            print(f"  [VolumeAgent] Evolution error: {e}")
