"""
Execution Safety Gateway & Paper/Live Dispatcher for GoldBot.

Enforces 17 Hard Execution Conditions before sending any trade order to the
broker or paper execution engine.

Supported Staged Modes:
- PAPER (Default, safe mode)
- LIVE  (Requires explicit ADV_LIVE_EXECUTION_ENABLED=true in environment or DB)
"""

import os
import logging
import time
from datetime import datetime, timezone
from typing import Dict, Any, Tuple, Optional

from .contract import SignalContract
from .risk_engine import calculate_position_size, validate_risk_limits
from news_guard import safe_to_trade
from database import load_memory, save_memory, save_trade

log = logging.getLogger(__name__)

# Execution Modes
EXEC_MODE_PAPER = "PAPER"
EXEC_MODE_LIVE  = "LIVE"


def is_live_execution_enabled() -> bool:
    """Check whether live real-money execution is explicitly enabled."""
    env_live = os.environ.get("ADV_LIVE_EXECUTION_ENABLED", "false").lower() == "true"
    if env_live:
        return True
    try:
        mem_settings = load_memory("adv_execution_settings", {"mode": "PAPER"})
        return mem_settings.get("mode") == "LIVE"
    except Exception:
        return False


def get_execution_mode() -> str:
    """Return active execution mode: 'PAPER' or 'LIVE'."""
    return EXEC_MODE_LIVE if is_live_execution_enabled() else EXEC_MODE_PAPER


