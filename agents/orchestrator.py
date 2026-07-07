"""
Agent 5 — Orchestrator Agent
Coordinates all agents and makes the final trading decision.
Combines: News bias + Market structure + SMC signal + Risk validation
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents.news_agent import NewsAgent
from agents.market_agent import MarketAgent
from agents.risk_agent import RiskAgent
from agents.agent_memory import (
    record_agent_signal, get_agent_confidence_multiplier
)
from agents.volume_agent import VolumeAgent
from agents.mtf_agent import MTFAgent
from agents.correlation_agent import CorrelationAgent
from agents.weekly_bias_agent import WeeklyBiasAgent
from agents.volatility_filter_agent import VolatilityFilterAgent
from agents.psychology_agent import PsychologyAgent
from agents.market_conditions_agent import MarketConditionsAgent
from agents.quality_scorer import TradeQualityScorer
from agents.strategy_selector_agent import StrategySelectorAgent


class Orchestrator:
    name = "ORCHESTRATOR"

    def __init__(self):
        self.news_agent   = NewsAgent()
        self.market_agent = MarketAgent()
        self.risk_agent   = RiskAgent()
        self.volume_agent     = VolumeAgent()
        self.mtf_agent        = MTFAgent()
        self.correlation_agent = CorrelationAgent()
        self.weekly_bias_agent = WeeklyBiasAgent()
        self.volatility_filter    = VolatilityFilterAgent()
        self.psychology_agent     = PsychologyAgent()
        self.market_conditions    = MarketConditionsAgent()
        self.quality_scorer       = TradeQualityScorer()
        self.strategy_selector    = StrategySelectorAgent()

    def run(self, df_1h, df_5m, portfolio_value: float = 10000.0) -> dict:
        """
        Runs all agents in sequence and returns final decision.
        Downloads ALL timeframe data ONCE at the start and reuses across agents.
        """
        print(f"\n[Orchestrator] Running all agents...")

        # Download all extra timeframes ONCE here — never again inside individual agents
        import yfinance as yf
        import pandas as pd
        try:
            df_daily = yf.download("GC=F", period="1y", interval="1d", auto_adjust=True, progress=False)
            df_4h    = yf.download("GC=F", period="60d", interval="4h", auto_adjust=True, progress=False)
            for df in [df_daily, df_4h]:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
            df_daily = df_daily.dropna()
            df_4h    = df_4h.dropna()
            print(f"  [Orchestrator] Data loaded: Daily={len(df_daily)}bars 4H={len(df_4h)}bars 1H={len(df_1h)}bars 5M={len(df_5m)}bars")
        except Exception as _de:
            print(f"  [Orchestrator] Data download error: {_de}")
            df_daily = df_4h = None

        # Agent 1: News
        news = self.news_agent.analyze()
        print(f"  [NewsAgent]   Bias={news['bias']} | Safe={news['safe_to_trade']} | {news['reason']}")
        news_conditions = {"session": news.get("bias", "NEUTRAL"), "regime": "N/A"}
        news_multiplier = get_agent_confidence_multiplier("NEWS_AGENT", news_conditions)
        print(f"  [NewsAgent]   Confidence multiplier: {news_multiplier:.2f}x (from learned patterns)")

        if not news["safe_to_trade"]:
            return {"action": "SKIP", "reason": f"NewsAgent blocked: {news['reason']}", "agents": {"news": news}}

        # Agent 2: Market structure
        market = self.market_agent.analyze(df_1h, df_5m)
        print(f"  [MarketAgent] Bias={market['bias']} | Trend={market['trend']} | {len(market['fvgs'])} FVGs")

        # Agent 13: Psychology & Drawdown state
        try:
            psychology = self.psychology_agent.analyze(portfolio_value)
            print(f"  [PsychologyAgent] State={psychology['state']} | Size={psychology['size_multiplier']}x | {psychology['reason'][:80]}")
        except Exception as _e:
            print(f"  [PsychologyAgent] Error: {_e} — using defaults")
            psychology = {"state": "CONFIDENT", "size_multiplier": 1.0, "min_rr": 1.5, "min_confluence": 4}

        # Agent 14: Market conditions (spread, liquidity void, session bias)
        try:
            current_px = float(df_5m["Close"].iloc[-1]) if df_5m is not None and len(df_5m) > 0 else 0
            mkt_cond = self.market_conditions.analyze(df_5m, current_px)
            print(f"  [MarketConditions] Allow={mkt_cond['allow']} | {mkt_cond['reason'][:80]}")
            if not mkt_cond["allow"]:
                return {"action": "SKIP", "reason": f"MarketConditions: {mkt_cond['reason']}", "agents": {}}
        except Exception as _e:
            print(f"  [MarketConditions] Error: {_e} — continuing")
            mkt_cond = {"allow": True, "reason": "Error — defaulting to allow"}

        # Agent 10: Correlation check (DXY) — direction unknown yet, just check DXY state
        try:
            correlation = self.correlation_agent.analyze("NONE")
            print(f"  [CorrelationAgent] DXY={correlation['dxy_change']}% | Confirmed={correlation['confirmed']} | {correlation['reason']}")
        except Exception as _e:
            print(f"  [CorrelationAgent] Error: {_e} — skipping")
            correlation = {"confirmed": True, "dxy_change": 0, "reason": "Error — defaulting to allow"}

        # Agent 11: Weekly bias (uses pre-downloaded daily data)
        weekly = self.weekly_bias_agent.analyze(df_daily)
        print(f"  [WeeklyBias]       Bias={weekly['bias']} | Confidence={weekly['confidence']} | {weekly['reason']}")

        # Agent 12: Market open volatility filter
        try:
            vol_filter = self.volatility_filter.analyze()
            print(f"  [VolFilter]        Allow={vol_filter['allow']} | {vol_filter['reason']}")
            if not vol_filter["allow"]:
                return {"action": "SKIP", "reason": f"VolFilter: {vol_filter['reason']}", "agents": {}}
        except Exception as _e:
            print(f"  [VolFilter] Error: {_e} — continuing")
            vol_filter = {"allow": True, "reason": "Error — defaulting to allow"}

        # Agent 7: Volume confirmation
        volume = self.volume_agent.analyze(df_5m)
        print(f"  [VolumeAgent]  Confirmed={volume['confirmed']} | Ratio={volume['volume_ratio']}x | {volume['reason']}")
        if not volume["confirmed"]:
            return {"action": "SKIP", "reason": f"VolumeAgent rejected: {volume['reason']}", "agents": {"news": news, "volume": volume}}

        # Agent 8: MTF confluence (uses pre-downloaded data)
        mtf = self.mtf_agent.analyze(df_daily, df_4h, df_1h, df_5m)
        print(f"  [MTFAgent]     Bias={mtf['bias']} | Score={mtf['score']} | Allow={mtf['allow']} | {mtf['reason']}")
        if not mtf["allow"]:
            return {"action": "SKIP", "reason": f"MTFAgent rejected: {mtf['reason']}", "agents": {"news": news, "volume": volume, "mtf": mtf}}

        # Strategy Selector: pick best strategy for current conditions
        try:
            adx_val = 20.0
            reason_txt = market.get("reason", "")
            if "ADX=" in reason_txt:
                adx_part = reason_txt.split("ADX=")[1].split()[0].rstrip(",)")
                adx_val = float(adx_part)
        except Exception:
            adx_val = 20.0

        selection = self.strategy_selector.select(
            regime=market.get("trend", "UNKNOWN"),
            session=news.get("bias", "NEUTRAL"),
            adx=adx_val,
            mtf_bias=mtf.get("bias", "NEUTRAL"),
            dxy_bias=correlation.get("dxy_bias", "NEUTRAL"),
            weekly_bias=weekly.get("bias", "NEUTRAL"),
            volume_ratio=volume.get("volume_ratio", 1.0),
        )
        print(f"  [StrategySelector] Best strategy: {selection['strategy_name']} (score {selection['score']}/100)")

        # Run selected strategy
        selected_strategy = selection["strategy_obj"]
        signal = selected_strategy.get_signal(df_1h, df_5m, df_4h, df_daily)
        print(f"  [SelectedStrategy] {selection['strategy_name']}: Signal={signal.get('signal','NONE')} | {signal.get('reason','')[:60]}")

        if signal.get("signal") == "NONE":
            return {"action": "SKIP", "reason": f"{selection['strategy_name']}: {signal.get('reason','No signal')}", "agents": {}}

        from strategies.strategy_library import get_session as _get_session
        smc_conditions = {"session": _get_session(), "regime": market.get("trend", "UNKNOWN")}
        smc_multiplier = get_agent_confidence_multiplier("SMC_AGENT", smc_conditions)

        if signal["signal"] == "NONE":
            return {"action": "SKIP", "reason": f"SMCAgent: {signal['reason']}", "agents": {"news": news, "market": market, "signal": signal}}

        # Confluence check: News bias must align with SMC signal
        if news["bias"] != "NEUTRAL":
            if signal["signal"] == "LONG" and news["bias"] == "BEARISH":
                return {"action": "SKIP", "reason": f"SMC says LONG but news is BEARISH — no confluence", "agents": {"news": news, "market": market, "signal": signal}}
            if signal["signal"] == "SHORT" and news["bias"] == "BULLISH":
                return {"action": "SKIP", "reason": f"SMC says SHORT but news is BULLISH — no confluence", "agents": {"news": news, "market": market, "signal": signal}}

        # Market structure alignment
        if signal["signal"] == "LONG" and market["bias"] == "BEARISH":
            print(f"  [Orchestrator] Warning: LONG signal against BEARISH market structure — proceeding with caution")
        if signal["signal"] == "SHORT" and market["bias"] == "BULLISH":
            print(f"  [Orchestrator] Warning: SHORT signal against BULLISH market structure — proceeding with caution")

        # Agent 4: Risk validation
        risk = self.risk_agent.validate(signal, portfolio_value)
        print(f"  [RiskAgent]   Approved={risk['approved']} | {risk['reason']}")

        if not risk["approved"]:
            return {"action": "SKIP", "reason": f"RiskAgent blocked: {risk['reason']}", "agents": {"news": news, "market": market, "signal": signal, "risk": risk}}

        # Score trade quality using all agent results
        try:
            agent_results = {
                "news": news, "market": market, "volume": volume,
                "mtf": mtf, "weekly": weekly, "correlation": correlation,
            }
            quality = self.quality_scorer.score(signal, agent_results)
            print(f"  [QualityScorer]   Score={quality['score']}/100 | Grade={quality['grade']} | Size={quality['size_mult']}x")

            if quality["size_mult"] == 0:
                return {"action": "SKIP", "reason": f"Quality score too low ({quality['score']}/100) — trade not worth taking", "agents": agent_results}

            # Adjust lot size by quality score
            final_lot = round(risk["lot_size"] * quality["size_mult"], 4)
            final_lot = max(0.01, final_lot)
        except Exception as _qe:
            print(f"  [QualityScorer] Error: {_qe} — using default size")
            quality = {"score": 50, "grade": "B DECENT", "size_mult": 1.0}
            final_lot = risk["lot_size"]

        # Apply learned agent confidence multipliers (self-evolving sizing)
        learned_mult = max(0.5, min(1.3, news_multiplier)) * max(0.5, min(1.3, smc_multiplier))
        final_lot = round(final_lot * learned_mult, 4)
        final_lot = max(0.01, final_lot)
        print(f"  [Orchestrator] Learned confidence multiplier applied: {learned_mult:.2f}x (news={news_multiplier:.2f}x, smc={smc_multiplier:.2f}x)")

        # All agents agree — execute trade
        return {
            "action":        signal["signal"],
            "entry":         signal["entry"],
            "sl":            signal["sl"],
            "tp":            signal["tp"],
            "rr":            signal["rr"],
            "lot_size":      final_lot,
            "quality":       quality,
            "confluence":    signal["confluence"],
            "reason":        signal["reason"],
            "strategy_name": selection["strategy_name"],
            "agents":        {"news": news, "market": market, "signal": signal, "risk": risk}
        }
