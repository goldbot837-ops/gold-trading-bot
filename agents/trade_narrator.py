"""
Humanoid Layer 8 — Trade Narrative Journal
Writes a real, human-readable explanation of WHY the bot is taking a
trade before it opens — mirrors how an experienced trader can always
articulate their reasoning rather than acting on a gut feeling. Every
narrative is scored after the trade closes (win = positive score,
loss = negative), and narratives matching a historically-losing pattern
(same strategy + regime + session + conviction tier) get flagged so the
bot can refuse trades whose setup "sounds like" past losers.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class TradeNarratorAgent:
    name = "TRADE_NARRATOR"
    REFUSE_THRESHOLD = 0.60  # refuse if a matching pattern has lost >60% historically

    def write_narrative(self, strategy_name, signal, consensus, conviction, regime, session, quality) -> dict:
        try:
            direction = signal.get("signal", signal.get("action", "?"))
            entry, sl, tp = signal.get("entry"), signal.get("sl"), signal.get("tp")
            risk = abs(entry - sl) if entry is not None and sl is not None else None
            reward = abs(tp - entry) if entry is not None and tp is not None else None

            lines = [
                f"Taking a {direction} on XAUUSD using {strategy_name}.",
                f"Setup: {signal.get('reason', 'no stated reason')}.",
                f"Market context: {regime} regime, {session} session.",
                f"Agent consensus: {consensus.get('agree', '?')}/{consensus.get('total', '?')} agreed (needed {consensus.get('required', '?')}).",
                f"Setup quality score: {quality.get('score', '?')}/100 ({quality.get('grade', '?')}).",
                f"Conviction: {conviction.get('score', '?')}/10 — {conviction.get('reason', '')}.",
            ]
            if risk is not None and reward is not None and entry is not None:
                lines.append(f"Risk ${risk:.2f} to make ${reward:.2f} (entry ${entry:.2f}, SL ${sl:.2f}, TP ${tp:.2f}).")

            narrative_text = " ".join(lines)
            pattern_key = self._pattern_key(strategy_name, regime, session, conviction.get("score", 0))
            pattern_stats = self._get_pattern_stats(pattern_key)

            refuse, refuse_reason = False, None
            if pattern_stats["trades"] >= 5:
                loss_rate = 1 - (pattern_stats["wins"] / pattern_stats["trades"])
                if loss_rate > self.REFUSE_THRESHOLD:
                    refuse = True
                    refuse_reason = (f"Similar narrative pattern ({pattern_key}) has lost "
                                      f"{loss_rate*100:.0f}% of {pattern_stats['trades']} historical trades — refusing")

            record = {
                "narrative": narrative_text, "strategy": strategy_name, "regime": regime, "session": session,
                "conviction_score": conviction.get("score"), "pattern_key": pattern_key,
                "outcome": None, "narrative_score": None,
                "refused": refuse, "refuse_reason": refuse_reason,
                "time": datetime.now(timezone.utc).isoformat(),
            }

            history = load_memory("trade_narratives", [])
            history.append(record)
            history = history[-200:]
            save_memory("trade_narratives", history)
            return record
        except Exception as e:
            return {"narrative": f"Narrative generation error: {e}", "refused": False, "refuse_reason": None,
                    "pattern_key": None, "time": datetime.now(timezone.utc).isoformat()}

    def _pattern_key(self, strategy_name, regime, session, conviction_score):
        tier = "HIGH" if conviction_score >= 9 else ("MED" if conviction_score >= 7 else "LOW")
        return f"{strategy_name}:{regime}:{session}:{tier}"

    def _get_pattern_stats(self, pattern_key):
        try:
            memory = load_memory("trade_narrative_patterns", {})
            return memory.get(pattern_key, {"wins": 0, "trades": 0})
        except Exception:
            return {"wins": 0, "trades": 0}

    def record_outcome(self, outcome: str, pnl: float):
        """
        Scores the most recent un-scored narrative — safe because this
        bot only ever has one position open at a time, so narratives are
        written and resolved strictly in order — with a positive score
        for a win, negative for a loss, and updates that pattern's real
        win/loss stats used by the refuse-threshold check above.
        """
        try:
            history = load_memory("trade_narratives", [])
            candidates = [h for h in history if h.get("outcome") is None]
            if not candidates:
                return
            target = candidates[-1]
            target["outcome"] = outcome
            target["narrative_score"] = round(pnl, 2) if outcome == "WIN" else -abs(round(pnl, 2))
            save_memory("trade_narratives", history)

            pattern_key = target.get("pattern_key")
            if pattern_key:
                memory = load_memory("trade_narrative_patterns", {})
                bucket = memory.setdefault(pattern_key, {"wins": 0, "trades": 0})
                bucket["trades"] += 1
                if outcome == "WIN":
                    bucket["wins"] += 1
                save_memory("trade_narrative_patterns", memory)
        except Exception as e:
            print(f"  [TradeNarrator] Outcome recording error: {e}")

    def get_recent(self, n: int = 10) -> list:
        try:
            history = load_memory("trade_narratives", [])
            return history[-n:][::-1]
        except Exception:
            return []
