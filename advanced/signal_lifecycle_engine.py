"""
advanced/signal_lifecycle_engine.py — Production-Grade Signal Lifecycle Engine for XAUUSD.

Implements a 4-dimensional decoupled state model:
  1. Position Lifecycle: CREATED, WAITING_ENTRY, OPEN, CLOSED
  2. Target Progress   : TP1 (bool), TP2 (bool), TP3 (bool)
  3. Stop State       : INITIAL, BREAKEVEN, TP1_LOCK, TRAILING
  4. Exit Reason      : NONE, TP3, SL, BREAKEVEN_STOP, TRAILING_STOP_PROFIT, TRAILING_STOP_LOSS, INVALIDATION, EXPIRY, INDETERMINATE

Calculates MFE/MAE relative to actual entry price, logs immutable idempotent events,
and handles candle ambiguity cleanly without fabricating target hits.
"""

import time
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))

log = logging.getLogger("advanced.signal_lifecycle_engine")

# ── Dimension Constants ──────────────────────────────────────────────
POSITION_CREATED = "CREATED"
POSITION_WAITING_ENTRY = "WAITING_ENTRY"
POSITION_OPEN = "OPEN"
POSITION_CLOSED = "CLOSED"

STOP_INITIAL = "INITIAL"
STOP_BREAKEVEN = "BREAKEVEN"
STOP_TP1_LOCK = "TP1_LOCK"
STOP_TRAILING = "TRAILING"

EXIT_NONE = "NONE"
EXIT_TP3 = "TP3"
EXIT_SL = "SL"
EXIT_BREAKEVEN_STOP = "BREAKEVEN_STOP"
EXIT_TRAILING_STOP_PROFIT = "TRAILING_STOP_PROFIT"
EXIT_TRAILING_STOP_LOSS = "TRAILING_STOP_LOSS"
EXIT_INVALIDATION = "INVALIDATION"
EXIT_EXPIRY = "EXPIRY"
EXIT_MANUAL_CLOSE = "MANUAL_CLOSE"
EXIT_INDETERMINATE = "INDETERMINATE"


