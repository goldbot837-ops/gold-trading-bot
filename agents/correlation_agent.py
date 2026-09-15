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
from datetime import datetime, timezone, timedelta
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

    # ── Humanoid Layer 4: real-time inter-market reasoning ──────────
    # A genuinely different signal than the DXY hard-gate above: that
    # gate uses a ~5-hour window and a self-evolved threshold tuned from
    # trade outcomes. This is a strict, literal 1-HOUR (2 consecutive
    # 1h-interval bars) reading across four assets, combined into a
    # single conviction multiplier — cached 5 minutes since re-fetching
    # four tickers every orchestrator cycle (every 5 min anyway) would
    # be redundant network calls for data that can't have changed.
    INTER_MARKET_CACHE_MINUTES = 5
    DXY_1H_THRESHOLD = 0.5      # % — rising this much in 1h reduces LONG conviction 40%
    US10Y_1H_THRESHOLD = 0.3    # % — rising this much in 1h reduces LONG conviction 30%
    SILVER_DIVERGENCE_THRESHOLD = 0.5   # % — gold/silver diverging by this flags a fake move
    SPX_CRASH_1H_THRESHOLD = 1.0        # % — S&P crashing this much in 1h boosts gold safe-haven score 50%

    def get_inter_market_score(self, signal_direction: str, gold_price_change_pct: float = 0.0) -> dict:
        """
        Real multi-asset read: DXY, US10Y yields (^TNX), Silver (SI=F),
        S&P500 (^GSPC) — each a genuine, independently fetched Yahoo
        Finance series, no fabricated correlations. Combines all four
        into a single inter-market conviction multiplier that scales
        position size / entry threshold, per spec:
          - DXY up > 0.5%/1h  -> LONG conviction x0.6 (-40%)
          - US10Y up > 0.3%/1h -> LONG conviction x0.7 (-30%)
          - Silver diverging > 0.5% from gold -> flags fake_move, x0.85
          - S&P500 down > 1%/1h -> safe-haven boost, LONG conviction x1.5
        SHORT trades get the mirrored treatment (a falling DXY/yields
        hurts SHORT conviction the same way a rising one hurts LONG).
        """
        try:
            cached = load_memory("inter_market_score", {})
            cached_time = cached.get("time")
            if cached_time:
                try:
                    if datetime.now(timezone.utc) - datetime.fromisoformat(cached_time) < timedelta(minutes=self.INTER_MARKET_CACHE_MINUTES):
                        return self._apply_direction(cached, signal_direction)
                except Exception:
                    pass

            import yfinance as yf

            def change_1h(ticker):
                df = yf.download(ticker, period="5d", interval="1h", auto_adjust=True, progress=False)
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                df = df.dropna()
                if len(df) < 2:
                    return None
                close = df["Close"].values
                return round(float((close[-1] - close[-2]) / close[-2] * 100), 3)

            dxy_1h = change_1h("DX-Y.NYB")
            us10y_1h = change_1h("^TNX")
            silver_1h = change_1h("SI=F")
            spx_1h = change_1h("^GSPC")

            silver_divergence = False
            if silver_1h is not None:
                # Divergence: gold and silver moved opposite directions by
                # more than the threshold — a real SMT-style warning flag.
                if abs(silver_1h - gold_price_change_pct) > self.SILVER_DIVERGENCE_THRESHOLD and \
                   (silver_1h > 0) != (gold_price_change_pct > 0):
                    silver_divergence = True

            result = {
                "dxy_1h_change": dxy_1h, "us10y_1h_change": us10y_1h,
                "silver_1h_change": silver_1h, "spx_1h_change": spx_1h,
                "silver_divergence": silver_divergence,
                "time": datetime.now(timezone.utc).isoformat(),
            }
            save_memory("inter_market_score", result)
            return self._apply_direction(result, signal_direction)
        except Exception as e:
            return {"dxy_1h_change": None, "us10y_1h_change": None, "silver_1h_change": None,
                    "spx_1h_change": None, "silver_divergence": False,
                    "conviction_multiplier": 1.0, "score": 50,
                    "reason": f"Inter-market check error: {e} — neutral", "flags": []}

    def _apply_direction(self, base: dict, signal_direction: str) -> dict:
        """Turns the raw asset readings into a directional conviction
        multiplier for the specific trade direction being evaluated."""
        mult = 1.0
        flags = []
        sign = 1 if signal_direction == "LONG" else -1

        dxy = base.get("dxy_1h_change")
        if dxy is not None and dxy * sign > self.DXY_1H_THRESHOLD:
            mult *= 0.6
            flags.append(f"DXY {'rising' if sign > 0 else 'falling'} {abs(dxy):.2f}%/1h against {signal_direction} (-40%)")

        us10y = base.get("us10y_1h_change")
        if us10y is not None and us10y * sign > self.US10Y_1H_THRESHOLD:
            mult *= 0.7
            flags.append(f"US10Y yields {'rising' if sign > 0 else 'falling'} {abs(us10y):.2f}%/1h against {signal_direction} (-30%)")

        if base.get("silver_divergence"):
            mult *= 0.85
            flags.append("Gold/Silver diverging >0.5% — potential fake move (-15%)")

        spx = base.get("spx_1h_change")
        if spx is not None and spx <= -self.SPX_CRASH_1H_THRESHOLD and signal_direction == "LONG":
            mult *= 1.5
            flags.append(f"S&P500 down {abs(spx):.2f}%/1h — safe-haven flows favor gold LONG (+50%)")

        result = dict(base)
        result["conviction_multiplier"] = round(mult, 3)
        result["score"] = round(min(100, max(0, 50 * mult)))
        result["flags"] = flags
        result["reason"] = "; ".join(flags) if flags else "No significant inter-market signal"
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
