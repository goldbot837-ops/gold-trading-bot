"""
Agent Memory & Learning System
Each agent tracks its own signal outcomes and improves over time.
Stores: signal given, market conditions, outcome (win/loss/pnl)
Learns: which conditions lead to wins, adjusts confidence weights
"""

import json
from datetime import datetime, timezone
from database import load_memory, save_memory


AGENT_MEMORY_KEY = "agent_memory"
MIN_SAMPLES = 10  # minimum trades before drawing conclusions
MIN_CONFIDENCE_GAP = 15  # % gap needed to adjust behavior


def record_agent_signal(trade_id: str, agent_name: str, signal: str,
                        conditions: dict, confidence: float):
    """Record what signal an agent gave and under what conditions."""
    try:
        memory = load_memory(AGENT_MEMORY_KEY, {})
        if agent_name not in memory:
            memory[agent_name] = []

        memory[agent_name].append({
            "trade_id":   trade_id,
            "signal":     signal,
            "conditions": conditions,
            "confidence": confidence,
            "time":       datetime.now(timezone.utc).isoformat(),
            "outcome":    None,  # filled in when trade closes
            "pnl":        None,
        })

        memory[agent_name] = memory[agent_name][-500:]
        save_memory(AGENT_MEMORY_KEY, memory)
    except Exception as e:
        print(f"  [AgentMemory] Record error: {e}")


def record_agent_outcome(trade_id: str, pnl: float):
    """When a trade closes, update all agent records for that trade_id."""
    try:
        memory = load_memory(AGENT_MEMORY_KEY, {})
        changed = False
        for agent_name, records in memory.items():
            for r in records:
                if r.get("trade_id") == trade_id and r.get("outcome") is None:
                    r["outcome"] = "WIN" if pnl > 0 else "LOSS"
                    r["pnl"] = round(pnl, 4)
                    changed = True
        if changed:
            save_memory(AGENT_MEMORY_KEY, memory)
    except Exception as e:
        print(f"  [AgentMemory] Outcome error: {e}")


def get_agent_stats(agent_name: str) -> dict:
    """Returns performance stats for an agent."""
    try:
        memory = load_memory(AGENT_MEMORY_KEY, {})
        records = [r for r in memory.get(agent_name, []) if r.get("outcome")]
        if not records:
            return {"trades": 0, "win_rate": 0, "avg_pnl": 0, "patterns": []}

        wins = sum(1 for r in records if r["outcome"] == "WIN")
        avg_pnl = sum(r["pnl"] for r in records) / len(records)
        win_rate = (wins / len(records)) * 100

        return {
            "trades":   len(records),
            "wins":     wins,
            "losses":   len(records) - wins,
            "win_rate": round(win_rate, 1),
            "avg_pnl":  round(avg_pnl, 4),
            "patterns": analyze_agent_patterns(agent_name, records),
        }
    except Exception as e:
        print(f"  [AgentMemory] Stats error: {e}")
        return {"trades": 0, "win_rate": 0, "avg_pnl": 0, "patterns": []}


def analyze_agent_patterns(agent_name: str, records: list) -> list:
    """
    Finds which conditions correlate with wins vs losses for this agent.
    Uses same confidence-weighted approach as main pattern detector.
    """
    if len(records) < MIN_SAMPLES:
        return []

    patterns = []
    overall_win_rate = sum(1 for r in records if r["outcome"] == "WIN") / len(records) * 100

    # Analyze by session
    session_buckets = {}
    for r in records:
        session = r.get("conditions", {}).get("session", "UNKNOWN")
        session_buckets.setdefault(session, []).append(r)

    for session, recs in session_buckets.items():
        if len(recs) < 5:
            continue
        wins = sum(1 for r in recs if r["outcome"] == "WIN")
        wr = (wins / len(recs)) * 100
        gap = wr - overall_win_rate
        if abs(gap) >= MIN_CONFIDENCE_GAP:
            patterns.append({
                "type": "session",
                "key": session,
                "win_rate": round(wr, 1),
                "trades": len(recs),
                "gap": round(gap, 1),
                "recommendation": "prefer" if gap > 0 else "avoid"
            })

    # Analyze by regime
    regime_buckets = {}
    for r in records:
        regime = r.get("conditions", {}).get("regime", "UNKNOWN")
        regime_buckets.setdefault(regime, []).append(r)

    for regime, recs in regime_buckets.items():
        if len(recs) < 5:
            continue
        wins = sum(1 for r in recs if r["outcome"] == "WIN")
        wr = (wins / len(recs)) * 100
        gap = wr - overall_win_rate
        if abs(gap) >= MIN_CONFIDENCE_GAP:
            patterns.append({
                "type": "regime",
                "key": regime,
                "win_rate": round(wr, 1),
                "trades": len(recs),
                "gap": round(gap, 1),
                "recommendation": "prefer" if gap > 0 else "avoid"
            })

    return patterns


def get_agent_confidence_multiplier(agent_name: str, conditions: dict) -> float:
    """
    Returns a confidence multiplier (0.5 to 1.5) based on learned patterns.
    If current conditions match a historically poor pattern → 0.5 (lower confidence)
    If current conditions match a historically good pattern → 1.5 (higher confidence)
    """
    try:
        stats = get_agent_stats(agent_name)
        patterns = stats.get("patterns", [])

        multiplier = 1.0
        session = conditions.get("session", "")
        regime  = conditions.get("regime", "")

        for p in patterns:
            if p["type"] == "session" and p["key"] == session:
                if p["recommendation"] == "avoid":
                    multiplier = min(multiplier, 0.5)
                else:
                    multiplier = max(multiplier, 1.3)
            if p["type"] == "regime" and p["key"] == regime:
                if p["recommendation"] == "avoid":
                    multiplier = min(multiplier, 0.5)
                else:
                    multiplier = max(multiplier, 1.3)

        return multiplier
    except Exception:
        return 1.0
