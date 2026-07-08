"""
Agent Memory & Shared Knowledge Layer
Each agent tracks its own signal outcomes and improves over time.
Shared knowledge layer allows agents to learn from each other.
"""

from datetime import datetime, timezone
from database import load_memory, save_memory


AGENT_MEMORY_KEY = "agent_memory"
MIN_SAMPLES = 10
MIN_CONFIDENCE_GAP = 15
MID_TRADE_WEIGHT = 0.4  # weight of a still-open provisional signal vs a fully closed one


def record_agent_signal(trade_id: str, agent_name: str, signal: str,
                        conditions: dict, confidence: float):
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
            "outcome":    None,
            "pnl":        None,
        })
        memory[agent_name] = memory[agent_name][-500:]
        save_memory(AGENT_MEMORY_KEY, memory)
    except Exception as e:
        print(f"  [AgentMemory] Record error: {e}")


def record_mid_trade_signal(trade_id: str, current_r: float):
    """
    Mid-trade feedback hook — called on every tick while a position is still
    open (from TradeManagerAgent). Lets agents start reacting to how a trade
    is developing instead of only updating weights once it fully closes.
    Sets a "provisional_outcome" once the trade has moved a full R in either
    direction; this never overwrites the real "outcome" recorded at close.
    """
    try:
        memory = load_memory(AGENT_MEMORY_KEY, {})
        changed = False
        for agent_name, records in memory.items():
            for r in records:
                if r.get("trade_id") == trade_id and r.get("outcome") is None:
                    r["mid_trade_r"] = round(current_r, 3)
                    new_provisional = "WIN" if current_r >= 1.0 else "LOSS" if current_r <= -1.0 else None
                    if r.get("provisional_outcome") != new_provisional:
                        r["provisional_outcome"] = new_provisional
                        changed = True
        if changed:
            save_memory(AGENT_MEMORY_KEY, memory)
    except Exception as e:
        print(f"  [AgentMemory] Mid-trade signal error: {e}")


def _weighted_win_rate(records: list) -> tuple:
    """
    Win rate across both closed and still-open (provisional) records.
    Closed outcomes weight 1.0; mid-trade provisional signals weight
    MID_TRADE_WEIGHT so an in-progress trade nudges confidence without
    dominating a real, closed track record.
    """
    total_w = 0.0
    win_w = 0.0
    for r in records:
        if r.get("outcome"):
            w, is_win = 1.0, r["outcome"] == "WIN"
        elif r.get("provisional_outcome"):
            w, is_win = MID_TRADE_WEIGHT, r["provisional_outcome"] == "WIN"
        else:
            continue
        total_w += w
        win_w += w if is_win else 0.0
    if total_w == 0:
        return 0.0, 0.0
    return (win_w / total_w * 100.0), total_w


def record_agent_outcome(trade_id: str, pnl: float):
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
            # Update shared knowledge when outcome recorded
            update_shared_knowledge(memory)
    except Exception as e:
        print(f"  [AgentMemory] Outcome error: {e}")


def update_shared_knowledge(memory: dict):
    """
    Shared knowledge layer — extracts cross-agent insights.
    When one agent discovers a pattern, other agents can benefit.
    """
    try:
        shared = {}

        # Find best performing sessions across all agents
        session_wins = {}
        session_total = {}
        for agent_name, records in memory.items():
            for r in records:
                if not r.get("outcome"):
                    continue
                session = r.get("conditions", {}).get("session", "UNKNOWN")
                session_wins[session]  = session_wins.get(session, 0) + (1 if r["outcome"] == "WIN" else 0)
                session_total[session] = session_total.get(session, 0) + 1

        best_sessions = []
        worst_sessions = []
        for s, total in session_total.items():
            if total >= 5:
                wr = session_wins[s] / total * 100
                if wr >= 60:
                    best_sessions.append(s)
                elif wr <= 30:
                    worst_sessions.append(s)

        shared["best_sessions"]  = best_sessions
        shared["worst_sessions"] = worst_sessions

        # Find best performing regimes across all agents
        regime_wins  = {}
        regime_total = {}
        for agent_name, records in memory.items():
            for r in records:
                if not r.get("outcome"):
                    continue
                regime = r.get("conditions", {}).get("regime", "UNKNOWN")
                regime_wins[regime]  = regime_wins.get(regime, 0) + (1 if r["outcome"] == "WIN" else 0)
                regime_total[regime] = regime_total.get(regime, 0) + 1

        best_regimes  = []
        worst_regimes = []
        for reg, total in regime_total.items():
            if total >= 5:
                wr = regime_wins[reg] / total * 100
                if wr >= 60:
                    best_regimes.append(reg)
                elif wr <= 30:
                    worst_regimes.append(reg)

        shared["best_regimes"]  = best_regimes
        shared["worst_regimes"] = worst_regimes
        shared["updated_at"]    = datetime.now(timezone.utc).isoformat()

        save_memory("shared_agent_knowledge", shared)
        print(f"  [SharedKnowledge] Updated: best_sessions={best_sessions} worst_sessions={worst_sessions}")
    except Exception as e:
        print(f"  [SharedKnowledge] Update error: {e}")


