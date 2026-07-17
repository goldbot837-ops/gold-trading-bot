"""
Humanoid Layer 1 — Emotional Discipline System
Tracks the bot's own trading "emotional state" from real, recent closed-
trade outcomes and applies it as a size/consensus gate before every
trade — mirrors how an experienced trader tightens up after losses and
stays measured (not overconfident) after wins, instead of trading every
setup with identical size and confidence regardless of recent history.

States: CONFIDENT, NORMAL, CAUTIOUS, PROTECTED, COOLING_DOWN.
Recomputed fresh from the DB on every call rather than persisted as the
source of truth — a restart can't leave it stuck in a stale state, the
same stateless-by-design convention used throughout strategy_library.py.
"""
from datetime import datetime, timezone, timedelta
from database import save_memory, get_all_trades


class EmotionalDisciplineAgent:
    name = "EMOTIONAL_DISCIPLINE"

    CONSECUTIVE_WIN_TRIGGER = 2
    CONSECUTIVE_WIN_BOOST = 1.2
    CONSECUTIVE_LOSS_TRIGGER = 2
    PROTECTED_SIZE_MULT = 0.5
    PROTECTED_MIN_CONSENSUS = 12
    BIG_LOSS_PCT = 0.01          # single loss > 1% of portfolio
    BIG_LOSS_PAUSE_HOURS = 2
    BIG_WIN_PCT = 0.02           # single win > 2% of portfolio
    BIG_WIN_COOLDOWN_MINUTES = 30
    DEFAULT_MIN_CONSENSUS = 9    # matches Orchestrator._consensus()'s existing 9/12 gate

    def analyze(self, portfolio_value: float) -> dict:
        try:
            # Scoped to trades opened by the current strategy-selector
            # pipeline only (market_conditions.via_strategy_selector=True) —
            # otherwise a loss streak from strategies since removed from the
            # library (found live during a full-bot audit: 10 straight
            # legacy-strategy losses) permanently locks the brand-new
            # library into PROTECTED state (12/12 consensus required, 0.5x
            # size) before it has traded even once on its own merits.
            trades = get_all_trades()
            closed = [t for t in trades if t.get("pnl") is not None and t.get("close_time")
                      and (t.get("market_conditions") or {}).get("via_strategy_selector")]
            closed.sort(key=lambda t: str(t["close_time"]), reverse=True)

            if not closed:
                return self._finalize("NORMAL", 1.0, self.DEFAULT_MIN_CONSENSUS,
                                       "No closed-trade history yet — default state", None)

            now = datetime.now(timezone.utc)
            last = closed[0]
            last_close = self._parse_time(last.get("close_time"))
            last_pnl_pct = (last["pnl"] / portfolio_value) if portfolio_value else 0

            # Hard gates first — a mandatory pause/cooldown window overrides
            # whatever the streak state would otherwise say.
            if last_close and last_pnl_pct <= -self.BIG_LOSS_PCT:
                pause_until = last_close + timedelta(hours=self.BIG_LOSS_PAUSE_HOURS)
                if now < pause_until:
                    return self._finalize(
                        "COOLING_DOWN", 0.0, 15,
                        f"Mandatory pause after a {last_pnl_pct*100:.2f}% portfolio loss — resumes {pause_until.isoformat()}",
                        pause_until)

            if last_close and last_pnl_pct >= self.BIG_WIN_PCT:
                cooldown_until = last_close + timedelta(minutes=self.BIG_WIN_COOLDOWN_MINUTES)
                if now < cooldown_until:
                    return self._finalize(
                        "COOLING_DOWN", 0.75, 10,
                        f"Cooldown after a {last_pnl_pct*100:.2f}% portfolio win — resumes {cooldown_until.isoformat()}",
                        cooldown_until)

            # Consecutive win/loss streak, most-recent trade first
            streak_won = None
            streak = 0
            for t in closed:
                won = t["pnl"] > 0
                if streak_won is None:
                    streak_won, streak = won, 1
                elif won == streak_won:
                    streak += 1
                else:
                    break

            if streak_won is True and streak >= self.CONSECUTIVE_WIN_TRIGGER:
                return self._finalize("CONFIDENT", self.CONSECUTIVE_WIN_BOOST, self.DEFAULT_MIN_CONSENSUS,
                                       f"{streak} consecutive wins — confidence boosted", None)
            if streak_won is False and streak >= self.CONSECUTIVE_LOSS_TRIGGER:
                return self._finalize("PROTECTED", self.PROTECTED_SIZE_MULT, self.PROTECTED_MIN_CONSENSUS,
                                       f"{streak} consecutive losses — protected mode active", None)
            if streak_won is False and streak == 1:
                return self._finalize("CAUTIOUS", 0.85, 10,
                                       "Just took a loss — trading cautiously", None)

            return self._finalize("NORMAL", 1.0, self.DEFAULT_MIN_CONSENSUS, "No active streak", None)
        except Exception as e:
            return self._finalize("NORMAL", 1.0, self.DEFAULT_MIN_CONSENSUS,
                                   f"Emotional discipline error: {e} — defaulting to normal", None)

    def _finalize(self, state, size_mult, min_consensus, reason, pause_until):
        result = {
            "state": state,
            "size_multiplier": size_mult,
            "min_consensus_required": min_consensus,
            "trade_allowed": size_mult > 0,
            "reason": reason,
            "pause_until": pause_until.isoformat() if pause_until else None,
            "time": datetime.now(timezone.utc).isoformat(),
        }
        try:
            save_memory("emotional_discipline_state", result)
        except Exception:
            pass
        return result

    def _parse_time(self, t):
        try:
            if t is None:
                return None
            if isinstance(t, str):
                return datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(timezone.utc)
            return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
        except Exception:
            return None
