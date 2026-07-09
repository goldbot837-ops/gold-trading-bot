"""
Agent 9 — Trade Management Agent
Actively manages open positions after entry.
Self-evolving: learns optimal breakeven and partial TP levels.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory, save_trade
from agents.agent_memory import record_mid_trade_signal


class TradeManagerAgent:
    name = "TRADE_MANAGER_AGENT"

    def manage(self, broker, feed) -> list:
        """
        Runs every 5 minutes on all open positions.
        Actions: partial take-profit, move SL to breakeven, trail the stop.
        Returns list of actions taken.
        """
        actions = []
        try:
            params = self._get_evolved_params()
            tick = feed.get_price("GOLD")
            current_price = tick["price"]

            # Forget partial-TP state for any position that's no longer open
            # (fully closed since the last cycle) so this doesn't grow forever.
            partial_taken = load_memory("partial_tp_taken", {})
            still_open_ids = set(broker.positions.keys())
            pruned = {k: v for k, v in partial_taken.items() if k in still_open_ids}
            if len(pruned) != len(partial_taken):
                save_memory("partial_tp_taken", pruned)
            partial_taken = pruned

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

                # Partial profit-taking: once, at the evolved partial_tp_r
                # level, close partial_tp_pct of the position and let the
                # remainder ride to the original target with its own
                # breakeven/trailing management continuing normally.
                partial_r   = params["partial_tp_r"]
                partial_pct = params["partial_tp_pct"]
                if (partial_pct > 0 and current_r >= partial_r
                        and pos_id not in partial_taken and pos.quantity > 0):
                    try:
                        db_open = load_memory("open_positions", {})
                        strategy_name = db_open.get(pos_id, {}).get("strategy", "unknown")
                        partial_pos = broker.close_partial(pos_id, fraction=partial_pct, reason=f"partial_tp_{partial_r}R")
                        save_trade({
                            "trade_id": partial_pos.id, "symbol": partial_pos.symbol, "side": partial_pos.side,
                            "open_price": partial_pos.open_fill.price_final, "close_price": partial_pos.close_fill.price_final,
                            "quantity": partial_pos.quantity, "pnl": partial_pos.pnl,
                            "fees": partial_pos.open_fill.fee_amt + partial_pos.close_fill.fee_amt,
                            "open_time": partial_pos.open_time, "close_time": partial_pos.close_time,
                            "close_reason": partial_pos.close_reason, "duration_hrs": 0,
                            "market_conditions": {"strategy": strategy_name, "entry_type": "PARTIAL_TP", "parent_trade": pos_id},
                        })
                        partial_taken[pos_id] = True
                        save_memory("partial_tp_taken", partial_taken)
                        actions.append(f"Partial TP: closed {int(partial_pct*100)}% of {pos_id} at {current_r:.1f}R (PnL ${partial_pos.pnl:+.2f})")
                        self._record_action("partial_tp", current_r, pos_id)
                        try:
                            from notifier import notify_trade_closed
                            notify_trade_closed(side=partial_pos.side, open_price=partial_pos.open_fill.price_final,
                                                 close_price=partial_pos.close_fill.price_final, pnl=partial_pos.pnl,
                                                 reason=f"partial_tp_{partial_r}R", strategy=strategy_name)
                        except Exception:
                            pass
                    except Exception as pte:
                        print(f"  [TradeManager] Partial TP error: {pte}")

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
                "partial_tp_r": 1.5,
                "partial_tp_pct": 0.5,
                "samples": []
            })
            return {
                "breakeven_r":    float(memory.get("breakeven_r", 1.0)),
                "trail_r":        float(memory.get("trail_r", 2.0)),
                "partial_tp_r":   float(memory.get("partial_tp_r", 1.5)),
                "partial_tp_pct": float(memory.get("partial_tp_pct", 0.5)),
            }
        except Exception:
            return {"breakeven_r": 1.0, "trail_r": 2.0, "partial_tp_r": 1.5, "partial_tp_pct": 0.5}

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
                "breakeven_r": 1.0, "trail_r": 2.0,
                "partial_tp_r": 1.5, "partial_tp_pct": 0.5, "samples": []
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

            # Self-evolve: adjust partial_tp_r the same way — if trades that
            # got a partial take-profit still win on the remainder often,
            # taking partials earlier (lower R) locks in more; if they don't,
            # wait for a bigger move first.
            ptp_samples = [s for s in samples if s.get("action") == "partial_tp" and s.get("outcome")]
            if len(ptp_samples) >= 15:
                wins = sum(1 for s in ptp_samples if s["outcome"] == "WIN")
                win_rate = wins / len(ptp_samples)
                old_ptp = memory["partial_tp_r"]
                if win_rate < 0.4:
                    memory["partial_tp_r"] = min(3.0, memory["partial_tp_r"] + 0.25)
                elif win_rate > 0.7:
                    memory["partial_tp_r"] = max(0.5, memory["partial_tp_r"] - 0.25)
                if memory["partial_tp_r"] != old_ptp:
                    print(f"  [TradeManager] Self-evolved partial_tp_r: {old_ptp:.2f} → {memory['partial_tp_r']:.2f}R")

            memory["samples"] = samples
            save_memory("trade_manager_evolution", memory)
        except Exception as e:
            print(f"  [TradeManager] Outcome error: {e}")

    def get_stats(self) -> dict:
        """Current evolved parameters + recent management actions, for the dashboard."""
        try:
            memory = load_memory("trade_manager_evolution", {
                "breakeven_r": 1.0, "trail_r": 2.0,
                "partial_tp_r": 1.5, "partial_tp_pct": 0.5, "samples": []
            })
            samples = memory.get("samples", [])
            completed = [s for s in samples if s.get("outcome")]
            by_action = {}
            for s in completed:
                a = s["action"]
                by_action.setdefault(a, {"trades": 0, "wins": 0})
                by_action[a]["trades"] += 1
                if s["outcome"] == "WIN":
                    by_action[a]["wins"] += 1
            for a, d in by_action.items():
                d["win_rate"] = round(d["wins"] / d["trades"] * 100, 1) if d["trades"] else 0
            return {
                "breakeven_r":    round(float(memory.get("breakeven_r", 1.0)), 2),
                "trail_r":        round(float(memory.get("trail_r", 2.0)), 2),
                "partial_tp_r":   round(float(memory.get("partial_tp_r", 1.5)), 2),
                "partial_tp_pct": round(float(memory.get("partial_tp_pct", 0.5)), 2),
                "by_action": by_action,
                "recent_actions": samples[-10:][::-1],
            }
        except Exception as e:
            return {"error": str(e)}