def get_shared_knowledge() -> dict:
    """Any agent can call this to benefit from cross-agent learning."""
    try:
        return load_memory("shared_agent_knowledge", {
            "best_sessions": [], "worst_sessions": [],
            "best_regimes": [], "worst_regimes": []
        })
    except Exception:
        return {"best_sessions": [], "worst_sessions": [], "best_regimes": [], "worst_regimes": []}


def get_agent_stats(agent_name: str) -> dict:
    try:
        memory = load_memory(AGENT_MEMORY_KEY, {})
        all_records = memory.get(agent_name, [])
        closed = [r for r in all_records if r.get("outcome")]
        # Pattern detection also sees still-open trades with a mid-trade
        # provisional_outcome, at reduced weight — this is what lets
        # confidence react within a trade instead of only after it closes.
        pattern_records = [r for r in all_records if r.get("outcome") or r.get("provisional_outcome")]
        if not closed:
            return {"trades": 0, "win_rate": 0, "avg_pnl": 0, "patterns": analyze_agent_patterns(agent_name, pattern_records)}
        wins    = sum(1 for r in closed if r["outcome"] == "WIN")
        avg_pnl = sum(r["pnl"] for r in closed) / len(closed)
        win_rate = (wins / len(closed)) * 100
        return {
            "trades":   len(closed),
            "wins":     wins,
            "losses":   len(closed) - wins,
            "win_rate": round(win_rate, 1),
            "avg_pnl":  round(avg_pnl, 4),
            "patterns": analyze_agent_patterns(agent_name, pattern_records),
        }
    except Exception as e:
        print(f"  [AgentMemory] Stats error: {e}")
        return {"trades": 0, "win_rate": 0, "avg_pnl": 0, "patterns": []}


def analyze_agent_patterns(agent_name: str, records: list) -> list:
    overall_win_rate, overall_n = _weighted_win_rate(records)
    if overall_n < MIN_SAMPLES:
        return []
    patterns = []

    for bucket_key in ["session", "regime"]:
        buckets = {}
        for r in records:
            key = r.get("conditions", {}).get(bucket_key, "UNKNOWN")
            buckets.setdefault(key, []).append(r)
        for key, recs in buckets.items():
            wr, n = _weighted_win_rate(recs)
            if n < 5:
                continue
            gap = wr - overall_win_rate
            if abs(gap) >= MIN_CONFIDENCE_GAP:
                patterns.append({
                    "type":           bucket_key,
                    "key":            key,
                    "win_rate":       round(wr, 1),
                    "trades":         round(n, 1),
                    "gap":            round(gap, 1),
                    "recommendation": "prefer" if gap > 0 else "avoid"
                })
    return patterns


def get_agent_confidence_multiplier(agent_name: str, conditions: dict) -> float:
    try:
        stats      = get_agent_stats(agent_name)
        patterns   = stats.get("patterns", [])
        shared     = get_shared_knowledge()
        multiplier = 1.0
        session    = conditions.get("session", "")
        regime     = conditions.get("regime", "")

        for p in patterns:
            if p["type"] == "session" and p["key"] == session:
                multiplier = min(multiplier, 0.5) if p["recommendation"] == "avoid" else max(multiplier, 1.3)
            if p["type"] == "regime" and p["key"] == regime:
                multiplier = min(multiplier, 0.5) if p["recommendation"] == "avoid" else max(multiplier, 1.3)

        # Apply shared knowledge boost/penalty
        if session in shared.get("worst_sessions", []):
            multiplier = min(multiplier, 0.6)
        if session in shared.get("best_sessions", []):
            multiplier = max(multiplier, 1.2)
        if regime in shared.get("worst_regimes", []):
            multiplier = min(multiplier, 0.6)
        if regime in shared.get("best_regimes", []):
            multiplier = max(multiplier, 1.2)

        return multiplier
    except Exception:
        return 1.0
