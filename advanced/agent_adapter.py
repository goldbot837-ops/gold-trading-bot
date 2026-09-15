"""
Multi-Agent Adapter & Confluence Normalizer.

Unifies the 18 specialized agents from agents/ into a bounded consensus layer
for Advanced Analyzing and the Unified Signal Pipeline.

Hard Protection: Agent consensus MUST NEVER bypass:
- 55% directional agreement floor
- 4H structural referee
- News blackout
- R:R requirements
- Data-integrity checks
"""

import logging
from typing import Dict, Any, Optional

log = logging.getLogger(__name__)


def get_agent_consensus(symbol: str = "XAU/USD") -> Dict[str, Any]:
    """Execute the multi-agent consensus network safely and return a normalized dict."""
    try:
        from agents.orchestrator import Orchestrator
        orch = Orchestrator()

        # Run multi-agent analyze safely if available
        if hasattr(orch, "analyze_symbol"):
            res = orch.analyze_symbol(symbol)
        elif hasattr(orch, "market_agent"):
            # Minimal agent poll with robust exception wrapping
            try:
                mkt = orch.market_agent.analyze(symbol) if hasattr(orch.market_agent, "analyze") else {}
            except Exception:
                mkt = {}
            try:
                news = orch.news_agent.analyze() if hasattr(orch.news_agent, "analyze") else {}
            except Exception:
                news = {}
            try:
                risk = orch.risk_agent.analyze() if hasattr(orch.risk_agent, "analyze") else {}
            except Exception:
                risk = {}
            res = {
                "decision": "HOLD_OFF",
                "consensus_bias": mkt.get("bias", "NEUTRAL"),
                "confidence": mkt.get("confidence", 50.0),
                "agent_votes": {
                    "MARKET_AGENT": mkt.get("bias", "NEUTRAL"),
                    "NEWS_AGENT": news.get("bias", "NEUTRAL"),
                    "RISK_AGENT": "APPROVED" if risk.get("allowed", True) else "BLOCKED"
                }
            }
        else:
            res = {}

        consensus_bias = res.get("consensus_bias") or res.get("bias") or "NEUTRAL"
        confidence = float(res.get("confidence") or 50.0)

        # Count votes
        votes = res.get("agent_votes") or {}
        bulls = sum(1 for v in votes.values() if v in ("BULLISH", "LONG", "BUY"))
        bears = sum(1 for v in votes.values() if v in ("BEARISH", "SHORT", "SELL"))
        total = max(1, len(votes))

        consensus_pct = round((max(bulls, bears) / total) * 100.0, 1) if votes else confidence

        return {
            "status": "ok",
            "consensus_bias": consensus_bias.upper(),
            "confidence": confidence,
            "consensus_pct": consensus_pct,
            "bullish_votes": bulls,
            "bearish_votes": bears,
            "total_agents_polled": total,
            "agent_votes": votes,
            "decision": res.get("decision", "HOLD_OFF"),
            "summary": f"Agent consensus: {consensus_bias.upper()} ({consensus_pct}% agreement across {total} agents)"
        }
    except Exception as e:
        log.warning("Agent adapter polling exception: %s", e)
        return {
            "status": "fallback",
            "consensus_bias": "NEUTRAL",
            "confidence": 50.0,
            "consensus_pct": 50.0,
            "bullish_votes": 0,
            "bearish_votes": 0,
            "total_agents_polled": 0,
            "agent_votes": {},
            "decision": "HOLD_OFF",
            "summary": "Agent consensus: NEUTRAL (fallback — offline)"
        }