def evaluate_execution_eligibility(
    contract: SignalContract,
    account_equity: float = 10000.0,
    current_daily_loss: float = 0.0,
    open_position_count: int = 0
) -> Tuple[bool, str, str, Dict[str, Any]]:
    """
    Evaluates 17 Hard Execution Conditions.
    Returns (eligible: bool, code: str, reason: str, details: dict).
    """
    # 1. Verdict == TRADE
    if contract.verdict != "TRADE":
        return False, "VERDICT_WAIT", f"Signal verdict is '{contract.verdict}' (must be TRADE)", {}

    # 2. Direction Valid
    if contract.direction not in ("BUY", "SELL"):
        return False, "INVALID_DIRECTION", f"Invalid direction '{contract.direction}'", {}

    # 3. Entry Valid
    entry = contract.entry_low or contract.entry_high
    if not entry or entry <= 0:
        return False, "INVALID_ENTRY", "Invalid or missing entry price", {}

    # 4. Stop Loss Valid
    if not contract.stop_loss or contract.stop_loss <= 0:
        return False, "INVALID_STOP_LOSS", "Invalid or missing stop loss price", {}

    # 5. Target 1 Valid
    if not contract.target_1 or contract.target_1 <= 0:
        return False, "INVALID_TARGET_1", "Invalid or missing target 1 price", {}

    # 6. R:R Floor (Net R:R >= 1.5)
    rr = contract.reward_risk or 0.0
    if rr < 1.5:
        return False, "RR_TOO_LOW", f"Risk-Reward {rr:.2f} is below 1.5 minimum floor", {}

    # 7. Directional Agreement Floor (>= 55%)
    agree = contract.directional_agreement or 0.0
    if agree < 55.0:
        return False, "AGREEMENT_TOO_LOW", f"Directional agreement {agree:.1f}% is below 55% floor", {}

    # 8. 4H Structural Referee
    ref_status = contract.referee_status or {}
    if ref_status.get("4h_referee") == "failed":
        return False, "4H_CONFLICT", "4H structural conflict referee failed", {}

    # 9. News Blackout Guard
    if not safe_to_trade():
        return False, "NEWS_BLACKOUT", "High-impact USD economic news event blackout active", {}

    # 10. Data Freshness
    data_int = contract.data_integrity or {}
    if data_int.get("freshness") == "stale":
        return False, "DATA_STALE", "Market data pipeline is stale", {}

    # 11. Data Universe Integrity
    if data_int.get("universe_consistent") is False and contract.source != "unified":
        return False, "MIXED_UNIVERSE_RISK", "Spot vs futures data universe inconsistency detected", {}

    # 12. Signal Expiry & Staleness Guard
    max_age = int(os.environ.get("ADV_MAX_SIGNAL_AGE_SECONDS", "60"))
    try:
        sig_ts = datetime.fromisoformat(contract.timestamp)
        if sig_ts.tzinfo is None:
            sig_ts = sig_ts.replace(tzinfo=timezone.utc)
        age_sec = (datetime.now(timezone.utc) - sig_ts).total_seconds()
        if age_sec > max_age:
            return False, "STALE_SIGNAL", f"Signal age ({age_sec:.1f}s) exceeds maximum allowed age ({max_age}s)", {"signal_age_sec": age_sec}
    except Exception:
        pass

    if contract.expiration_ist:
        try:
            exp_dt = datetime.fromisoformat(contract.expiration_ist)
            if datetime.now(timezone.utc) > exp_dt:
                return False, "SIGNAL_EXPIRED", "Signal has expired", {}
        except Exception:
            pass

    # 13. Idempotency Check (No duplicate active execution key)
    try:
        active_keys = load_memory("active_idempotency_keys", {})
        if contract.idempotency_key in active_keys:
            return False, "DUPLICATE_SIGNAL", f"Duplicate signal key '{contract.idempotency_key}' already active", {}
    except Exception:
        pass

    # 14. Hierarchical Kill Switch & Circuit Breaker Check
    try:
        from .kill_switch import get_kill_switch_status
        ks = get_kill_switch_status()
        if not ks.get("is_execution_allowed"):
            return False, "KILL_SWITCH_TRIPPED", "Hierarchical kill switch is TRIPPED", ks

        from .circuit_breaker import get_circuit_breaker_status
        cb = get_circuit_breaker_status()
        if not cb.get("is_execution_allowed"):
            return False, "CIRCUIT_BREAKER_ACTIVE", f"Circuit breaker active ({cb.get('state')}): {cb.get('reason')}", cb

        ks_legacy = load_memory("kill_switch_active", False)
        if ks_legacy:
            return False, "KILL_SWITCH_ACTIVE", "System kill switch is active", {}
    except Exception:
        pass

    # 15. Mode Verification & Hard Interlock
    exec_mode = get_execution_mode()
    if exec_mode == EXEC_MODE_LIVE:
        env_enabled = os.environ.get("ADV_LIVE_EXECUTION_ENABLED", "false").lower() == "true"
        if not env_enabled:
            return False, "HARD_INTERLOCK_BLOCKED", "LIVE execution attempted without explicit ADV_LIVE_EXECUTION_ENABLED=true env variable", {}

    # 16. Position Sizing
    size_res = calculate_position_size(
        account_equity=account_equity,
        entry_price=entry,
        stop_loss_price=contract.stop_loss,
        risk_pct=0.01
    )
    if not size_res["ok"]:
        return False, "SIZING_FAILED", size_res["reason"], size_res

    # 17. System Risk & Exposure Limits
    limit_ok, limit_msg = validate_risk_limits(
        account_equity=account_equity,
        current_daily_loss=current_daily_loss,
        open_position_count=open_position_count,
        kill_switch_active=False
    )
    if not limit_ok:
        return False, "RISK_LIMIT_EXCEEDED", limit_msg, {}

    return True, "APPROVED", f"Signal approved for {exec_mode} execution ({size_res['lots']} lots)", {
        "lots": size_res["lots"],
        "risk_pct": size_res["applied_risk_pct"],
        "exec_mode": exec_mode
    }


