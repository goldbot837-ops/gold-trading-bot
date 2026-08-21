"""
Signal Outcome Tracker & Auto-Resolution for GoldBot v3.0 — Phase 21.

Polls unresolved Advanced Analysis signals, downloads historical price data from
yfinance, and automatically calculates real-world outcomes (WIN, LOSS, etc.)
according to stop loss, entry zones, and take-profit targets.
"""
import logging
import json
from datetime import datetime, timezone, timedelta
import pandas as pd
import yfinance as yf

from database import _pool_conn, load_memory, save_memory
from advanced.market import resolve_instrument
from advanced.journal import record_lesson

log = logging.getLogger("advanced.outcome_tracker")


def get_unresolved_signals():
    """Retrieve all signals from database that do not have an outcome resolved yet."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT signal_num, verdict, bias, entry_low, entry_high, stop_loss,
                       target_1, target_2, target_3, payload, created_at
                FROM adv_signals
                WHERE signal_num NOT IN (SELECT DISTINCT signal_num FROM adv_lessons)
                ORDER BY signal_num ASC
            """)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        log.error("Failed to retrieve unresolved signals: %s", e)
        return []


def auto_resolve_signals() -> int:
    """
    Scan all unresolved signals, fetch historical price data, and record lessons
    for any signals that have hit their SL/TP targets or expired.
    """
    unresolved = get_unresolved_signals()
    if not unresolved:
        return 0

    resolved_count = 0
    now_utc = datetime.now(timezone.utc)

    for sig in unresolved:
        signal_num = sig["signal_num"]
        created_at = sig["created_at"]
        verdict = sig["verdict"]
        bias = sig["bias"]
        entry_low = sig["entry_low"]
        entry_high = sig["entry_high"]
        stop_loss = sig["stop_loss"]
        target_1 = sig["target_1"]
        target_2 = sig["target_2"]
        target_3 = sig["target_3"]
        payload = sig["payload"] or {}

        # Cooldown check: do not scan the same active signal more than once every 5 minutes
        last_checked = load_memory(f"adv_sig_check_{signal_num}")
        if last_checked:
            try:
                last_checked_dt = datetime.fromisoformat(last_checked)
                if (now_utc - last_checked_dt).total_seconds() < 300:
                    continue
            except Exception:
                pass

        # Save check timestamp
        save_memory(f"adv_sig_check_{signal_num}", now_utc.isoformat())

        created_at_utc = created_at.replace(tzinfo=timezone.utc)
        hold_hours = payload.get("hold_horizon_hours") or 4
        expires_utc = created_at_utc + timedelta(hours=hold_hours)

        # 1. Non-directional/WAIT signals can be resolved as "waited_out" after expiry
        if verdict != "TRADE" or not bias or bias.upper() == "NEUTRAL":
            if now_utc > expires_utc:
                record_lesson(
                    signal_num=signal_num,
                    outcome="waited_out",
                    notes=f"Non-directional/WAIT signal expired at {expires_utc.strftime('%Y-%m-%d %H:%M UTC')}."
                )
                resolved_count += 1
            continue

        # 2. Directional TRADE signals need price tracking
        instrument = payload.get("instrument") or "XAU/USD"
        try:
            inst = resolve_instrument(instrument)
            yf_ticker = inst["yf"]
        except Exception as e:
            log.warning("Skipping auto-resolve for signal #%s: unknown instrument %s: %s", signal_num, instrument, e)
            continue

        # Fetch candles starting from created_at
        start_str = (created_at_utc - timedelta(days=1)).strftime("%Y-%m-%d")
        end_str = (now_utc + timedelta(days=1)).strftime("%Y-%m-%d")

        try:
            # Download 5m data. For older signals, yfinance doesn't retain 5m data beyond 60 days,
            # so we fall back to 1h data if needed.
            interval = "5m"
            if (now_utc - created_at_utc).days > 55:
                interval = "1h"

            df = yf.download(yf_ticker, start=start_str, end=end_str, interval=interval, auto_adjust=True, progress=False)
            if df is None or df.empty:
                continue

            # Flatten MultiIndex columns if present. yfinance returns
            # (ticker, field) MultiIndex columns even for a single ticker, so
            # row["Open"] would otherwise be a Series and float() below raises.
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)

        except Exception as e:
            log.error("Failed to download yfinance data for ticker %s: %s", yf_ticker, e)
            continue

        # Trace candles chronologically starting from signal creation time
        candles = []
        for index, row in df.iterrows():
            c_time = index.to_pydatetime().replace(tzinfo=timezone.utc)
            if c_time >= created_at_utc:
                candles.append({
                    "time": c_time,
                    "open": float(row["Open"]),
                    "high": float(row["High"]),
                    "low": float(row["Low"]),
                    "close": float(row["Close"]),
                })

        if not candles:
            continue

        # Trace execution rules
        entry_triggered = False
        trigger_time = None
        sl_hit = False
        sl_time = None
        highest_target_hit = 0  # 0: none, 1: target_1, 2: target_2, 3: target_3
        target_hit_times = {}

        targets = [t for t in (target_1, target_2, target_3) if t is not None]

        for candle in candles:
            c_time = candle["time"]
            c_high = candle["high"]
            c_low = candle["low"]

            if not entry_triggered:
                # Check if entry is triggered (must be within the validity/entry window)
                if c_time <= expires_utc:
                    if entry_low is not None and entry_high is not None:
                        low_bound = min(entry_low, entry_high)
                        high_bound = max(entry_low, entry_high)
                        if c_low <= high_bound and c_high >= low_bound:
                            entry_triggered = True
                            trigger_time = c_time
                    else:
                        entry_triggered = True
                        trigger_time = created_at_utc
                elif c_time > expires_utc:
                    # Past expiry window without triggering
                    break

            if entry_triggered:
                # Check target and stop levels
                if bias.upper() == "LONG":
                    if stop_loss is not None and c_low <= stop_loss:
                        sl_hit = True
                        sl_time = c_time
                        break

                    for i, target in enumerate(targets):
                        target_num = i + 1
                        if c_high >= target:
                            if target_num > highest_target_hit:
                                highest_target_hit = target_num
                                target_hit_times[target_num] = c_time

                    if highest_target_hit == len(targets):
                        break

                elif bias.upper() == "SHORT":
                    if stop_loss is not None and c_high >= stop_loss:
                        sl_hit = True
                        sl_time = c_time
                        break

                    for i, target in enumerate(targets):
                        target_num = i + 1
                        if c_low <= target:
                            if target_num > highest_target_hit:
                                highest_target_hit = target_num
                                target_hit_times[target_num] = c_time

                    if highest_target_hit == len(targets):
                        break

        # Evaluate final outcome
        outcome = None
        notes = ""

        if not entry_triggered:
            if now_utc > expires_utc:
                outcome = "waited_out"
                notes = f"Validity window expired at {expires_utc.strftime('%Y-%m-%d %H:%M UTC')} without triggering entry."
        else:
            # Position was opened
            if sl_hit:
                if highest_target_hit == 0:
                    outcome = "hit_sl"
                    notes = f"Entry triggered at {trigger_time.strftime('%Y-%m-%d %H:%M UTC')}. Stop loss hit at {sl_time.strftime('%Y-%m-%d %H:%M UTC')} before hitting targets."
                else:
                    outcome = "target_partial"
                    notes = f"Entry triggered at {trigger_time.strftime('%Y-%m-%d %H:%M UTC')}. Hit TP{highest_target_hit} but subsequently hit SL."
            elif highest_target_hit == len(targets) and len(targets) > 0:
                outcome = "hit_target"
                tp3_time = target_hit_times[len(targets)]
                notes = f"Entry triggered at {trigger_time.strftime('%Y-%m-%d %H:%M UTC')}. Hit full targets (TP{len(targets)}) at {tp3_time.strftime('%Y-%m-%d %H:%M UTC')}."
            else:
                # Still active or reached maximum holding window (48 hours)
                max_holding = created_at_utc + timedelta(hours=48)
                if now_utc > max_holding:
                    if highest_target_hit > 0:
                        outcome = "target_partial"
                        notes = f"Hit TP{highest_target_hit} and reached max holding window of 48h without hitting full targets or SL."
                    else:
                        outcome = "no_resolution"
                        notes = f"Reached max holding window of 48h without hitting SL or targets."

        if outcome:
            record_lesson(
                signal_num=signal_num,
                outcome=outcome,
                notes=notes,
                payload={
                    "auto_resolved": True,
                    "entry_triggered": entry_triggered,
                    "trigger_time": trigger_time.isoformat() if trigger_time else None,
                    "highest_target_hit": highest_target_hit,
                    "sl_hit": sl_hit,
                    "sl_time": sl_time.isoformat() if sl_time else None,
                    "resolved_at": now_utc.isoformat()
                }
            )
            resolved_count += 1

    return resolved_count
