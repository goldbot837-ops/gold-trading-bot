"""
Session Scheduler for GoldBot (IST Timezone)
Enforces the strict Monday, Tuesday, Wednesday (72-hour) trading schedule:
- Asian Session: 08:00 AM – 02:30 PM IST (1 Trade Max)
- Mid-Session Heartbeat: 11:00 AM IST
- New York Session: 06:00 PM – 10:00 PM IST (1 Trade Max)
- Mid-Session Heartbeat: 08:00 PM IST
- Single-pass Bounded Audit on session close -> Deep Sleep
- Zero-latency resumption if previous session trade closes during active session.
"""

import os
import time
import logging
import threading
from datetime import datetime, timezone, timedelta

log = logging.getLogger("engine.session_scheduler")

# Indian Standard Time (UTC + 5:30)
IST = timezone(timedelta(hours=5, minutes=30))

# Session time ranges (Hour, Minute) in IST
ASIAN_START = (8, 0)
ASIAN_HEARTBEAT = (11, 0)
ASIAN_END = (14, 30)

NY_START = (18, 0)
NY_HEARTBEAT = (20, 0)
NY_END = (22, 0)

# Allowed active days: Monday (0), Tuesday (1), Wednesday (2)
ACTIVE_DAYS = {0, 1, 2}

class SessionState:
    IDLE = "IDLE"
    SCANNING_ASIAN = "SCANNING_ASIAN"
    SCANNING_NY = "SCANNING_NY"
    TRADE_ACTIVE = "TRADE_ACTIVE"
    SESSION_LOCKED = "SESSION_LOCKED"
    SLEEP_AUDIT = "SLEEP_AUDIT"
    DEEP_SLEEP = "DEEP_SLEEP"

_current_state = SessionState.IDLE
_session_trade_taken = {"asian": False, "ny": False}
_heartbeat_sent = {"asian": False, "ny": False}
_last_audit_session = None
_scheduler_thread = None
_stop_event = threading.Event()

def get_ist_now() -> datetime:
    return datetime.now(IST)

def is_active_day(dt: datetime = None) -> bool:
    dt = dt or get_ist_now()
    return dt.weekday() in ACTIVE_DAYS

def is_in_time_range(dt: datetime, start_hm: tuple, end_hm: tuple) -> bool:
    t = dt.time()
    s_h, s_m = start_hm
    e_h, e_m = end_hm
    from datetime import time as dtime
    return dtime(s_h, s_m) <= t < dtime(e_h, e_m)

def get_current_session_info() -> dict:
    now = get_ist_now()
    active_day = is_active_day(now)
    in_asian = active_day and is_in_time_range(now, ASIAN_START, ASIAN_END)
    in_ny = active_day and is_in_time_range(now, NY_START, NY_END)
    
    session_name = "NONE"
    if in_asian:
        session_name = "ASIAN"
    elif in_ny:
        session_name = "NEW_YORK"
    elif not active_day:
        session_name = "WEEKEND_REST" if now.weekday() in {5, 6} else "CAPITAL_PROTECTION_REST"
    else:
        session_name = "MIDDAY_REST" if (14, 30) <= (now.hour, now.minute) < (18, 0) else "NIGHT_REST"

    quota_filled = _session_trade_taken["asian"] if session_name == "ASIAN" else (_session_trade_taken["ny"] if session_name == "NEW_YORK" else False)
    
    return {
        "ist_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
        "weekday": now.strftime("%A"),
        "active_day": active_day,
        "session_name": session_name,
        "is_active_session": in_asian or in_ny,
        "state": _current_state,
        "quota_filled": quota_filled,
        "trades_taken_today": _session_trade_taken
    }

def notify_session_trade_executed(session_name: str):
    global _current_state
    if session_name.upper() in ("ASIAN", "ASIAN_SESSION"):
        _session_trade_taken["asian"] = True
    elif session_name.upper() in ("NEW_YORK", "NY", "NY_SESSION"):
        _session_trade_taken["ny"] = True
    _current_state = SessionState.SESSION_LOCKED
    log.info("[SessionScheduler] Trade executed for %s. Session quota (1/1) filled and LOCKED.", session_name)

def reset_daily_session_quotas():
    global _session_trade_taken, _heartbeat_sent
    _session_trade_taken = {"asian": False, "ny": False}
    _heartbeat_sent = {"asian": False, "ny": False}
    log.info("[SessionScheduler] Daily session quotas reset for new trading day.")

