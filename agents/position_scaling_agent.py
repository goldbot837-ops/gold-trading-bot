"""
Agent 15 — Partial Position Scaling Agent
Real traders enter 50% at FVG, add 50% more if price confirms.
Self-evolving: learns optimal scaling levels from outcomes.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class PositionScalingAgent:
    name = "POSITION_SCALING_AGENT"

    def get_entry_plan(self, entry: float, sl: float, tp: float,
                       side: str, base_lot: float) -> dict:
        """
        Returns a scaling plan:
        - First entry: 50% at FVG entry
        - Second entry: 50% more if price confirms (moves in direction 0.5R)
        """
        try:
            params = self._get_evolved_params()
            first_lot  = round(base_lot * params["first_entry_pct"], 4)
            second_lot = round(base_lot * params["second_entry_pct"], 4)
            risk = abs(entry - sl)

            if side == "LONG":
                confirm_level = round(entry + risk * params["confirm_r"], 2)
            else:
                confirm_level = round(entry - risk * params["confirm_r"], 2)

            return {
                "first_lot":     max(0.01, first_lot),
                "second_lot":    max(0.01, second_lot),
                "confirm_level": confirm_level,
                "confirm_r":     params["confirm_r"],
                "reason":        f"Scale in: {first_lot} lots now, {second_lot} more at {confirm_level} ({params['confirm_r']}R confirmation)"
            }
        except Exception as e:
            return {
                "first_lot": base_lot,
                "second_lot": 0,
                "confirm_level": None,
                "confirm_r": 0,
                "reason": f"Scaling error: {e} — using full size"
            }

    def _get_evolved_params(self) -> dict:
        try:
            memory = load_memory("scaling_evolution", {
                "first_entry_pct": 0.5,
                "second_entry_pct": 0.5,
                "confirm_r": 0.5
            })
            return memory
        except Exception:
            return {"first_entry_pct": 0.5, "second_entry_pct": 0.5, "confirm_r": 0.5}

    def evolve(self, confirm_r_used: float, outcome: str):
        try:
            memory = load_memory("scaling_evolution", {
                "first_entry_pct": 0.5,
                "second_entry_pct": 0.5,
                "confirm_r": 0.5,
                "samples": []
            })
            samples = memory.get("samples", [])
            samples.append({"confirm_r": confirm_r_used, "outcome": outcome,
                           "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]

            if len(samples) >= 20:
                wins  = [s for s in samples if s["outcome"] == "WIN"]
                losses= [s for s in samples if s["outcome"] == "LOSS"]
                if len(wins) >= 5 and len(losses) >= 5:
                    avg_win_r  = sum(s["confirm_r"] for s in wins)  / len(wins)
                    avg_loss_r = sum(s["confirm_r"] for s in losses) / len(losses)
                    old = memory["confirm_r"]
                    if avg_win_r < avg_loss_r:
                        memory["confirm_r"] = max(0.25, memory["confirm_r"] - 0.05)
                    else:
                        memory["confirm_r"] = min(1.0, memory["confirm_r"] + 0.05)
                    if memory["confirm_r"] != old:
                        print(f"  [Scaling] Self-evolved confirm_r: {old:.2f} → {memory['confirm_r']:.2f}R")

            memory["samples"] = samples
            save_memory("scaling_evolution", memory)
        except Exception as e:
            print(f"  [Scaling] Evolution error: {e}")