def dispatch_execution(
    contract: SignalContract,
    account_equity: float = 10000.0
) -> Dict[str, Any]:
    """
    Dispatches an approved signal to the Paper or Live execution engine.
    """
    eligible, code, reason, details = evaluate_execution_eligibility(
        contract=contract,
        account_equity=account_equity
    )

    if not eligible:
        contract.execution_status = "REJECTED"
        contract.execution_reason = reason
        log.info("Execution Gateway BLOCKED signal #%s: %s (%s)", contract.signal_id, reason, code)
        return {
            "ok": False,
            "status": "REJECTED",
            "code": code,
            "reason": reason,
            "signal_id": contract.signal_id
        }

    exec_mode = details.get("exec_mode", "PAPER")
    lots = details.get("lots", 0.1)
    entry = contract.entry_low or contract.entry_high
    trace_id = contract.signal_trace_id or f"sig_trc_{contract.idempotency_key[:12]}"
    t_start = time.time()

    from .lifecycle import (
        transition_lifecycle_state,
        STATE_DISPATCHED, STATE_BROKER_ACK, STATE_OPEN, STATE_FAILED, STATE_REJECTED
    )
    transition_lifecycle_state(trace_id, STATE_DISPATCHED, reason="Dispatching to execution engine")

    # Dispatch to Paper Broker (`shared_state.broker`)
    try:
        from shared_state import broker
        trade_side = contract.direction  # "BUY" or "SELL"

        if exec_mode in (EXEC_MODE_PAPER, "ASSISTED"):
            if hasattr(broker, "open_position"):
                sl_pct = abs(entry - contract.stop_loss) / entry if contract.stop_loss else 0.01
                tp_pct = abs(contract.target_1 - entry) / entry if contract.target_1 else 0.02
                side_str = "buy" if trade_side in ("BUY", "bullish", "LONG") else "sell"
                res = broker.open_position(contract.instrument, side=side_str, fraction=0.01, stop_loss_pct=sl_pct, take_profit_pct=tp_pct)
            elif trade_side == "BUY":
                res = broker.buy(contract.instrument, entry, contract.stop_loss, contract.target_1, lots=lots)
            else:
                res = broker.short(contract.instrument, entry, contract.stop_loss, contract.target_1, lots=lots)

            latency_ms = round((time.time() - t_start) * 1000, 2)
            transition_lifecycle_state(trace_id, STATE_BROKER_ACK, reason="Broker acknowledged order")
            transition_lifecycle_state(trace_id, STATE_OPEN, reason="Position opened in paper broker")

            contract.execution_status = "DISPATCHED"
            contract.execution_reason = f"Executed {exec_mode} trade: {trade_side} {lots} lots @ {entry}"

            # Execution Quality Classification
            quality = "EXCELLENT" if latency_ms < 150 else ("ACCEPTABLE" if latency_ms < 500 else "DEGRADED")

            # Save Trace Record
            try:
                save_memory(f"trc_exec_{trace_id}", {
                    "signal_trace_id": trace_id,
                    "signal_id": contract.signal_id,
                    "instrument": contract.instrument,
                    "direction": trade_side,
                    "entry": entry,
                    "lots": lots,
                    "exec_mode": exec_mode,
                    "latency_ms": latency_ms,
                    "execution_quality": quality,
                    "dispatched_at": datetime.now(timezone.utc).isoformat()
                })
            except Exception as trc_err:
                log.warning("Trace record save failed: %s", trc_err)

            # Save Idempotency Key
            try:
                keys = load_memory("active_idempotency_keys", {})
                keys[contract.idempotency_key] = {
                    "signal_id": contract.signal_id,
                    "signal_trace_id": trace_id,
                    "dispatched_at": datetime.now(timezone.utc).isoformat(),
                    "side": trade_side,
                    "lots": lots
                }
                save_memory("active_idempotency_keys", keys)
            except Exception as e:
                log.warning("Could not persist idempotency key: %s", e)

            return {
                "ok": True,
                "status": "DISPATCHED",
                "code": "APPROVED",
                "exec_mode": exec_mode,
                "lots": lots,
                "trade_side": trade_side,
                "entry": entry,
                "stop_loss": contract.stop_loss,
                "target_1": contract.target_1,
                "signal_id": contract.signal_id,
                "signal_trace_id": trace_id,
                "latency_ms": latency_ms,
                "execution_quality": quality,
                "broker_response": str(res)
            }
        else:
            transition_lifecycle_state(trace_id, STATE_REJECTED, reason="Live broker not configured")
            return {
                "ok": False,
                "status": "BLOCKED",
                "code": "LIVE_BROKER_NOT_CONFIGURED",
                "reason": "Live broker API credentials not configured in environment",
                "signal_id": contract.signal_id,
                "signal_trace_id": trace_id
            }

    except Exception as e:
        log.error("Execution dispatch exception: %s", e)
        transition_lifecycle_state(trace_id, STATE_FAILED, reason=str(e))
        contract.execution_status = "REJECTED"
        contract.execution_reason = f"Execution exception: {e}"
        return {
            "ok": False,
            "status": "ERROR",
            "code": "DISPATCH_EXCEPTION",
            "reason": str(e),
            "signal_id": contract.signal_id,
            "signal_trace_id": trace_id
        }
