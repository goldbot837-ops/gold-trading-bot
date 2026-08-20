import os, json, logging
import numpy as np
from datetime import datetime
from database import save_memory, load_memory, save_trade, get_all_trades, save_episode, get_episodes

log = logging.getLogger("brain")

BRAIN_MEMORY_KEY = "brain_market_memory"
BRAIN_MEMORY_DEFAULT = {
    "recent_theses": [],      # Last 10: {direction, regime, timestamp, confidence}
    "regime_history": [],     # Last 20: {regime, timestamp}
    "trade_outcomes": [],     # Last 20: {pnl, direction, regime, timestamp}
    "active_thesis": None,    # Current: {direction, since, invalidation}
    "confluence_threshold": 3, # Min concepts for TRADE (increases on losing streaks)
}

DEFAULT_PARAMS = {
    "stop_loss_pct":    0.020,
    "take_profit_pct":  0.040,
    "position_size":    0.050,
    "generation":       1,
    "episode":          1,
    "total_lessons":    [],
}

class BotBrain:
    def __init__(self):
        self.params = self._load_params()
        print(f"[Brain] Gen {self.params['generation']} Episode {self.params['episode']}")

    def _load_params(self):
        saved = load_memory("bot_params", DEFAULT_PARAMS.copy())
        for k, v in DEFAULT_PARAMS.items():
            if k not in saved:
                saved[k] = v
        return saved

    def _save_params(self):
        save_memory("bot_params", self.params)

    def get_position_size(self, portfolio_value, recent_pnl):
        base = self.params["position_size"]
        if len(recent_pnl) < 5:
            return base
        wins   = [p for p in recent_pnl if p > 0]
        losses = [p for p in recent_pnl if p <= 0]
        if not wins or not losses:
            return base
        win_rate = len(wins) / len(recent_pnl)
        avg_win  = abs(np.mean(wins))
        avg_loss = abs(np.mean(losses))
        if avg_loss == 0:
            return base
        b = avg_win / avg_loss
        p = win_rate
        q = 1 - p
        kelly = (b * p - q) / b
        half_kelly = kelly * 0.5
        return max(0.01, min(0.10, round(half_kelly, 3)))

    def record_trade(self, trade_data):
        save_trade(trade_data)
        self._extract_lesson(trade_data)

    def _extract_lesson(self, trade):
        pnl    = trade.get("pnl", 0)
        reason = trade.get("close_reason", "")
        lesson = {"time": datetime.now().isoformat(), "pnl": pnl,
                  "reason": reason, "learned": ""}
        if reason == "stop_loss" and pnl < 0:
            lesson["learned"] = "Stop loss triggered."
            self.params["stop_loss_pct"] = min(0.030, self.params["stop_loss_pct"] * 1.05)
        elif reason == "take_profit" and pnl > 0:
            lesson["learned"] = "Take profit hit."
            self.params["take_profit_pct"] = min(0.080, self.params["take_profit_pct"] * 1.05)
        else:
            lesson["learned"] = "Trade recorded."
        self.params["total_lessons"].append(lesson)
        self._save_params()

    def check_episode_end(self, portfolio_value, start_capital):
        return_pct = (portfolio_value - start_capital) / start_capital
        if portfolio_value >= 15000:
            return True, "goal_reached"
        if return_pct <= -0.20:
            return True, "drawdown_limit"
        return False, ""

    def end_episode(self, portfolio_value, start_capital, reason):
        trades   = get_all_trades()
        wins     = [t for t in trades if t.get("pnl", 0) > 0]
        win_rate = len(wins) / len(trades) if trades else 0
        pnls     = [t.get("pnl", 0) for t in trades]
        sharpe   = np.mean(pnls) / np.std(pnls) if len(pnls) > 1 and np.std(pnls) > 0 else 0
        max_dd   = abs(min(0, (portfolio_value - start_capital) / start_capital))
        lessons  = [f"Episode {self.params['episode']} ended: {reason}"]
        if reason == "goal_reached":
            self.params["position_size"] = min(0.08, self.params["position_size"] * 1.1)
        elif reason == "drawdown_limit":
            self.params["position_size"] = max(0.02, self.params["position_size"] * 0.8)
            self.params["stop_loss_pct"] = max(0.015, self.params["stop_loss_pct"] * 0.9)
        save_episode({
            "episode_num": self.params["episode"],
            "start_capital": start_capital,
            "end_capital": portfolio_value,
            "total_trades": len(trades),
            "win_rate": win_rate,
            "sharpe": sharpe,
            "max_drawdown": max_dd,
            "lessons": lessons,
            "ended_reason": reason,
        })
        self.params["episode"] += 1
        if self.params["episode"] % 3 == 0:
            self.params["generation"] += 1
        self._save_params()

    def get_status(self):
        return {
            "generation":      self.params["generation"],
            "episode":         self.params["episode"],
            "stop_loss_pct":   self.params["stop_loss_pct"],
            "take_profit_pct": self.params["take_profit_pct"],
            "position_size":   self.params["position_size"],
            "total_lessons":   len(self.params.get("total_lessons", [])),
            "episodes":        get_episodes(),
            "last_lessons":    self.params.get("total_lessons", [])[-3:],
        }

    # ------------------------------------------------------------------
    # Brain reasoning: central entry point with market memory
    # ------------------------------------------------------------------

    def reason(self, snapshot_text, *, frames=None, quote=None, live_price=None,
               vision_findings=None, user_note="", instrument="XAU/USD",
               board=None, board_evidence_text=None, fundamental_text=None):
        """Central reasoning entry point. Enriches context with market memory,
        delegates to trade_engine, records thesis."""
        try:
            from advanced.knowledge import brain_knowledge_context
            brain_context = self._build_reasoning_context()
            from advanced.trade_engine import analyze_signal
            signal = analyze_signal(
                snapshot_text, frames=frames, quote=quote, live_price=live_price,
                vision_findings=vision_findings, user_note=user_note,
                instrument=instrument, board=board,
                board_evidence_text=board_evidence_text,
                knowledge_text=brain_knowledge_context(),
                fundamental_text=fundamental_text,
                brain_context=brain_context,
            )
            self._record_thesis(signal)
            return signal
        except Exception as e:
            log.error("[Brain] reason() failed, falling back: %s", e)
            from advanced.trade_engine import analyze_signal
            from advanced.knowledge import brain_knowledge_context
            return analyze_signal(
                snapshot_text, frames=frames, quote=quote, live_price=live_price,
                vision_findings=vision_findings, user_note=user_note,
                instrument=instrument, board=board,
                board_evidence_text=board_evidence_text,
                knowledge_text=brain_knowledge_context(),
                fundamental_text=fundamental_text,
            )

    def _build_reasoning_context(self):
        """Build context string from Brain's market memory for the LLM prompt."""
        mem = self._get_market_memory()
        lines = []
        # Recent theses (last 5)
        theses = mem.get("recent_theses", [])[-5:]
        if theses:
            lines.append("Recent theses (newest first):")
            for t in reversed(theses):
                lines.append(f"  - {t.get('direction','?')} in {t.get('regime','?')} "
                             f"(confidence {t.get('confidence','?')})")
        # Current regime trend
        regimes = mem.get("regime_history", [])[-5:]
        if regimes:
            recent_regimes = [r.get("regime", "?") for r in regimes]
            lines.append(f"Recent regimes: {' → '.join(recent_regimes)}")
        # Trade outcome streak
        outcomes = mem.get("trade_outcomes", [])[-5:]
        if outcomes:
            wins = sum(1 for o in outcomes if o.get("pnl", 0) > 0)
            losses = len(outcomes) - wins
            last_dir = outcomes[-1].get("direction", "?") if outcomes else "?"
            streak = f"{wins}W/{losses}L in last {len(outcomes)}"
            if losses >= 3:
                lines.append(f"⚠ Losing streak: {streak} — increase selectivity")
            elif wins >= 3:
                lines.append(f"✓ Winning streak: {streak}")
            else:
                lines.append(f"Recent record: {streak}")
            # Track direction losses
            dir_losses = sum(1 for o in outcomes[-3:]
                            if o.get("pnl", 0) <= 0 and o.get("direction") == last_dir)
            if dir_losses >= 2:
                lines.append(f"⚠ {last_dir} trades losing recently — be cautious with {last_dir} setups")
        # Active thesis
        active = mem.get("active_thesis")
        if active:
            lines.append(f"Active thesis: {active.get('direction','?')} since "
                         f"{active.get('since','?')} "
                         f"(invalidation: {active.get('invalidation','?')})")
        # Confluence threshold
        threshold = mem.get("confluence_threshold", 3)
        if threshold > 3:
            lines.append(f"⚠ Raised confluence threshold: {threshold}+ concepts required (due to recent losses)")
        if not lines:
            return ""
        return "\n".join(lines)

    def _record_thesis(self, signal):
        """Track the Brain's thesis across analyses.
        Validates that the LLM actually reasoned before storing.
        Skips storage if key fields are empty/meaningless to prevent memory poisoning."""
        mem = self._get_market_memory()
        verdict = signal.get("verdict", "TRADE")
        # Derive direction from the Brain's bias (long/short) — never default
        # to NEUTRAL.  The Brain validation in trade_engine.py already forces
        # bias to be "long" or "short", so this field should always be set.
        bias = signal.get("bias", "")
        direction = "LONG" if bias == "long" else "SHORT" if bias == "short" else bias.upper() or "UNKNOWN"
        thesis = signal.get("thesis", "")
        regime = signal.get("market_regime", "UNKNOWN")
        concepts = signal.get("concepts_used", [])
        board_agreement = signal.get("board_agreement", "")

        confidence = signal.get("setup_confidence", {})
        if isinstance(confidence, dict):
            conf = confidence.get("score", 0)
        else:
            conf = confidence or 0

        # --- Validate before storing ---
        # If thesis is empty, regime is UNKNOWN, or no concepts listed,
        # the LLM did not actually reason. Store a sentinel but skip memory update.
        incomplete = False
        reasons = []
        if not thesis or thesis.strip() == "":
            incomplete = True
            reasons.append("empty thesis")
        if regime == "UNKNOWN":
            incomplete = True
            reasons.append("UNKNOWN regime")
        if not concepts or len(concepts) == 0:
            incomplete = True
            reasons.append("no concepts_used")

        if incomplete:
            log.warning("[Brain] Analysis incomplete (%s) — skipping memory update "
                        "to prevent poisoning. Verdict: %s", ", ".join(reasons), verdict)
            # Still record a minimal sentinel so we can track how often this happens
            theses = mem.get("recent_theses", [])
            theses.append({
                "direction": direction,
                "regime": regime,
                "timestamp": datetime.now().isoformat(),
                "confidence": conf,
                "verdict": verdict,
                "incomplete": True,
                "skip_reason": ", ".join(reasons),
            })
            mem["recent_theses"] = theses[-10:]
            self._save_market_memory(mem)
            return

        # --- Full storage: all fields present ---
        entry = {
            "direction": direction,
            "regime": regime,
            "timestamp": datetime.now().isoformat(),
            "confidence": conf,
            "verdict": verdict,
            "thesis": thesis[:200],  # truncate for storage
            "concepts": concepts[:10],
            "board_agreement": board_agreement,
        }
        theses = mem.get("recent_theses", [])
        theses.append(entry)
        mem["recent_theses"] = theses[-10:]
        regimes = mem.get("regime_history", [])
        regimes.append({"regime": regime, "timestamp": datetime.now().isoformat()})
        mem["regime_history"] = regimes[-20:]
        # Update active thesis
        if direction in ("LONG", "SHORT"):
            mem["active_thesis"] = {
                "direction": direction,
                "since": datetime.now().isoformat(),
                "invalidation": "stop_loss or regime flip",
            }
        self._save_market_memory(mem)

    def record_trade_outcome(self, pnl, direction="UNKNOWN", regime="UNKNOWN"):
        """Record a completed trade's outcome into market memory."""
        mem = self._get_market_memory()
        outcomes = mem.get("trade_outcomes", [])
        outcomes.append({
            "pnl": pnl,
            "direction": direction,
            "regime": regime,
            "timestamp": datetime.now().isoformat(),
        })
        mem["trade_outcomes"] = outcomes[-20:]
        # Adjust confluence threshold based on streak
        recent = outcomes[-5:]
        recent_losses = sum(1 for o in recent if o.get("pnl", 0) <= 0)
        if recent_losses >= 3:
            mem["confluence_threshold"] = min(6, 3 + (recent_losses - 2))
        elif recent_losses < 2:
            mem["confluence_threshold"] = max(3, mem.get("confluence_threshold", 3) - 1)
        self._save_market_memory(mem)

    def _get_market_memory(self):
        saved = load_memory(BRAIN_MEMORY_KEY, BRAIN_MEMORY_DEFAULT.copy())
        for k, v in BRAIN_MEMORY_DEFAULT.items():
            if k not in saved:
                saved[k] = v
        return saved

    def _save_market_memory(self, mem):
        save_memory(BRAIN_MEMORY_KEY, mem)
