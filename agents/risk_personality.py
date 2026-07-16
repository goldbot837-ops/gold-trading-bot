"""
Humanoid Layer 2 — Adaptive Risk Personality
Adopts one of several risk "personalities" from real ATR/ADX readings —
mirrors how an experienced trader adjusts stop width, size, and target
management to actual current conditions instead of trading every regime
identically:
  - STAY_OUT (ADX below the choppy threshold): no trade regardless of
    signal quality — a choppy market chews up even good setups.
  - CONSERVATIVE (ATR above the high-volatility threshold): wider stops
    (2x ATR), smaller size (0.5x), stronger confluence required.
  - AGGRESSIVE (ADX above the trending threshold): trail stops, let
    winners run to 3R instead of a fixed target.
  - NORMAL: none of the above — standard sizing/stops.
Re-evaluated at most every 30 minutes (cached in bot_memory) since ATR/
ADX are slow-moving H1 measures — flipping personality every 5-minute
cycle would be noise, not adaptation.
Self-evolving: tracks realized win rate per personality mode and nudges
the ATR/ADX thresholds toward whichever boundary actually separated
winners from losers historically.
"""
from datetime import datetime, timezone, timedelta
from database import load_memory, save_memory
from strategies.strategy_library import get_atr
from regime_detector import compute_adx


class RiskPersonalityAgent:
    name = "RISK_PERSONALITY"

    REFRESH_MINUTES = 30
    DEFAULT_ATR_CONSERVATIVE = 20.0
    DEFAULT_ADX_CHOPPY = 20.0
    DEFAULT_ADX_TRENDING = 25.0

    def analyze(self, df_1h) -> dict:
        try:
            memory = load_memory("risk_personality_state", {})
            last_time = memory.get("time")
            if last_time:
                try:
                    last_dt = datetime.fromisoformat(last_time)
                    if datetime.now(timezone.utc) - last_dt < timedelta(minutes=self.REFRESH_MINUTES):
                        return memory
                except Exception:
                    pass

            if df_1h is None or len(df_1h) < 20:
                return self._finalize("NORMAL", 1.0, 1.0, True, "Insufficient H1 data — defaulting to normal")

            atr = get_atr(df_1h)
            adx = float(compute_adx(df_1h).iloc[-1])
            th = self._get_evolved_thresholds()

            if adx < th["adx_choppy"]:
                return self._finalize(
                    "STAY_OUT", 0.0, 1.0, False,
                    f"ADX {adx:.1f} < {th['adx_choppy']:.0f} — choppy market, staying out entirely",
                    atr=atr, adx=adx)

            if atr > th["atr_conservative"]:
                return self._finalize(
                    "CONSERVATIVE", 0.5, 2.0, True,
                    f"ATR ${atr:.2f} > ${th['atr_conservative']:.2f} — high volatility: wider stops, smaller size, stronger confluence required",
                    atr=atr, adx=adx, extra_confluence_required=True)

            if adx >= th["adx_trending"]:
                return self._finalize(
                    "AGGRESSIVE", 1.0, 1.0, True,
                    f"ADX {adx:.1f} >= {th['adx_trending']:.0f} — trending market: trailing stops, letting winners run to 3R",
                    atr=atr, adx=adx, trail_stops=True, let_winners_run_to_r=3.0)

            return self._finalize(
                "NORMAL", 1.0, 1.0, True,
                f"ADX {adx:.1f}, ATR ${atr:.2f} — normal conditions",
                atr=atr, adx=adx)
        except Exception as e:
            return self._finalize("NORMAL", 1.0, 1.0, True, f"Risk personality error: {e} — defaulting to normal")

    def _finalize(self, mode, size_mult, sl_mult, trade_allowed, reason, atr=None, adx=None, **extra):
        result = {
            "mode": mode, "size_multiplier": size_mult, "sl_atr_multiplier": sl_mult,
            "trade_allowed": trade_allowed, "reason": reason,
            "atr": round(atr, 2) if atr is not None else None,
            "adx": round(adx, 1) if adx is not None else None,
            "time": datetime.now(timezone.utc).isoformat(),
        }
        result.update(extra)
        try:
            save_memory("risk_personality_state", result)
        except Exception:
            pass
        return result

    def _get_evolved_thresholds(self) -> dict:
        defaults = {
            "atr_conservative": self.DEFAULT_ATR_CONSERVATIVE,
            "adx_choppy": self.DEFAULT_ADX_CHOPPY,
            "adx_trending": self.DEFAULT_ADX_TRENDING,
        }
        try:
            memory = load_memory("risk_personality_evolution", defaults)
            return {k: float(memory.get(k, v)) for k, v in defaults.items()}
        except Exception:
            return defaults

    def evolve(self, mode: str, outcome: str):
        """Tracks realized win rate per personality mode; nudges thresholds
        toward whichever boundary actually separated winners from losers."""
        try:
            memory = load_memory("risk_personality_evolution", {
                "atr_conservative": self.DEFAULT_ATR_CONSERVATIVE,
                "adx_choppy": self.DEFAULT_ADX_CHOPPY,
                "adx_trending": self.DEFAULT_ADX_TRENDING,
                "samples": {},
            })
            samples = memory.get("samples", {})
            bucket = samples.setdefault(mode, {"wins": 0, "trades": 0})
            bucket["trades"] += 1
            if outcome == "WIN":
                bucket["wins"] += 1
            memory["samples"] = samples

            conservative = samples.get("CONSERVATIVE", {"wins": 0, "trades": 0})
            aggressive = samples.get("AGGRESSIVE", {"wins": 0, "trades": 0})
            normal = samples.get("NORMAL", {"wins": 0, "trades": 0})

            if conservative["trades"] >= 10 and normal["trades"] >= 10:
                cons_wr = conservative["wins"] / conservative["trades"]
                norm_wr = normal["wins"] / normal["trades"]
                old = memory["atr_conservative"]
                if cons_wr > norm_wr + 0.15:
                    memory["atr_conservative"] = max(10.0, memory["atr_conservative"] - 1.0)
                elif norm_wr > cons_wr + 0.15:
                    memory["atr_conservative"] = min(35.0, memory["atr_conservative"] + 1.0)
                if memory["atr_conservative"] != old:
                    print(f"  [RiskPersonality] Self-evolved ATR conservative threshold: {old} -> {memory['atr_conservative']}")

            if aggressive["trades"] >= 10 and normal["trades"] >= 10:
                agg_wr = aggressive["wins"] / aggressive["trades"]
                norm_wr = normal["wins"] / normal["trades"]
                old = memory["adx_trending"]
                if agg_wr > norm_wr + 0.15:
                    memory["adx_trending"] = max(20.0, memory["adx_trending"] - 1.0)
                elif norm_wr > agg_wr + 0.15:
                    memory["adx_trending"] = min(35.0, memory["adx_trending"] + 1.0)
                if memory["adx_trending"] != old:
                    print(f"  [RiskPersonality] Self-evolved ADX trending threshold: {old} -> {memory['adx_trending']}")

            save_memory("risk_personality_evolution", memory)
        except Exception as e:
            print(f"  [RiskPersonality] Evolution error: {e}")
