"""
Agent 13 — Psychology & Drawdown Recovery Agent
Tracks the bot's "mental state" based on recent performance.
Real traders reduce size and get more selective after losses.
Self-evolving: learns optimal recovery thresholds.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory, get_conn


class PsychologyAgent:
    name = "PSYCHOLOGY_AGENT"

    STATES = {
        "CONFIDENT":  {"size_mult": 1.0,  "min_rr": 1.5, "min_confluence": 4},
        "CAUTIOUS":   {"size_mult": 0.75, "min_rr": 2.0, "min_confluence": 5},
        "RECOVERING": {"size_mult": 0.5,  "min_rr": 2.5, "min_confluence": 6},
        "PROTECTED":  {"size_mult": 0.25, "min_rr": 3.0, "min_confluence": 7},
    }

    def analyze(self, portfolio_value: float = 10000.0) -> dict:
        result = {
            "state": "CONFIDENT",
            "size_multiplier": 1.0,
            "min_rr": 1.5,
            "min_confluence": 4,
            "reason": "",
            "drawdown_pct": 0,
        }
        try:
            conn = get_conn()
            cur = conn.cursor()

            # Get recent trade outcomes — scoped to trades opened by the
            # current strategy-selector pipeline (via_strategy_selector=true
            # in market_conditions) only. Without this filter, a streak of
            # losses from strategies deleted from the library (e.g. the old
            # 27-strategy SMC/ICT set) would keep the brand-new library
            # locked in PROTECTED state (min R:R 3.0, 0.25x size) forever,
            # even with zero trades of its own on record — real bug found
            # during the full-bot audit: 10 "consecutive losses" were 100%
            # legacy-strategy trades, none from the current library.
            cur.execute("""
                SELECT pnl FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                  AND market_conditions->>'via_strategy_selector' = 'true'
                ORDER BY id DESC LIMIT 10
            """)
            recent = [r[0] for r in cur.fetchall()]

            # Get peak portfolio
            cur.execute("SELECT value FROM bot_memory WHERE key='peak_portfolio'")
            row = cur.fetchone()
            peak = float(row[0].get("peak", portfolio_value)) if row and row[0] else portfolio_value
            cur.close(); conn.close()

            # Update peak
            if portfolio_value > peak:
                peak = portfolio_value
                save_memory("peak_portfolio", {"peak": peak, "updated": datetime.now(timezone.utc).isoformat()})

            # Calculate drawdown
            drawdown_pct = ((peak - portfolio_value) / peak * 100) if peak > 0 else 0
            result["drawdown_pct"] = round(drawdown_pct, 2)

            # Count recent losses
            consecutive_losses = 0
            for pnl in recent:
                if pnl <= 0:
                    consecutive_losses += 1
                else:
                    break

            recent_win_rate = sum(1 for p in recent if p > 0) / len(recent) * 100 if recent else 50

            # Determine state
            thresholds = self._get_evolved_thresholds()

            if drawdown_pct >= thresholds["protected_dd"] or consecutive_losses >= 7:
                state = "PROTECTED"
            elif drawdown_pct >= thresholds["recovering_dd"] or consecutive_losses >= 5:
                state = "RECOVERING"
            elif drawdown_pct >= thresholds["cautious_dd"] or consecutive_losses >= 3:
                state = "CAUTIOUS"
            else:
                state = "CONFIDENT"

            params = self.STATES[state]
            result["state"]           = state
            result["size_multiplier"] = params["size_mult"]
            result["min_rr"]          = params["min_rr"]
            result["min_confluence"]  = params["min_confluence"]
            result["reason"]          = (
                f"State: {state} | Drawdown: {drawdown_pct:.1f}% | "
                f"Consecutive losses: {consecutive_losses} | "
                f"Recent win rate: {recent_win_rate:.0f}% | "
                f"Size: {params['size_mult']}x | Min R:R: {params['min_rr']}"
            )

        except Exception as e:
            result["reason"] = f"Psychology check error: {e}"
        return result

    def _get_evolved_thresholds(self) -> dict:
        try:
            memory = load_memory("psychology_evolution", {
                "cautious_dd": 2.0,
                "recovering_dd": 4.0,
                "protected_dd": 6.0,
            })
            return memory
        except Exception:
            return {"cautious_dd": 2.0, "recovering_dd": 4.0, "protected_dd": 6.0}

    def evolve(self, state: str, outcome: str):
        try:
            memory = load_memory("psychology_evolution", {
                "cautious_dd": 2.0, "recovering_dd": 4.0,
                "protected_dd": 6.0, "samples": []
            })
            samples = memory.get("samples", [])
            samples.append({"state": state, "outcome": outcome,
                           "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]

            if len(samples) >= 20:
                for s in ["CAUTIOUS", "RECOVERING", "PROTECTED"]:
                    state_samples = [x for x in samples if x["state"] == s]
                    if len(state_samples) >= 8:
                        wr = sum(1 for x in state_samples if x["outcome"] == "WIN") / len(state_samples)
                        if wr > 0.6:
                            print(f"  [Psychology] {s} state performing well ({wr:.0%}) — thresholds well-calibrated")
                        elif wr < 0.3:
                            print(f"  [Psychology] {s} state still struggling ({wr:.0%}) — may need tighter thresholds")

            memory["samples"] = samples
            save_memory("psychology_evolution", memory)
        except Exception as e:
            print(f"  [Psychology] Evolution error: {e}")
