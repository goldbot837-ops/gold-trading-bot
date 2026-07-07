"""
Strategy Selector Agent
Analyzes current XAUUSD market conditions and selects
the single best strategy from the library of 20.
Can temporarily override paused strategies if conditions are ideal.
Self-evolving: learns which strategy wins in which conditions.
"""

from datetime import datetime, timezone, timedelta
from database import load_memory, save_memory
from strategies.strategy_library import ALL_STRATEGIES, STRATEGY_MAP


class StrategySelectorAgent:
    name = "STRATEGY_SELECTOR"

    def select(self, regime: str, session: str, adx: float,
               mtf_bias: str, dxy_bias: str, weekly_bias: str,
               volume_ratio: float) -> dict:
        """
        Scores all 20 strategies against current conditions.
        Returns the single best strategy to run right now.
        """
        scores = []

        for strategy in ALL_STRATEGIES:
            score = self._score_strategy(
                strategy, regime, session, adx,
                mtf_bias, dxy_bias, weekly_bias, volume_ratio
            )
            scores.append({
                "name":     strategy.name,
                "strategy": strategy,
                "score":    score,
            })

        scores.sort(key=lambda x: x["score"], reverse=True)
        best = scores[0]

        # Check if best strategy is paused
        paused = load_memory("paused_strategies", {})
        if best["name"] in paused and best["score"] >= 80:
            # Conditions are so ideal — temporarily override pause
            pause_info = paused[best["name"]]
            paused_at  = datetime.fromisoformat(pause_info.get("paused_at", "2000-01-01T00:00:00"))
            if paused_at.tzinfo is None:
                paused_at = paused_at.replace(tzinfo=timezone.utc)
            hours_paused = (datetime.now(timezone.utc) - paused_at).total_seconds() / 3600

            if hours_paused >= 24:
                print(f"  [StrategySelector] Temporarily overriding pause on {best['name']} — score {best['score']}/100 (ideal conditions)")
                save_memory("strategy_selector_override", {
                    "strategy": best["name"],
                    "overridden_at": datetime.now(timezone.utc).isoformat(),
                    "score": best["score"],
                    "expires_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
                })
            else:
                # Not paused long enough — pick second best non-paused
                for s in scores[1:]:
                    if s["name"] not in paused:
                        best = s
                        break

        # Record selection for self-evolution
        self._record_selection(best["name"], regime, session, best["score"])

        print(f"  [StrategySelector] Selected: {best['name']} (score {best['score']}/100)")
        print(f"  [StrategySelector] Top 3: {[(s['name'], s['score']) for s in scores[:3]]}")

        return {
            "strategy_name": best["name"],
            "strategy_obj":  best["strategy"],
            "score":         best["score"],
            "all_scores":    [(s["name"], s["score"]) for s in scores],
        }

    def _score_strategy(self, strategy, regime, session, adx,
                        mtf_bias, dxy_bias, weekly_bias, volume_ratio) -> int:
        score = 0
        ideal = strategy.ideal_conditions

        # Regime match (30 points)
        if regime in ideal.get("regime", []):
            score += 30
        elif regime == "UNKNOWN":
            score += 15

        # Session match (25 points)
        if session in ideal.get("session", []):
            score += 25

        # ADX requirement (15 points)
        min_adx = ideal.get("min_adx", 0)
        if adx >= min_adx:
            score += 15
        elif adx >= min_adx * 0.8:
            score += 8

        # MTF bias alignment (15 points)
        if mtf_bias in ["BULLISH", "BEARISH"]:
            score += 15
        elif mtf_bias == "NEUTRAL":
            score += 7

        # Historical win rate bonus (15 points)
        evolution = load_memory("strategy_selector_evolution", {})
        key = f"{strategy.name}:{regime}:{session}"
        history = evolution.get(key, {"wins": 0, "trades": 0})
        if history["trades"] >= 5:
            win_rate = history["wins"] / history["trades"]
            score += int(win_rate * 15)

        return min(100, score)

    def _record_selection(self, strategy_name: str, regime: str, session: str, score: int):
        try:
            selections = load_memory("strategy_selector_history", [])
            selections.append({
                "strategy": strategy_name,
                "regime":   regime,
                "session":  session,
                "score":    score,
                "time":     datetime.now(timezone.utc).isoformat(),
                "outcome":  None,
            })
            selections = selections[-500:]
            save_memory("strategy_selector_history", selections)
        except Exception as e:
            print(f"  [StrategySelector] Record error: {e}")

    def record_outcome(self, strategy_name: str, regime: str,
                       session: str, outcome: str):
        """Called when a trade closes — updates win rate per strategy+condition."""
        try:
            evolution = load_memory("strategy_selector_evolution", {})
            key = f"{strategy_name}:{regime}:{session}"
            if key not in evolution:
                evolution[key] = {"wins": 0, "trades": 0}
            evolution[key]["trades"] += 1
            if outcome == "WIN":
                evolution[key]["wins"] += 1
            save_memory("strategy_selector_evolution", evolution)

            # Update selection history outcome
            history = load_memory("strategy_selector_history", [])
            for h in reversed(history):
                if h["strategy"] == strategy_name and h["outcome"] is None:
                    h["outcome"] = outcome
                    break
            save_memory("strategy_selector_history", history)

            print(f"  [StrategySelector] Recorded {outcome} for {strategy_name} in {regime}/{session}")
        except Exception as e:
            print(f"  [StrategySelector] Outcome error: {e}")

    def get_stats(self) -> dict:
        """Returns performance stats per strategy for dashboard."""
        try:
            evolution = load_memory("strategy_selector_evolution", {})
            stats = {}
            for key, data in evolution.items():
                parts = key.split(":")
                if len(parts) >= 2:
                    strat = parts[0]
                    if strat not in stats:
                        stats[strat] = {"wins": 0, "trades": 0}
                    stats[strat]["wins"]   += data["wins"]
                    stats[strat]["trades"] += data["trades"]
            result = []
            for strat, data in stats.items():
                wr = (data["wins"] / data["trades"] * 100) if data["trades"] > 0 else 0
                result.append({
                    "strategy": strat,
                    "trades":   data["trades"],
                    "wins":     data["wins"],
                    "win_rate": round(wr, 1),
                })
            return {"strategies": sorted(result, key=lambda x: x["win_rate"], reverse=True)}
        except Exception as e:
            return {"strategies": [], "error": str(e)}
