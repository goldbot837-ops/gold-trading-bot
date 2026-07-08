"""
Agent 9 — Trade Management Agent
Actively manages open positions after entry.
Self-evolving: learns optimal breakeven and partial TP levels.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory
from agents.agent_memory import record_mid_trade_signal


class TradeManagerAgent:
    name = "TRADE_MANAGER_AGENT"

    def manage(self, broker, feed) -> list:
        """
        Runs every 5 minutes on all open positions.
        Actions: move SL to breakeven, partial TP, early exit on structure shift.
        Returns list of actions taken.
        """
        actions = []
        try:
            params = self._get_evolved_params()
            tick = feed.get_price("GOLD")
            current_price = tick["price"]

            for pos_id, pos in list(broker.positions.items()):
                entry = pos.open_fill.price_final
                sl    = pos.stop_loss
                tp    = pos.take_profit
                side  = pos.side

                risk   = abs(entry - sl)
                reward = abs(entry - tp)
                if risk == 0:
                    continue

                if side == "LONG":
                    current_r = (current_price - entry) / risk
                else:
                    current_r = (entry - current_price) / risk

                # Mid-trade feedback: let agents react to how this trade is
                # developing right now instead of waiting for it to close.
                try:
                    record_mid_trade_signal(pos_id, current_r)
                except Exception as mfe:
                    print(f"  [TradeManager] Mid-trade feedback error: {mfe}")

                # Move SL to breakeven after evolved BE_R reached
                be_r = params["breakeven_r"]
                if current_r >= be_r and side == "LONG" and sl < entry:
                    try:
                        broker.modify_stop(pos_id, entry + 0.10)
                        actions.append(f"Moved SL to breakeven on {pos_id} (LONG at ${entry:.2f}, now at {current_r:.1f}R)")
                        self._record_action("breakeven", current_r, pos_id)
                    except Exception as me:
                        print(f"  [TradeManager] Breakeven modify error: {me}")

                elif current_r >= be_r and side == "SHORT" and sl > entry:
                    try:
                        broker.modify_stop(pos_id, entry - 0.10)
                        actions.append(f"Moved SL to breakeven on {pos_id} (SHORT at ${entry:.2f}, now at {current_r:.1f}R)")
                        self._record_action("breakeven", current_r, pos_id)
                    except Exception as me:
                        print(f"  [TradeManager] Breakeven modify error: {me}")

                # Tighten SL at evolved trail_r
                trail_r = params["trail_r"]
                if current_r >= trail_r:
                    if side == "LONG":
                        new_sl = current_price - (risk * 0.5)
                        if new_sl > sl:
                            try:
                                broker.modify_stop(pos_id, new_sl)
                                actions.append(f"Trailing SL tightened on {pos_id} to ${new_sl:.2f} at {current_r:.1f}R")
                            except Exception:
                                pass
                    else:
                        new_sl = current_price + (risk * 0.5)
                        if new_sl < sl:
                            try:
                                broker.modify_stop(pos_id, new_sl)
                                actions.append(f"Trailing SL tightened on {pos_id} to ${new_sl:.2f} at {current_r:.1f}R")
                            except Exception:
                                pass

            if actions:
                for a in actions:
                    print(f"  [TradeManager] {a}")
            else:
                pass

        except Exception as e:
            print(f"  [TradeManager] Error: {e}")

        return actions

    def _get_evolved_params(self) -> dict:
        try:
            memory = load_memory("trade_manager_evolution", {
                "breakeven_r": 1.0,
                "trail_r": 2.0,
                "samples": []
            })
            return {
                "breakeven_r": float(memory.get("breakeven_r", 1.0)),
                "trail_r":     float(memory.get("trail_r", 2.0)),
            }
        except Exception:
            return {"breakeven_r": 1.0, "trail_r": 2.0}

    def _record_action(self, action_type: str, r_at_action: float, pos_id: str):
        try:
            memory = load_memory("trade_manager_evolution", {
                "breakeven_r": 1.0, "trail_r": 2.0, "samples": []
            })
            samples = memory.get("samples", [])
            samples.append({
                "action": action_type,
                "r_at_action": r_at_action,
                "pos_id": pos_id,
                "time": datetime.now(timezone.utc).isoformat(),
                "outcome": None
            })
            samples = samples[-200:]
            memory["samples"] = samples
            save_memory("trade_manager_evolution", memory)
        except Exception as e:
            print(f"  [TradeManager] Record error: {e}")

    def record_outcome(self, pos_id: str, final_r: float, outcome: str):
        """Called when a trade closes — links outcome to management actions."""
        try:
            memory = load_memory("trade_manager_evolution", {
                "breakeven_r": 1.0, "trail_r": 2.0, "samples": []
            })
            samples = memory.get("samples", [])
            for s in samples:
                if s.get("pos_id") == pos_id and s.get("outcome") is None:
                    s["outcome"] = outcome
                    s["final_r"] = final_r

            # Self-evolve: adjust breakeven_r if evidence is strong enough
            be_samples = [s for s in samples if s.get("action") == "breakeven" and s.get("outcome")]
            if len(be_samples) >= 15:
                wins = sum(1 for s in be_samples if s["outcome"] == "WIN")
                win_rate = wins / len(be_samples)
                old_be = memory["breakeven_r"]
                if win_rate < 0.4:
                    memory["breakeven_r"] = max(0.5, memory["breakeven_r"] - 0.1)
                elif win_rate > 0.7:
                    memory["breakeven_r"] = min(2.0, memory["breakeven_r"] + 0.1)
                if memory["breakeven_r"] != old_be:
                    print(f"  [TradeManager] Self-evolved breakeven_r: {old_be:.1f} → {memory['breakeven_r']:.1f}R")

            memory["samples"] = samples
            save_memory("trade_manager_evolution", memory)
        except Exception as e:
            print(f"  [TradeManager] Outcome error: {e}")
