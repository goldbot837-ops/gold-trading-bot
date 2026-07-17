"""
Agent 6 — Monitor & Self-Healing Agent
Watches the entire Gold Bot system every loop cycle.
Detects errors, inconsistencies, stuck states, and fixes them automatically.
"""

import json
from datetime import datetime, timezone, timedelta
from database import load_memory, save_memory


class MonitorAgent:
    name = "MONITOR_AGENT"

    def run(self, broker) -> dict:
        """
        Runs all health checks and auto-fixes what it can.
        Returns a report of what was found and fixed.
        """
        issues   = []
        fixed    = []
        warnings = []

        # Check 1: Orphaned open positions
        db_pos = load_memory("open_positions", {})
        broker_pos = broker.positions
        for pos_id, pos in db_pos.items():
            if pos_id not in broker_pos:
                open_time = datetime.fromisoformat(pos.get("open_time", "2000-01-01T00:00:00+00:00"))
                age_hours = (datetime.now(timezone.utc) - open_time).total_seconds() / 3600
                if age_hours > 24:
                    issues.append(f"Orphaned position {pos_id} in DB but not in broker memory (age: {age_hours:.1f}h)")
                    save_memory("open_positions", {})
                    fixed.append(f"Cleared orphaned position {pos_id} from DB")

        # Check 2: Stale open position (open too long without closing)
        for pos_id, pos in db_pos.items():
            open_time = datetime.fromisoformat(pos.get("open_time", "2000-01-01T00:00:00+00:00"))
            age_hours = (datetime.now(timezone.utc) - open_time).total_seconds() / 3600
            if age_hours > 48:
                issues.append(f"Position {pos_id} has been open for {age_hours:.1f} hours — possible stuck state")
                warnings.append(f"Consider manually reviewing position {pos_id}")

        # Check 3: All strategies paused simultaneously
        paused = load_memory("paused_strategies", {})
        all_strategies = ["POC", "POC_5M", "POC_SINGLE", "SMC_AGENT", "LONDON_ASIAN_SWEEP",
                           "HOURLY_CONFLUENCE", "EMA50_TREND", "SEASONALITY", "SESSION_OVERLAP_BREAKOUT"]
        all_paused = all(s in paused for s in all_strategies)
        if all_paused:
            issues.append("ALL strategies are paused simultaneously — bot is completely idle")
            oldest_paused = min(paused.items(), key=lambda x: x[1].get("paused_at", "9999"))
            strat_to_resume = oldest_paused[0]
            paused_copy = dict(paused)
            del paused_copy[strat_to_resume]
            save_memory("paused_strategies", paused_copy)
            fixed.append(f"Auto-resumed {strat_to_resume} to prevent complete bot idle state")

        # Check 4: Kill switch stuck ON for too long
        ks = load_memory("kill_switch", {"active": False})
        if ks.get("active"):
            activated_at = ks.get("activated_at", "")
            if activated_at:
                try:
                    activated = datetime.fromisoformat(activated_at)
                    if activated.tzinfo is None:
                        activated = activated.replace(tzinfo=timezone.utc)
                    hours_active = (datetime.now(timezone.utc) - activated).total_seconds() / 3600
                    if hours_active > 12:
                        issues.append(f"Kill switch has been ON for {hours_active:.1f} hours — possibly forgotten")
                        warnings.append("Kill switch may have been forgotten — review dashboard")
                except Exception:
                    pass

        # Check 5: News guard never successfully fetched (fails open now, not
        # closed — this is a heads-up that the filter is inactive, not that
        # trades are being blocked)
        from news_guard import _calendar_ever_succeeded
        if not _calendar_ever_succeeded():
            issues.append("NewsGuard has never successfully fetched the calendar — news blackout filter is inactive (trading continues normally, just without news-event filtering)")
            warnings.append("Check internet connectivity or ForexFactory (nfs.faireconomy.media) availability")

        # Check 6: Agent memory growing too large
        agent_mem = load_memory("agent_memory", {})
        for agent_name, records in agent_mem.items():
            if len(records) > 450:
                trimmed = records[-400:]
                agent_mem[agent_name] = trimmed
                fixed.append(f"Trimmed {agent_name} memory from {len(records)} to 400 records")
        if fixed:
            save_memory("agent_memory", agent_mem)

        # Check 7: Diagnostic lessons growing too large
        lessons = load_memory("diagnostic_lessons", [])
        if len(lessons) > 180:
            save_memory("diagnostic_lessons", lessons[-150:])
            fixed.append(f"Trimmed diagnostic lessons from {len(lessons)} to 150")

        # Check 8: Pending SL reviews stuck too long
        pending = load_memory("pending_sl_review", [])
        now = datetime.now(timezone.utc)
        fresh = []
        for item in pending:
            queued_at = datetime.fromisoformat(item["queued_at"])
            if queued_at.tzinfo is None:
                queued_at = queued_at.replace(tzinfo=timezone.utc)
            age_hours = (now - queued_at).total_seconds() / 3600
            if age_hours > 4:
                issues.append(f"SL review for {item['trade_id']} has been pending {age_hours:.1f}h — clearing")
            else:
                fresh.append(item)
        if len(fresh) != len(pending):
            save_memory("pending_sl_review", fresh)
            fixed.append(f"Cleared {len(pending) - len(fresh)} stale SL review(s)")

        # Save monitor report
        report = {
            "time":     datetime.now(timezone.utc).isoformat(),
            "issues":   issues,
            "fixed":    fixed,
            "warnings": warnings,
            "healthy":  len(issues) == 0,
        }
        history = load_memory("monitor_reports", [])
        history.append(report)
        history = history[-50:]
        save_memory("monitor_reports", history)

        if issues:
            print(f"  [MonitorAgent] Found {len(issues)} issue(s), fixed {len(fixed)}")
            for issue in issues:
                print(f"    ⚠️  {issue}")
            for fix in fixed:
                print(f"    ✅ {fix}")
        else:
            print(f"  [MonitorAgent] All systems healthy")

        return report