class SignalLifecycleEngine:
    """Manages full signal evaluation, state updates, stop adjustments, and event generation."""

    def __init__(self, signal_record: Dict[str, Any]):
        self.signal_id = str(signal_record.get("signal_id") or signal_record.get("signal_num") or "UNKNOWN")
        self.version = signal_record.get("version", 1)
        self.symbol = signal_record.get("symbol", "XAUUSD")
        self.direction = (signal_record.get("direction") or signal_record.get("bias") or "LONG").upper()
        
        # Entry zone
        ez = signal_record.get("entry_zone") or {}
        self.entry_low = float(ez.get("low") or signal_record.get("entry_low") or 0.0)
        self.entry_high = float(ez.get("high") or signal_record.get("entry_high") or 0.0)
        if self.entry_low == 0.0 and self.entry_high == 0.0:
            mid = float(signal_record.get("entry") or 0.0)
            self.entry_low, self.entry_high = mid - 0.5, mid + 0.5

        # Initial Levels
        self.initial_sl = float(signal_record.get("initial_sl") or signal_record.get("stop_loss") or 0.0)
        self.current_sl = float(signal_record.get("current_sl") or self.initial_sl)
        self.tp1 = float(signal_record.get("tp1") or signal_record.get("target_1") or 0.0)
        self.tp2 = float(signal_record.get("tp2") or signal_record.get("target_2") or 0.0)
        self.tp3 = float(signal_record.get("tp3") or signal_record.get("target_3") or 0.0)

        # Four Dimensions State
        self.position_state = signal_record.get("position_state", POSITION_WAITING_ENTRY)
        self.target_tp1 = bool(signal_record.get("target_tp1", False))
        self.target_tp2 = bool(signal_record.get("target_tp2", False))
        self.target_tp3 = bool(signal_record.get("target_tp3", False))
        self.stop_state = signal_record.get("stop_state", STOP_INITIAL)
        self.exit_reason = signal_record.get("exit_reason", EXIT_NONE)

        # Activation & Excursion Metadata
        self.actual_entry_price: Optional[float] = signal_record.get("actual_entry_price")
        self.activated_at_utc: Optional[str] = signal_record.get("activated_at_utc")
        self.exited_at_utc: Optional[str] = signal_record.get("exited_at_utc")
        self.max_observed_high: Optional[float] = signal_record.get("max_observed_high")
        self.min_observed_low: Optional[float] = signal_record.get("min_observed_low")
        self.mfe: float = float(signal_record.get("mfe") or 0.0)
        self.mae: float = float(signal_record.get("mae") or 0.0)

        # Event History
        self.events: List[Dict[str, Any]] = list(signal_record.get("events") or [])
        self._processed_idempotency_keys: set = set(
            e.get("idempotency_key") for e in self.events if e.get("idempotency_key")
        )

    def _emit_event(self, event_type: str, price: float, observation: Dict[str, Any], notes: str = "", extra: Dict[str, Any] = None) -> Optional[Dict[str, Any]]:
        obs_id = observation.get("observation_id") or observation.get("timestamp_utc") or str(time.time())
        idempotency_key = f"{self.signal_id}:{event_type}:{obs_id}"
        
        if idempotency_key in self._processed_idempotency_keys:
            log.debug(f"[Engine] Skipping duplicate event {idempotency_key}")
            return None

        now_utc = datetime.now(timezone.utc)
        event = {
            "event_id": f"evt_{len(self.events) + 1}",
            "idempotency_key": idempotency_key,
            "signal_id": self.signal_id,
            "event_type": event_type,
            "timestamp_utc": now_utc.isoformat(),
            "timestamp_ist": now_utc.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "price": price,
            "provider": observation.get("provider", "UNKNOWN"),
            "position_state": self.position_state,
            "stop_state": self.stop_state,
            "current_sl": self.current_sl,
            "targets": {"tp1": self.target_tp1, "tp2": self.target_tp2, "tp3": self.target_tp3},
            "notes": notes,
            "extra": extra or {}
        }

        self.events.append(event)
        self._processed_idempotency_keys.add(idempotency_key)
        log.info(f"[Engine] Signal #{self.signal_id} Event: {event_type} @ {price} | Note: {notes}")
        return event

    def process_observation(self, obs: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Process a single market observation through the state machine."""
        if self.position_state == POSITION_CLOSED:
            return []

        price = float(obs.get("price") or 0.0)
        high = float(obs.get("high", price))
        low = float(obs.get("low", price))
        if price <= 0:
            return []

        emitted_events = []

        # ── 1. Entry Activation Phase ──────────────────────────────────
        if self.position_state in (POSITION_CREATED, POSITION_WAITING_ENTRY):
            is_in_zone = (self.entry_low <= price <= self.entry_high) or (low <= self.entry_high and high >= self.entry_low)
            if is_in_zone:
                self.position_state = POSITION_OPEN
                self.actual_entry_price = price
                self.activated_at_utc = obs.get("timestamp_utc") or datetime.now(timezone.utc).isoformat()
                self.max_observed_high = high
                self.min_observed_low = low

                evt = self._emit_event(
                    "ENTRY_ACTIVATED", price, obs,
                    notes=f"Entry activated in zone [{self.entry_low}, {self.entry_high}]"
                )
                if evt:
                    emitted_events.append(evt)
            else:
                return []

        # ── 2. Track Excursions (MFE/MAE) ────────────────────────────────
        if self.position_state == POSITION_OPEN:
            if self.max_observed_high is None or high > self.max_observed_high:
                self.max_observed_high = high
            if self.min_observed_low is None or low < self.min_observed_low:
                self.min_observed_low = low

            if self.direction == "LONG":
                self.mfe = max(0.0, self.max_observed_high - self.actual_entry_price)
                self.mae = max(0.0, self.actual_entry_price - self.min_observed_low)
            else:  # SHORT
                self.mfe = max(0.0, self.actual_entry_price - self.min_observed_low)
                self.mae = max(0.0, self.max_observed_high - self.actual_entry_price)

        # ── 3. Check Candle Ambiguity (Span both TP and SL in same bar) ─
        if self.position_state == POSITION_OPEN and high >= max(self.tp1, self.tp2, self.tp3) and low <= self.current_sl:
            log.warning(f"[Engine] Signal #{self.signal_id} Candle ambiguity detected: High {high} >= TP and Low {low} <= SL")
            self.position_state = POSITION_CLOSED
            self.exit_reason = EXIT_INDETERMINATE
            self.exited_at_utc = obs.get("timestamp_utc") or datetime.now(timezone.utc).isoformat()
            
            evt = self._emit_event(
                "SIGNAL_EXITED", low, obs,
                notes="Exited due to candle ambiguity (OHLC spans both TP and SL)",
                extra={"exit_reason": EXIT_INDETERMINATE}
            )
            if evt:
                emitted_events.append(evt)
            return emitted_events

        # Capture initial SL state for this bar prior to any intra-bar TP escalation
        sl_at_bar_start = self.current_sl

        # ── 4. Target & Stop Progress (LONG) ───────────────────────────
        if self.position_state == POSITION_OPEN and self.direction == "LONG":
            # TP1 Check
            if not self.target_tp1 and high >= self.tp1:
                self.target_tp1 = True
                evt = self._emit_event("TP1_REACHED", self.tp1, obs, notes=f"High {high} >= TP1 {self.tp1}")
                if evt:
                    emitted_events.append(evt)
                
                # Move stop to Breakeven
                if self.current_sl < self.actual_entry_price:
                    old_sl = self.current_sl
                    self.current_sl = self.actual_entry_price
                    self.stop_state = STOP_BREAKEVEN
                    evt_sl = self._emit_event(
                        "STOP_MOVED", self.current_sl, obs,
                        notes=f"SL moved to breakeven {self.current_sl} from {old_sl}"
                    )
                    if evt_sl:
                        emitted_events.append(evt_sl)

            # TP2 Check
            if self.target_tp1 and not self.target_tp2 and high >= self.tp2:
                self.target_tp2 = True
                evt = self._emit_event("TP2_REACHED", self.tp2, obs, notes=f"High {high} >= TP2 {self.tp2}")
                if evt:
                    emitted_events.append(evt)

                # Move stop to TP1 lock
                if self.current_sl < self.tp1:
                    old_sl = self.current_sl
                    self.current_sl = self.tp1
                    self.stop_state = STOP_TP1_LOCK
                    evt_sl = self._emit_event(
                        "STOP_MOVED", self.current_sl, obs,
                        notes=f"SL moved to TP1 lock {self.current_sl} from {old_sl}"
                    )
                    if evt_sl:
                        emitted_events.append(evt_sl)

            # TP3 Check (Requires verified price >= TP3)
            if self.target_tp2 and not self.target_tp3 and high >= self.tp3:
                self.target_tp3 = True
                self.position_state = POSITION_CLOSED
                self.exit_reason = EXIT_TP3
                self.exited_at_utc = obs.get("timestamp_utc") or datetime.now(timezone.utc).isoformat()
                
                evt = self._emit_event("TP3_REACHED", self.tp3, obs, notes=f"High {high} >= TP3 {self.tp3}")
                if evt:
                    emitted_events.append(evt)
                
                evt_exit = self._emit_event(
                    "SIGNAL_EXITED", self.tp3, obs,
                    notes=f"Signal successfully closed at TP3 {self.tp3}",
                    extra={"exit_reason": EXIT_TP3, "final_outcome": "PROFITABLE_EXIT"}
                )
                if evt_exit:
                    emitted_events.append(evt_exit)
                return emitted_events

            # SL / Trailing Stop Check (LONG)
            # Compare low against sl_at_bar_start to prevent intra-bar self-trigger on TP escalation
            if self.position_state == POSITION_OPEN and low <= sl_at_bar_start:
                self.position_state = POSITION_CLOSED
                self.exited_at_utc = obs.get("timestamp_utc") or datetime.now(timezone.utc).isoformat()

                if self.stop_state in (STOP_BREAKEVEN, STOP_TP1_LOCK, STOP_TRAILING):
                    self.exit_reason = EXIT_TRAILING_STOP_PROFIT if self.current_sl >= self.actual_entry_price else EXIT_TRAILING_STOP_LOSS
                else:
                    self.exit_reason = EXIT_SL

                outcome_str = "PROFITABLE_EXIT" if self.current_sl >= self.actual_entry_price else "LOSS"
                evt_exit = self._emit_event(
                    "SIGNAL_EXITED", self.current_sl, obs,
                    notes=f"Exited at protective stop {self.current_sl} | Exit Reason: {self.exit_reason}",
                    extra={"exit_reason": self.exit_reason, "final_outcome": outcome_str}
                )
                if evt_exit:
                    emitted_events.append(evt_exit)

        # ── 5. Target & Stop Progress (SHORT) ──────────────────────────
        elif self.position_state == POSITION_OPEN and self.direction == "SHORT":
            # TP1 Check
            if not self.target_tp1 and low <= self.tp1:
                self.target_tp1 = True
                evt = self._emit_event("TP1_REACHED", self.tp1, obs, notes=f"Low {low} <= TP1 {self.tp1}")
                if evt:
                    emitted_events.append(evt)
                
                if self.current_sl > self.actual_entry_price:
                    old_sl = self.current_sl
                    self.current_sl = self.actual_entry_price
                    self.stop_state = STOP_BREAKEVEN
                    evt_sl = self._emit_event(
                        "STOP_MOVED", self.current_sl, obs,
                        notes=f"SL moved to breakeven {self.current_sl} from {old_sl}"
                    )
                    if evt_sl:
                        emitted_events.append(evt_sl)

            # TP2 Check
            if self.target_tp1 and not self.target_tp2 and low <= self.tp2:
                self.target_tp2 = True
                evt = self._emit_event("TP2_REACHED", self.tp2, obs, notes=f"Low {low} <= TP2 {self.tp2}")
                if evt:
                    emitted_events.append(evt)

                if self.current_sl > self.tp1:
                    old_sl = self.current_sl
                    self.current_sl = self.tp1
                    self.stop_state = STOP_TP1_LOCK
                    evt_sl = self._emit_event(
                        "STOP_MOVED", self.current_sl, obs,
                        notes=f"SL moved to TP1 lock {self.current_sl} from {old_sl}"
                    )
                    if evt_sl:
                        emitted_events.append(evt_sl)

            # TP3 Check
            if self.target_tp2 and not self.target_tp3 and low <= self.tp3:
                self.target_tp3 = True
                self.position_state = POSITION_CLOSED
                self.exit_reason = EXIT_TP3
                self.exited_at_utc = obs.get("timestamp_utc") or datetime.now(timezone.utc).isoformat()
                
                evt = self._emit_event("TP3_REACHED", self.tp3, obs, notes=f"Low {low} <= TP3 {self.tp3}")
                if evt:
                    emitted_events.append(evt)
                
                evt_exit = self._emit_event(
                    "SIGNAL_EXITED", self.tp3, obs,
                    notes=f"Signal successfully closed at TP3 {self.tp3}",
                    extra={"exit_reason": EXIT_TP3, "final_outcome": "PROFITABLE_EXIT"}
                )
                if evt_exit:
                    emitted_events.append(evt_exit)
                return emitted_events

            # SL / Trailing Stop Check (SHORT)
            if self.position_state == POSITION_OPEN and high >= sl_at_bar_start:
                self.position_state = POSITION_CLOSED
                self.exited_at_utc = obs.get("timestamp_utc") or datetime.now(timezone.utc).isoformat()

                if self.stop_state in (STOP_BREAKEVEN, STOP_TP1_LOCK, STOP_TRAILING):
                    self.exit_reason = EXIT_TRAILING_STOP_PROFIT if self.current_sl <= self.actual_entry_price else EXIT_TRAILING_STOP_LOSS
                else:
                    self.exit_reason = EXIT_SL

                outcome_str = "PROFITABLE_EXIT" if self.current_sl <= self.actual_entry_price else "LOSS"
                evt_exit = self._emit_event(
                    "SIGNAL_EXITED", self.current_sl, obs,
                    notes=f"Exited at protective stop {self.current_sl} | Exit Reason: {self.exit_reason}",
                    extra={"exit_reason": self.exit_reason, "final_outcome": outcome_str}
                )
                if evt_exit:
                    emitted_events.append(evt_exit)

        return emitted_events

    def get_state_summary(self) -> Dict[str, Any]:
        """Return full snapshot of the 4-dimensional state."""
        return {
            "signal_id": self.signal_id,
            "version": self.version,
            "symbol": self.symbol,
            "direction": self.direction,
            "entry_zone": {"low": self.entry_low, "high": self.entry_high},
            "initial_sl": self.initial_sl,
            "current_sl": self.current_sl,
            "tp1": self.tp1,
            "tp2": self.tp2,
            "tp3": self.tp3,
            "position_state": self.position_state,
            "targets": {
                "tp1": self.target_tp1,
                "tp2": self.target_tp2,
                "tp3": self.target_tp3
            },
            "stop_state": self.stop_state,
            "exit_reason": self.exit_reason,
            "actual_entry_price": self.actual_entry_price,
            "activated_at_utc": self.activated_at_utc,
            "exited_at_utc": self.exited_at_utc,
            "mfe": round(self.mfe, 2),
            "mae": round(self.mae, 2),
            "observed_mfe": round(self.mfe, 2),
            "observed_mae": round(self.mae, 2),
            "event_count": len(self.events),
            "is_win": self.exit_reason == EXIT_TP3 or (self.exit_reason == EXIT_TRAILING_STOP_PROFIT and (self.target_tp1 or self.target_tp2))
        }


def replay_signal(signal_record: Dict[str, Any], observations: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Replays a sequence of market observations against a signal to reconstruct its exact lifecycle."""
    clean_record = dict(signal_record)
    clean_record.pop("events", None)
    clean_record["position_state"] = POSITION_WAITING_ENTRY
    clean_record["target_tp1"] = False
    clean_record["target_tp2"] = False
    clean_record["target_tp3"] = False
    clean_record["stop_state"] = STOP_INITIAL
    clean_record["exit_reason"] = EXIT_NONE
    clean_record["current_sl"] = clean_record.get("initial_sl") or clean_record.get("stop_loss")

    engine = SignalLifecycleEngine(clean_record)
    all_events = []
    for obs in observations:
        events = engine.process_observation(obs)
        all_events.extend(events)

    summary = engine.get_state_summary()
    summary["reconstructed_events"] = engine.events
    return summary
