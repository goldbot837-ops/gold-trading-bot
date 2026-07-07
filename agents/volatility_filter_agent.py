"""
Agent 12 — Market Open Volatility Filter
Blocks trades in first 15 minutes of London and NY opens.
Real traders know: first 15 minutes are trap zones, not real moves.
Self-evolving: learns exact optimal wait time from outcomes.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory


class VolatilityFilterAgent:
    name = "VOLATILITY_FILTER_AGENT"

    def analyze(self) -> dict:
        result = {"allow": True, "reason": "", "minutes_into_session": 0}
        try:
            now = datetime.now(timezone.utc)
            hour = now.hour
            minute = now.minute

            wait_minutes = self._get_evolved_wait_minutes()

            # London open: 07:00 UTC
            if hour == 7 and minute < wait_minutes:
                result["allow"]  = False
                result["reason"] = f"London open trap zone — {wait_minutes - minute} minutes remaining (wait {wait_minutes}min after open)"
                result["minutes_into_session"] = minute
                return result

            # NY open: 13:00 UTC
            if hour == 13 and minute < wait_minutes:
                result["allow"]  = False
                result["reason"] = f"NY open trap zone — {wait_minutes - minute} minutes remaining (wait {wait_minutes}min after open)"
                result["minutes_into_session"] = minute
                return result

            # Also check ATR expansion at opens
            result["allow"]  = True
            result["reason"] = "Past session open trap zone — safe to trade"

        except Exception as e:
            result["allow"]  = True
            result["reason"] = f"Volatility filter error: {e}"
        return result

    def _get_evolved_wait_minutes(self) -> int:
        try:
            memory = load_memory("volatility_filter_evolution", {"wait_minutes": 15})
            return int(memory.get("wait_minutes", 15))
        except Exception:
            return 15

    def evolve(self, minutes_into_session: int, outcome: str):
        """
        Self-evolving: learns optimal wait time.
        If trades at minute 10 keep losing → extend wait to 15
        If trades at minute 5 are winning → reduce wait to 5
        """
        try:
            memory = load_memory("volatility_filter_evolution", {"wait_minutes": 15, "samples": []})
            samples = memory.get("samples", [])
            samples.append({
                "minutes": minutes_into_session,
                "outcome": outcome,
                "time": datetime.now(timezone.utc).isoformat()
            })
            samples = samples[-100:]

            if len(samples) >= 20:
                wait = memory["wait_minutes"]
                early = [s for s in samples if s["minutes"] < wait]
                late  = [s for s in samples if s["minutes"] >= wait]

                if len(early) >= 8 and len(late) >= 8:
                    early_win = sum(1 for s in early if s["outcome"] == "WIN") / len(early)
                    late_win  = sum(1 for s in late  if s["outcome"] == "WIN") / len(late)
                    old = memory["wait_minutes"]
                    if late_win > early_win + 0.15:
                        memory["wait_minutes"] = min(30, memory["wait_minutes"] + 5)
                    elif early_win > late_win + 0.15:
                        memory["wait_minutes"] = max(5, memory["wait_minutes"] - 5)
                    if memory["wait_minutes"] != old:
                        print(f"  [VolatilityFilter] Self-evolved wait: {old}min → {memory['wait_minutes']}min")

            memory["samples"] = samples
            save_memory("volatility_filter_evolution", memory)
        except Exception as e:
            print(f"  [VolatilityFilter] Evolution error: {e}")
