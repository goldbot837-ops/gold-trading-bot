"""
Agent 2 — Market Analysis Agent
Analyzes gold market structure using SMC/ICT concepts.
Detects: trend direction, key levels, FVGs, Order Blocks.
Completely free — pure price action math.
Self-evolving: tracks which trend regimes actually win from outcomes.
"""

import pandas as pd
import numpy as np
from datetime import datetime, timezone
from database import load_memory, save_memory


class MarketAgent:
    name = "MARKET_AGENT"

    def analyze(self, df_1h: pd.DataFrame, df_5m: pd.DataFrame) -> dict:
        """
        Returns full market structure analysis.
        """
        result = {
            "bias": "NEUTRAL",
            "trend": "UNKNOWN",
            "key_levels": {},
            "fvgs": [],
            "order_blocks": [],
            "reason": ""
        }

        if df_1h is None or len(df_1h) < 50:
            result["reason"] = "Insufficient 1H data"
            return result

        # Market structure bias from 1H
        closes = df_1h["Close"].values
        highs  = df_1h["High"].values
        lows   = df_1h["Low"].values

        ema20  = pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1]
        ema50  = pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1]
        price  = float(closes[-1])

        if price > ema20 > ema50:
            result["bias"]  = "BULLISH"
            result["trend"] = "UPTREND"
        elif price < ema20 < ema50:
            result["bias"]  = "BEARISH"
            result["trend"] = "DOWNTREND"
        else:
            result["bias"]  = "NEUTRAL"
            result["trend"] = "RANGING"

        # Key levels
        result["key_levels"] = {
            "current_price": round(price, 2),
            "ema20": round(float(ema20), 2),
            "ema50": round(float(ema50), 2),
            "recent_high": round(float(max(highs[-20:])), 2),
            "recent_low":  round(float(min(lows[-20:])), 2),
        }

        # FVG detection on 1H
        result["fvgs"] = self._find_fvgs(df_1h)

        # Order blocks on 1H
        result["order_blocks"] = self._find_order_blocks(df_1h)

        result["reason"] = (
            f"Price ${price:.2f} | EMA20 ${ema20:.1f} | EMA50 ${ema50:.1f} | "
            f"Bias: {result['bias']} | {len(result['fvgs'])} FVGs | "
            f"{len(result['order_blocks'])} Order Blocks"
        )

        return result

    def _find_fvgs(self, df: pd.DataFrame, lookback: int = 20) -> list:
        fvgs = []
        data = df.iloc[-lookback:]
        for i in range(len(data) - 2):
            c1 = data.iloc[i]
            c3 = data.iloc[i + 2]
            # Bullish FVG
            if float(c1["High"]) < float(c3["Low"]):
                fvgs.append({
                    "type": "BULLISH",
                    "high": round(float(c3["Low"]), 2),
                    "low":  round(float(c1["High"]), 2),
                })
            # Bearish FVG
            elif float(c1["Low"]) > float(c3["High"]):
                fvgs.append({
                    "type": "BEARISH",
                    "high": round(float(c1["Low"]), 2),
                    "low":  round(float(c3["High"]), 2),
                })
        return fvgs[-3:] if fvgs else []

    def _find_order_blocks(self, df: pd.DataFrame, lookback: int = 20) -> list:
        obs = []
        data = df.iloc[-lookback:]
        closes = data["Close"].values
        for i in range(1, len(data) - 1):
            # Bullish OB: last bearish candle before a strong bullish move
            if (float(data.iloc[i]["Close"]) < float(data.iloc[i]["Open"]) and
                    float(data.iloc[i+1]["Close"]) > float(data.iloc[i]["High"])):
                obs.append({
                    "type": "BULLISH_OB",
                    "high": round(float(data.iloc[i]["High"]), 2),
                    "low":  round(float(data.iloc[i]["Low"]), 2),
                })
            # Bearish OB: last bullish candle before a strong bearish move
            elif (float(data.iloc[i]["Close"]) > float(data.iloc[i]["Open"]) and
                    float(data.iloc[i+1]["Close"]) < float(data.iloc[i]["Low"])):
                obs.append({
                    "type": "BEARISH_OB",
                    "high": round(float(data.iloc[i]["High"]), 2),
                    "low":  round(float(data.iloc[i]["Low"]), 2),
                })
        return obs[-3:] if obs else []

    def trust_score(self, trend: str) -> float:
        """Self-evolved win-rate trust for a given trend regime (0-1, default 0.5)."""
        try:
            memory = load_memory("market_agent_evolution", {"trend_trust": {}})
            return float(memory.get("trend_trust", {}).get(trend, 0.5))
        except Exception:
            return 0.5

    def evolve(self, trend: str, bias: str, outcome: str):
        """
        Self-evolution: tracks win rate per trend regime (UPTREND/DOWNTREND/RANGING).
        Other agents (Orchestrator's vote, QualityScorer) can read trust_score()
        to discount structure calls that have been unreliable recently.
        """
        try:
            memory = load_memory("market_agent_evolution", {"trend_trust": {}, "samples": []})
            samples = memory.get("samples", [])
            samples.append({
                "trend": trend, "bias": bias, "outcome": outcome,
                "time": datetime.now(timezone.utc).isoformat()
            })
            samples = samples[-150:]

            if len(samples) >= 20:
                trend_trust = memory.get("trend_trust", {})
                for t in set(s["trend"] for s in samples):
                    t_samples = [s for s in samples if s["trend"] == t]
                    if len(t_samples) >= 8:
                        wr = sum(1 for s in t_samples if s["outcome"] == "WIN") / len(t_samples)
                        old = trend_trust.get(t)
                        trend_trust[t] = round(wr, 2)
                        if old != trend_trust[t]:
                            print(f"  [MarketAgent] Self-evolved trust for {t}: {wr:.0%} win rate ({len(t_samples)} samples)")
                memory["trend_trust"] = trend_trust

            memory["samples"] = samples
            save_memory("market_agent_evolution", memory)
        except Exception as e:
            print(f"  [MarketAgent] Evolution error: {e}")
