"""
Agent 4 — Risk Management Agent
Validates trade proposals from Agent 3 against portfolio state.
Self-evolving: learns the minimum R:R that actually predicts wins.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class RiskAgent:
    name = "RISK_AGENT"

    def validate(self, signal: dict, portfolio_value: float) -> dict:
        result = {"approved": False, "reason": "", "lot_size": 0.01}

        if signal.get("signal") == "NONE":
            result["reason"] = "No signal to validate"
            return result

        # Check kill switch
        ks = load_memory("kill_switch", {"active": False})
        if ks.get("active"):
            result["reason"] = "Kill switch active"
            return result

        # Check circuit breaker
        cb = load_memory("circuit_breaker", {})
        if cb.get("triggered_today"):
            result["reason"] = "Circuit breaker: daily loss limit hit"
            return result

        # Check open positions
        open_pos = load_memory("open_positions", {})
        if open_pos:
            result["reason"] = "Position already open"
            return result

        # Check paused strategies
        paused = load_memory("paused_strategies", {})
        if "SMC_AGENT" in paused:
            result["reason"] = "SMC_AGENT is paused"
            return result

        # Validate R:R against self-evolved minimum
        min_rr = self._get_evolved_min_rr()
        if signal.get("rr", 0) < min_rr:
            result["reason"] = f"R:R {signal.get('rr')} below minimum {min_rr}"
            return result

        # Get lot size from settings
        settings = load_memory("user_settings", {"lot_size": 0.01})
        lot_size = float(settings.get("lot_size", 0.01))

        result["approved"] = True
        result["reason"] = "All risk checks passed"
        result["lot_size"] = lot_size
        return result

    def _get_evolved_min_rr(self) -> float:
        try:
            memory = load_memory("risk_agent_evolution", {"min_rr": 1.5})
            return float(memory.get("min_rr", 1.5))
        except Exception:
            return 1.5

    def evolve(self, rr: float, outcome: str):
        """
        Self-evolution: raises the min R:R bar if high-R:R trades are winning
        more than low-R:R trades, lowers it if low-R:R trades hold up fine.
        """
        try:
            memory = load_memory("risk_agent_evolution", {"min_rr": 1.5, "samples": []})
            samples = memory.get("samples", [])
            samples.append({"rr": rr, "outcome": outcome, "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-150:]

            if len(samples) >= 20:
                threshold = memory["min_rr"]
                high = [s for s in samples if s["rr"] >= threshold]
                low  = [s for s in samples if s["rr"] < threshold]
                if len(high) >= 8 and len(low) >= 8:
                    high_win = sum(1 for s in high if s["outcome"] == "WIN") / len(high)
                    low_win  = sum(1 for s in low if s["outcome"] == "WIN") / len(low)
                    old = memory["min_rr"]
                    if high_win > low_win + 0.15:
                        memory["min_rr"] = min(4.0, round(memory["min_rr"] + 0.25, 2))
                    elif low_win > high_win + 0.15:
                        memory["min_rr"] = max(1.0, round(memory["min_rr"] - 0.25, 2))
                    if memory["min_rr"] != old:
                        print(f"  [RiskAgent] Self-evolved min_rr: {old} → {memory['min_rr']}")

            memory["samples"] = samples
            save_memory("risk_agent_evolution", memory)
        except Exception as e:
            print(f"  [RiskAgent] Evolution error: {e}")
