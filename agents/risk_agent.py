"""
Agent 4 — Risk Management Agent
Validates trade proposals from Agent 3 against portfolio state.
"""
from database import load_memory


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

        # Validate R:R
        if signal.get("rr", 0) < 1.5:
            result["reason"] = f"R:R {signal.get('rr')} below minimum 1.5"
            return result

        # Get lot size from settings
        settings = load_memory("user_settings", {"lot_size": 0.01})
        lot_size = float(settings.get("lot_size", 0.01))

        result["approved"] = True
        result["reason"] = "All risk checks passed"
        result["lot_size"] = lot_size
        return result
