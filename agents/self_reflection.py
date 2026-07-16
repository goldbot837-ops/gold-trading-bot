"""
Humanoid Layer 5 — Self-Reflection Engine
Once per day, after 22:00 UTC, generates a real performance report from
that day's actual closed trades — what won, what lost, what time of day,
which strategy, and a written plan for the next session. Mirrors how an
experienced trader reviews their own day rather than trading the next
session with zero memory of the last one.

No cron/scheduler exists in this codebase — this is designed to be
called every cycle (maybe_generate()) and only actually produces a new
report the first time it's called on/after 22:00 UTC each day, tracked
via a stored last_report_date so a restart or repeated calls the same
day can't double-generate.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory, get_all_trades


class SelfReflectionAgent:
    name = "SELF_REFLECTION"
    TRIGGER_HOUR_UTC = 22

    def maybe_generate(self) -> dict:
        now = datetime.now(timezone.utc)
        today_str = now.strftime("%Y-%m-%d")
        try:
            state = load_memory("self_reflection_state", {})
            if now.hour < self.TRIGGER_HOUR_UTC:
                return {"generated": False, "reason": "Before 22:00 UTC trigger"}
            if state.get("last_report_date") == today_str:
                return {"generated": False, "reason": "Already generated today's report"}

            report = self._generate_report(now, today_str)
            state["last_report_date"] = today_str
            save_memory("self_reflection_state", state)
            return {"generated": True, "report": report}
        except Exception as e:
            return {"generated": False, "reason": f"Self-reflection error: {e}"}

    def _generate_report(self, now, today_str) -> dict:
        trades = get_all_trades()
        today_trades = [t for t in trades if t.get("close_time") and str(t["close_time"]).startswith(today_str)]
        wins = [t for t in today_trades if (t.get("pnl") or 0) > 0]
        losses = [t for t in today_trades if (t.get("pnl") or 0) <= 0]

        loss_strategies, win_strategies, loss_hours = {}, {}, {}
        for t in losses:
            strat = (t.get("market_conditions") or {}).get("strategy", "unknown")
            loss_strategies[strat] = loss_strategies.get(strat, 0) + 1
            try:
                hour = datetime.fromisoformat(str(t["open_time"]).replace("Z", "+00:00")).hour
                loss_hours[hour] = loss_hours.get(hour, 0) + 1
            except Exception:
                pass
        for t in wins:
            strat = (t.get("market_conditions") or {}).get("strategy", "unknown")
            win_strategies[strat] = win_strategies.get(strat, 0) + 1

        insights = []
        if loss_strategies:
            worst = max(loss_strategies.items(), key=lambda x: x[1])
            insights.append(f"{worst[0]} accounted for {worst[1]}/{len(losses)} of today's losses")
        if win_strategies:
            best = max(win_strategies.items(), key=lambda x: x[1])
            insights.append(f"{best[0]} was today's most reliable winner ({win_strategies[best[0]]} wins)")
        if loss_hours:
            worst_hour = max(loss_hours.items(), key=lambda x: x[1])
            insights.append(f"Losses clustered around {worst_hour[0]:02d}:00 UTC ({worst_hour[1]} losses)")
        if not today_trades:
            insights.append("No trades today — nothing to analyze")

        total_pnl = sum((t.get("pnl") or 0) for t in today_trades)
        win_rate = (len(wins) / len(today_trades) * 100) if today_trades else 0.0

        plan = []
        if today_trades and win_rate < 40:
            plan.append("Win rate was weak today — reduce size and tighten the conviction threshold for tomorrow's session.")
        if loss_strategies:
            worst_strat = max(loss_strategies.items(), key=lambda x: x[1])[0]
            plan.append(f"Watch {worst_strat} closely tomorrow — it drove today's biggest losses.")
        if not today_trades:
            plan.append("No trades today — nothing to adjust, stay with current thresholds.")
        if not plan:
            plan.append("Solid session — no material adjustments recommended for tomorrow.")

        report = {
            "date": today_str,
            "total_trades": len(today_trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(win_rate, 1),
            "total_pnl": round(total_pnl, 2),
            "loss_strategy_breakdown": loss_strategies,
            "win_strategy_breakdown": win_strategies,
            "insights": insights,
            "trading_plan": plan,
            "generated_at": now.isoformat(),
        }

        history = load_memory("self_reflection_reports", [])
        history.append(report)
        history = history[-60:]
        save_memory("self_reflection_reports", history)
        return report

    def get_strategy_weight_adjustments(self) -> dict:
        """
        Self-evolving: the latest reflection nudges tomorrow's per-
        strategy size weight based on which strategies actually drove
        that day's wins/losses. Returned multipliers are meant to be
        combined with (not replace) each strategy's other sizing inputs.
        """
        try:
            reports = load_memory("self_reflection_reports", [])
            if not reports:
                return {}
            latest = reports[-1]
            adjustments = {}
            for strat, count in latest.get("loss_strategy_breakdown", {}).items():
                if count >= 2:
                    adjustments[strat] = adjustments.get(strat, 1.0) * 0.9
            for strat, count in latest.get("win_strategy_breakdown", {}).items():
                if count >= 2:
                    adjustments[strat] = adjustments.get(strat, 1.0) * 1.05
            return adjustments
        except Exception:
            return {}