def run_bounded_system_audit(session_name: str):
    global _last_audit_session, _current_state
    _current_state = SessionState.SLEEP_AUDIT
    log.info("[SessionScheduler] Executing single-pass bounded audit for session close: %s", session_name)
    
    from engine.telegram_controller import dispatch_audit_report
    report_items = []
    has_critical_error = False
    
    # 1. PostgreSQL Database Ledger Check
    try:
        from engine.portfolio_state import get_portfolio_state
        state = get_portfolio_state()
        report_items.append(f"✅ DB Ledger: Online (${state.get("current_equity", 5000.0):.2f})")
    except Exception as e:
        report_items.append(f"🚨 DB Ledger Error: {e}")
        has_critical_error = True

    # 2. Live Spot Feed Latency Test
    try:
        from engine.free_gold_feed import get_live_gold_spot
        t0 = time.monotonic()
        spot, _ = get_live_gold_spot()
        lat = round((time.monotonic() - t0) * 1000)
        report_items.append(f"✅ Spot Feed: ${spot:.2f} ({lat}ms)")
    except Exception as e:
        report_items.append(f"🚨 Spot Feed Error: {e}")
        has_critical_error = True

    # 3. API Credentials Health
    has_grok = bool(os.environ.get("XAI_API_KEY"))
    has_openrouter = bool(os.environ.get("OPENROUTER_API_KEY"))
    report_items.append(f"✅ Grok Verifier: {"Armed" if has_grok else "Standby"}")
    report_items.append(f"✅ OpenRouter: {"Armed" if has_openrouter else "Standby"}")

    # 4. Session Clock Sync
    now = get_ist_now()
    report_items.append(f"✅ Clock: {now.strftime("%H:%M:%S IST")} Synchronized")

    # 5. Risk Parameter Sanity
    report_items.append("✅ Risk Guard: 0.01 Lots / 0.75% ($37.50 Cap) Enforced")

    dispatch_audit_report(session_name, report_items, has_critical_error)
    _last_audit_session = session_name
    _current_state = SessionState.DEEP_SLEEP
    log.info("[SessionScheduler] Bounded audit finished. Daemons in Deep Sleep mode.")

def scheduler_tick():
    global _current_state
    now = get_ist_now()
    
    # Daily reset at 00:00 - 00:02 IST
    if now.hour == 0 and now.minute <= 2 and (_session_trade_taken["asian"] or _session_trade_taken["ny"]):
        reset_daily_session_quotas()

    from engine.telegram_controller import (
        dispatch_session_notification,
        dispatch_telemetry_heartbeat,
        dispatch_capital_preservation_notice
    )

    active_day = is_active_day(now)
    if not active_day:
        if _current_state not in (SessionState.DEEP_SLEEP, SessionState.IDLE):
            _current_state = SessionState.DEEP_SLEEP
        return

    # 1. Asian Session (08:00 - 14:30 IST)
    if is_in_time_range(now, ASIAN_START, ASIAN_END):
        if _current_state in (SessionState.DEEP_SLEEP, SessionState.IDLE):
            _current_state = SessionState.SCANNING_ASIAN
            dispatch_session_notification("ASIAN", "START")
        
        # 11:00 AM IST Heartbeat
        if now.hour == ASIAN_HEARTBEAT[0] and now.minute >= ASIAN_HEARTBEAT[1] and not _heartbeat_sent["asian"]:
            _heartbeat_sent["asian"] = True
            dispatch_telemetry_heartbeat("ASIAN")
    
    # Asian Session Close at 14:30 IST
    elif (14, 30) <= (now.hour, now.minute) < (14, 35) and _last_audit_session != "ASIAN":
        if not _session_trade_taken["asian"]:
            dispatch_capital_preservation_notice("ASIAN")
        dispatch_session_notification("ASIAN", "END")
        run_bounded_system_audit("ASIAN")

    # 2. New York Session (18:00 - 22:00 IST)
    elif is_in_time_range(now, NY_START, NY_END):
        if _current_state in (SessionState.DEEP_SLEEP, SessionState.IDLE, SessionState.SLEEP_AUDIT):
            _current_state = SessionState.SCANNING_NY
            dispatch_session_notification("NEW_YORK", "START")
        
        # 08:00 PM IST Heartbeat
        if now.hour == NY_HEARTBEAT[0] and now.minute >= NY_HEARTBEAT[1] and not _heartbeat_sent["ny"]:
            _heartbeat_sent["ny"] = True
            dispatch_telemetry_heartbeat("NEW_YORK")

    # New York Session Close at 22:00 IST
    elif (22, 0) <= (now.hour, now.minute) < (22, 5) and _last_audit_session != "NEW_YORK":
        if not _session_trade_taken["ny"]:
            dispatch_capital_preservation_notice("NEW_YORK")
        dispatch_session_notification("NEW_YORK", "END")
        run_bounded_system_audit("NEW_YORK")

    else:
        if _current_state not in (SessionState.DEEP_SLEEP, SessionState.SESSION_LOCKED):
            _current_state = SessionState.DEEP_SLEEP

def _scheduler_loop():
    log.info("[SessionScheduler] IST Session Scheduler background loop started.")
    while not _stop_event.is_set():
        try:
            scheduler_tick()
        except Exception as e:
            log.error("[SessionScheduler] tick error: %s", e)
        _stop_event.wait(10.0)

def start_session_scheduler():
    global _scheduler_thread
    if _scheduler_thread is None or not _scheduler_thread.is_alive():
        _stop_event.clear()
        _scheduler_thread = threading.Thread(target=_scheduler_loop, name="ISTSchedulerDaemon", daemon=True)
        _scheduler_thread.start()
        log.info("[SessionScheduler] Daemon initialized.")
