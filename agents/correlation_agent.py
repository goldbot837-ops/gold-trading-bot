"""
Agent 10 — Correlation Agent
Checks DXY (dollar index) and Gold correlation before every trade — real
traders never go LONG gold when the dollar is surging. This is the one
hard gate here (self-evolving threshold, well-established relationship).

Also reports Silver, Oil, and VIX context — advisory only, never a hard
block. Unlike DXY-gold (tight, well-established inverse relationship),
these three are real but weaker/more situational:
- Silver: the closest analog (another precious metal, similar drivers),
  used to flag SMT-style divergence — if gold and silver are moving in
  opposite directions, that's worth knowing even though it isn't reliable
  enough to hard-block a trade.
- Oil: not a clean, reliable directional relationship with gold (can
  reflect inflation expectations OR risk-off, which pull gold in opposite
  directions) — reported as context only.
- VIX: a real but imperfect safe-haven signal — rising VIX often supports
  gold, but not in acute liquidity crises where everything sells off for
  cash, so it's reported, not enforced.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory


class CorrelationAgent:
    name = "CORRELATION_AGENT"

    def analyze(self, signal_direction: str) -> dict:
        result = {"confirmed": True, "dxy_bias": "NEUTRAL", "reason": "", "dxy_change": 0,
                  "silver_bias": "NEUTRAL", "silver_change": 0,
                  "oil_trend": "NEUTRAL", "oil_change": 0,
                  "vix_bias": "NEUTRAL", "vix_change": 0}
        try:
            import yfinance as yf
            dxy = yf.download("DX-Y.NYB", period="5d", interval="1h", auto_adjust=True, progress=False)
            if isinstance(dxy.columns, pd.MultiIndex):
                dxy.columns = dxy.columns.get_level_values(0)
            dxy = dxy.dropna()

            if len(dxy) < 5:
                result["reason"] = "DXY data unavailable — not blocking"
            else:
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

            self._add_context(result, signal_direction)

        except Exception as e:
            result["reason"] = f"Correlation check error: {e} — not blocking"
        return result

    def _add_context(self, result: dict, signal_direction: str):
        """Advisory-only Silver/Oil/VIX context — never touches result['confirmed']."""
        import yfinance as yf

        def pct_change(ticker):
            df = yf.download(ticker, period="5d", interval="1h", auto_adjust=True, progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.dropna()
            if len(df) < 5:
                return None
            close = df["Close"].values
            return round(float((close[-1] - close[-5]) / close[-5] * 100), 3)

        try:
            silver_change = pct_change("SI=F")
            if silver_change is not None:
                result["silver_change"] = silver_change
                gold_direction_bias = "BULLISH" if signal_direction == "LONG" else "BEARISH"
                silver_direction = "BULLISH" if silver_change > 0.3 else ("BEARISH" if silver_change < -0.3 else "NEUTRAL")
                if silver_direction != "NEUTRAL" and silver_direction != gold_direction_bias:
                    result["silver_bias"] = "DIVERGENCE"
                elif silver_direction == gold_direction_bias:
                    result["silver_bias"] = "ALIGNED"
        except Exception:
            pass

        try:
            oil_change = pct_change("CL=F")
            if oil_change is not None:
                result["oil_change"] = oil_change
                result["oil_trend"] = "RISING" if oil_change > 0.5 else ("FALLING" if oil_change < -0.5 else "FLAT")
        except Exception:
            pass

        try:
            vix_change = pct_change("^VIX")
            if vix_change is not None:
                result["vix_change"] = vix_change
                result["vix_bias"] = "RISK_OFF" if vix_change > 5 else ("RISK_ON" if vix_change < -5 else "NEUTRAL")
        except Exception:
            pass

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
