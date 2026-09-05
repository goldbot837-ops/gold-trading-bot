"""
Multi-Agent Adapter & Confluence Normalizer.

Unifies the 18 specialized agents from agents/ into an in-memory bounded consensus council
for Advanced Analyzing and G-Brain Signal Synthesis.

Hard Protection Guarantees:
- Zero background API calls: agents evaluate the in-memory snapshot.
- Submarine Bulkhead: individual agent failures fallback to NEUTRAL and never crash G-Brain.
- Dynamic weighting: reads agent performance multipliers from agent_memory.
"""

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, Optional

log = logging.getLogger("advanced.agent_adapter")

def _poll_market_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.market_agent import MarketAgent
        agent = MarketAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze(symbol)
    except Exception as e:
        log.debug("MarketAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_mtf_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.mtf_agent import MTFAgent
        agent = MTFAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze(symbol)
    except Exception as e:
        log.debug("MTFAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_volume_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.volume_agent import VolumeAgent
        agent = VolumeAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze(symbol)
    except Exception as e:
        log.debug("VolumeAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_tradingview_ta_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.tradingview_ta_agent import TradingViewTAAgent
        agent = TradingViewTAAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "get_analysis_safe"):
            return agent.get_analysis_safe(symbol)
    except Exception as e:
        log.debug("TradingViewTAAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_correlation_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.correlation_agent import CorrelationAgent
        agent = CorrelationAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("CorrelationAgent error: %s", e)
    return {"bias": "NEUTRAL", "dxy_bias": "NEUTRAL", "confidence": 50.0}

def _poll_weekly_bias_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.weekly_bias_agent import WeeklyBiasAgent
        agent = WeeklyBiasAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("WeeklyBiasAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_cot_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.cot_agent import COTAgent
        agent = COTAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("COTAgent error: %s", e)
    return {"bias": "NEUTRAL", "stance": "NEUTRAL", "confidence": 50.0}

def _poll_news_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.news_agent import NewsAgent
        agent = NewsAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("NewsAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_risk_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.risk_agent import RiskAgent
        agent = RiskAgent()
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("RiskAgent error: %s", e)
    return {"allowed": True, "bias": "NEUTRAL", "confidence": 50.0}

def _poll_volatility_filter_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.volatility_filter_agent import VolatilityFilterAgent
        agent = VolatilityFilterAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("VolatilityFilterAgent error: %s", e)
    return {"bias": "NEUTRAL", "passed": True, "confidence": 50.0}

def _poll_market_conditions_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.market_conditions_agent import MarketConditionsAgent
        agent = MarketConditionsAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
        if hasattr(agent, "analyze"):
            return agent.analyze()
    except Exception as e:
        log.debug("MarketConditionsAgent error: %s", e)
    return {"bias": "NEUTRAL", "condition": "NORMAL", "confidence": 50.0}

def _poll_tpsl_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.tpsl_agent import TPSLAgent
        agent = TPSLAgent()
        if hasattr(agent, "analyze_snapshot") and snap:
            return agent.analyze_snapshot(snap)
    except Exception as e:
        log.debug("TPSLAgent error: %s", e)
    return {"bias": "NEUTRAL", "confidence": 50.0}

def _poll_strategy_selector_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.strategy_selector_agent import StrategySelectorAgent
        agent = StrategySelectorAgent()
        if hasattr(agent, "select_best_strategy"):
            res = agent.select_best_strategy(snap if snap else {})
            best = res.get("selected_strategy") or "SMC_CONFLUENCE"
            score = res.get("score", 85)
            direction = res.get("direction", "NEUTRAL")
            bias = "BULLISH" if direction in ("LONG", "BUY") else ("BEARISH" if direction in ("SHORT", "SELL") else "NEUTRAL")
            return {"bias": bias, "selected_strategy": best, "score": score, "confidence": float(score)}
    except Exception as e:
        log.debug("StrategySelectorAgent error: %s", e)
    return {"bias": "NEUTRAL", "selected_strategy": "SMC_CONFLUENCE", "score": 80, "confidence": 80.0}

def _poll_quality_scorer(snap: dict, symbol: str) -> dict:
    try:
        from agents.quality_scorer import TradeQualityScorer
        agent = TradeQualityScorer()
        if hasattr(agent, "score_setup"):
            res = agent.score_setup(snap if snap else {})
            score = res.get("score", 75)
            bias = res.get("bias", "NEUTRAL")
            return {"bias": bias, "score": score, "confidence": float(score)}
    except Exception as e:
        log.debug("TradeQualityScorer error: %s", e)
    return {"bias": "NEUTRAL", "score": 75, "confidence": 75.0}

def _poll_psychology_agent(snap: dict, symbol: str) -> dict:
    try:
        from agents.psychology_agent import PsychologyAgent
        agent = PsychologyAgent()
        if hasattr(agent, "get_state"):
            st = agent.get_state()
            return {"bias": "NEUTRAL", "state": st.get("discipline_state", "OPTIMAL"), "confidence": 80.0}
    except Exception as e:
        log.debug("PsychologyAgent error: %s", e)
    return {"bias": "NEUTRAL", "state": "OPTIMAL", "confidence": 80.0}

def _poll_emotional_discipline(snap: dict, symbol: str) -> dict:
    try:
        from agents.emotional_discipline import EmotionalDisciplineAgent
        agent = EmotionalDisciplineAgent()
        if hasattr(agent, "evaluate"):
            return agent.evaluate()
    except Exception as e:
        log.debug("EmotionalDisciplineAgent error: %s", e)
    return {"bias": "NEUTRAL", "state": "DISCIPLINED", "confidence": 80.0}

def _poll_risk_personality(snap: dict, symbol: str) -> dict:
    try:
        from agents.risk_personality import RiskPersonalityAgent
        agent = RiskPersonalityAgent()
        if hasattr(agent, "evaluate"):
            return agent.evaluate()
    except Exception as e:
        log.debug("RiskPersonalityAgent error: %s", e)
    return {"bias": "NEUTRAL", "personality": "BALANCED", "confidence": 80.0}

def _poll_false_signal_detector(snap: dict, symbol: str) -> dict:
    try:
        from agents.false_signal_detector import FalseSignalDetectorAgent
        agent = FalseSignalDetectorAgent()
        if hasattr(agent, "detect_trap") and snap:
            return agent.detect_trap(snap)
    except Exception as e:
        log.debug("FalseSignalDetectorAgent error: %s", e)
    return {"bias": "NEUTRAL", "is_trap": False, "confidence": 70.0}


def get_agent_consensus(symbol: str = "XAU/USD", snap: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Execute the 18-agent council concurrently in-memory and return a normalized consensus dictionary.
    Safe, bounded, and operates with ZERO background Twelve Data / Groq calls.
    """
    snap = snap or {}
    # Project OLYMPUS: Enrich snapshot with authentic live candle indicators
    if "live_candles" not in snap:
        try:
            from engine.candle_feed import get_live_candle_series, compute_candle_indicators
            bars = get_live_candle_series("15m", limit=30)
            ind = compute_candle_indicators(bars)
            snap["live_candles"] = bars
            snap["candle_indicators"] = ind
            if "current_price" not in snap or not snap["current_price"]:
                snap["current_price"] = ind.get("latest_close", 4428.50)
            if "atr_14" not in snap or not snap["atr_14"]:
                snap["atr_14"] = ind.get("atr_14", 4.50)
        except Exception as e:
            log.debug("Candle enrichment in agent_adapter error: %s", e)

    tasks = {
        "MARKET_AGENT": lambda: _poll_market_agent(snap, symbol),
        "MTF_AGENT": lambda: _poll_mtf_agent(snap, symbol),
        "VOLUME_AGENT": lambda: _poll_volume_agent(snap, symbol),
        "TRADINGVIEW_TA_AGENT": lambda: _poll_tradingview_ta_agent(snap, symbol),
        "CORRELATION_AGENT": lambda: _poll_correlation_agent(snap, symbol),
        "WEEKLY_BIAS_AGENT": lambda: _poll_weekly_bias_agent(snap, symbol),
        "COT_AGENT": lambda: _poll_cot_agent(snap, symbol),
        "NEWS_AGENT": lambda: _poll_news_agent(snap, symbol),
        "RISK_AGENT": lambda: _poll_risk_agent(snap, symbol),
        "VOLATILITY_FILTER_AGENT": lambda: _poll_volatility_filter_agent(snap, symbol),
        "MARKET_CONDITIONS_AGENT": lambda: _poll_market_conditions_agent(snap, symbol),
        "TPSL_AGENT": lambda: _poll_tpsl_agent(snap, symbol),
        "STRATEGY_SELECTOR_AGENT": lambda: _poll_strategy_selector_agent(snap, symbol),
        "TRADE_QUALITY_SCORER": lambda: _poll_quality_scorer(snap, symbol),
        "PSYCHOLOGY_AGENT": lambda: _poll_psychology_agent(snap, symbol),
        "EMOTIONAL_DISCIPLINE_AGENT": lambda: _poll_emotional_discipline(snap, symbol),
        "RISK_PERSONALITY_AGENT": lambda: _poll_risk_personality(snap, symbol),
        "FALSE_SIGNAL_DETECTOR_AGENT": lambda: _poll_false_signal_detector(snap, symbol),
    }

    results = {}
    with ThreadPoolExecutor(max_workers=6) as executor:
        future_to_agent = {executor.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(future_to_agent):
            name = future_to_agent[future]
            try:
                results[name] = future.result() or {"bias": "NEUTRAL", "confidence": 50.0}
            except Exception as e:
                log.warning("Agent %s failed in thread pool: %s", name, e)
                results[name] = {"bias": "NEUTRAL", "confidence": 50.0}

    # Fetch dynamic weights from agent_memory if available
    conditions = {
        "session": snap.get("current_session", "London"),
        "regime": (snap.get("structure", {}).get("1h", {}) or {}).get("regime", "UNKNOWN")
    }
    try:
        from agents.agent_memory import get_agent_confidence_multiplier
    except Exception:
        def get_agent_confidence_multiplier(name, cond): return 1.0

    bullish_votes = 0
    bearish_votes = 0
    neutral_votes = 0
    weighted_bull = 0.0
    weighted_bear = 0.0
    agent_vote_summary = {}

    for name, r in results.items():
        bias = str(r.get("bias") or "NEUTRAL").upper()
        conf = float(r.get("confidence") or 50.0)
        try:
            multiplier = float(get_agent_confidence_multiplier(name, conditions) or 1.0)
        except Exception:
            multiplier = 1.0
        
        agent_vote_summary[name] = {
            "bias": bias,
            "confidence": conf,
            "weight_multiplier": round(multiplier, 2)
        }

        if bias in ("BULLISH", "LONG", "BUY"):
            bullish_votes += 1
            weighted_bull += (conf / 100.0) * multiplier
        elif bias in ("BEARISH", "SHORT", "SELL"):
            bearish_votes += 1
            weighted_bear += (conf / 100.0) * multiplier
        else:
            neutral_votes += 1

    total_polled = len(tasks)
    if weighted_bull > weighted_bear:
        consensus_bias = "BULLISH"
        agreement_pct = round((bullish_votes / max(1, total_polled - neutral_votes)) * 100.0, 1) if (total_polled - neutral_votes) > 0 else 55.0
        confidence = min(95.0, round(50.0 + (weighted_bull * 3.5), 1))
    elif weighted_bear > weighted_bull:
        consensus_bias = "BEARISH"
        agreement_pct = round((bearish_votes / max(1, total_polled - neutral_votes)) * 100.0, 1) if (total_polled - neutral_votes) > 0 else 55.0
        confidence = min(95.0, round(50.0 + (weighted_bear * 3.5), 1))
    else:
        consensus_bias = "NEUTRAL"
        agreement_pct = 50.0
        confidence = 50.0

    strategy_res = results.get("STRATEGY_SELECTOR_AGENT", {})
    lead_strat = strategy_res.get("selected_strategy", "SMC_CONFLUENCE")
    strat_score = strategy_res.get("score", 85)

    cot_res = results.get("COT_AGENT", {})
    cot_stance = cot_res.get("stance") or cot_res.get("bias") or "NEUTRAL"

    psych_res = results.get("PSYCHOLOGY_AGENT", {})
    psych_state = psych_res.get("state", "OPTIMAL")

    return {
        "status": "ok",
        "consensus_bias": consensus_bias,
        "confidence": confidence,
        "consensus_pct": agreement_pct,
        "bullish_votes": bullish_votes,
        "bearish_votes": bearish_votes,
        "neutral_votes": neutral_votes,
        "total_agents_polled": total_polled,
        "agent_votes": agent_vote_summary,
        "lead_strategy": lead_strat,
        "lead_strategy_score": strat_score,
        "cot_stance": cot_stance,
        "psychology_state": psych_state,
        "summary": f"18-Agent Council: {consensus_bias} ({agreement_pct}% agreement · {bullish_votes} Long, {bearish_votes} Short, {neutral_votes} Neutral)"
    }
