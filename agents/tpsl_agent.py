"""
Agent 17 — TP/SL Agent
Every one of the 37 strategies in strategies/strategy_library.py computed
its own stop-loss/take-profit as a fixed ATR multiplier (or fixed R:R)
baked directly into get_signal() — entry/direction logic and risk-sizing
logic were fused together, so no strategy's stop or target distance ever
adapted no matter how many real trades closed against it. This agent
takes over that decision for every library-selected trade: it computes
SL/TP from ATR using multipliers that self-evolve per (strategy, regime)
from real outcomes, the same pattern every other self-tuning piece of
this bot already uses, and its result overrides whatever sl/tp the
originating strategy proposed.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory

DEFAULT_SL_ATR = 1.5
DEFAULT_TP_ATR = 3.0   # 2:1 reward:risk baseline
MIN_SL_ATR, MAX_SL_ATR = 0.8, 3.0
MIN_TP_ATR, MAX_TP_ATR = 1.5, 6.0
MIN_SAMPLES_TO_EVOLVE = 15


class TPSLAgent:
    name = "TPSL_AGENT"

    def decide(self, strategy_name: str, regime: str, direction: str,
               entry: float, atr: float) -> dict:
        key = self._key(strategy_name, regime)
        params = self._get_evolved_params(key)
        sl_mult = params["sl_mult"]
        tp_mult = params["tp_mult"]

        if atr <= 0:
            atr = entry * 0.001  # degenerate fallback — keeps risk distance non-zero

        sign = 1 if direction == "LONG" else -1
        sl = entry - sign * atr * sl_mult
        tp = entry + sign * atr * tp_mult
        rr = round(tp_mult / sl_mult, 2) if sl_mult else 0.0

        return {"sl": sl, "tp": tp, "rr": rr,
                "sl_mult": sl_mult, "tp_mult": tp_mult, "key": key}

    def _key(self, strategy_name: str, regime: str) -> str:
        return f"{strategy_name}:{regime}"

    def _get_evolved_params(self, key: str) -> dict:
        try:
            memory = load_memory("tpsl_evolution", {})
            entry = memory.get(key, {})
            return {
                "sl_mult": float(entry.get("sl_mult", DEFAULT_SL_ATR)),
                "tp_mult": float(entry.get("tp_mult", DEFAULT_TP_ATR)),
            }
        except Exception:
            return {"sl_mult": DEFAULT_SL_ATR, "tp_mult": DEFAULT_TP_ATR}

    def evolve(self, key: str, outcome: str):
        """
        Called when a trade this agent priced closes. Records the outcome
        against whatever sl_mult/tp_mult is currently active for this
        (strategy, regime) key — the same values decide() would have
        handed out for a trade opened right now, which is what set this
        one's stop/target. Once enough recent samples exist, nudges the
        multipliers based on the real win rate: persistently losing widens
        the stop (fewer setups stopped out by normal noise), persistently
        winning tightens the stop and extends the target (bank more reward
        per winner instead of leaving it on the table).
        """
        try:
            memory = load_memory("tpsl_evolution", {})
            entry = memory.get(key, {"sl_mult": DEFAULT_SL_ATR, "tp_mult": DEFAULT_TP_ATR, "samples": []})
            samples = entry.get("samples", [])
            samples.append({"sl_mult": entry["sl_mult"], "tp_mult": entry["tp_mult"], "outcome": outcome,
                             "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]
            entry["samples"] = samples

            if len(samples) >= MIN_SAMPLES_TO_EVOLVE:
                recent = samples[-MIN_SAMPLES_TO_EVOLVE:]
                win_rate = sum(1 for s in recent if s["outcome"] == "WIN") / len(recent)
                old_sl, old_tp = entry["sl_mult"], entry["tp_mult"]

                if win_rate < 0.35:
                    entry["sl_mult"] = min(MAX_SL_ATR, round(old_sl + 0.1, 2))
                elif win_rate > 0.55:
                    entry["tp_mult"] = min(MAX_TP_ATR, round(old_tp + 0.2, 2))
                    entry["sl_mult"] = max(MIN_SL_ATR, round(old_sl - 0.05, 2))

                if entry["sl_mult"] != old_sl or entry["tp_mult"] != old_tp:
                    print(f"  [TPSLAgent] Self-evolved {key}: SL {old_sl}->{entry['sl_mult']} ATR, "
                          f"TP {old_tp}->{entry['tp_mult']} ATR (win_rate={win_rate*100:.0f}% over {len(recent)})")

            memory[key] = entry
            save_memory("tpsl_evolution", memory)
        except Exception as e:
            print(f"  [TPSLAgent] Evolution error: {e}")

    def get_stats(self) -> dict:
        try:
            memory = load_memory("tpsl_evolution", {})
            result = []
            for key, entry in memory.items():
                samples = entry.get("samples", [])
                completed = [s for s in samples if s.get("outcome")]
                wins = sum(1 for s in completed if s["outcome"] == "WIN")
                result.append({
                    "key": key,
                    "sl_mult": entry.get("sl_mult", DEFAULT_SL_ATR),
                    "tp_mult": entry.get("tp_mult", DEFAULT_TP_ATR),
                    "trades": len(completed), "wins": wins,
                    "win_rate": round(wins / len(completed) * 100, 1) if completed else 0,
                })
            return {"tpsl": sorted(result, key=lambda x: -x["trades"])}
        except Exception as e:
            return {"tpsl": [], "error": str(e)}
