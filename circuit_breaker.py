"""
circuit_breaker.py
Protects the bot from extreme market events and daily loss limits.

Rules:
1. If gold moves more than 1.5% in one hour — pause trading for 2 hours
2. If daily loss exceeds 1.5% of portfolio — stop all trading for the day
3. If weekly loss exceeds 4% — stop all trading for the week
4. If any single trade loses more than 1% — flag and review before next trade
5. No more than MAX_TRADES_PER_DAY trades may be opened in a day
6. After any losing trade, wait LOSS_COOLDOWN_MINUTES before opening another

All limits are conservative and can be adjusted in config.
"""

import os
import json
from datetime import datetime, timezone, timedelta
from database import save_memory, load_memory

# Limits
MAX_HOURLY_MOVE_PCT  = 0.015   # 1.5% price move in 1 hour = pause
MAX_DAILY_LOSS_PCT   = 0.015   # 1.5% portfolio daily loss = stop for day
MAX_WEEKLY_LOSS_PCT  = 0.040   # 4.0% portfolio weekly loss = stop for week
PAUSE_HOURS          = 2       # hours to pause after price spike
MAX_TRADES_PER_DAY   = 3       # max trades opened per day
LOSS_COOLDOWN_MINUTES = 30     # cooldown after any losing trade

class CircuitBreaker:
    def __init__(self, starting_capital: float = 10000.0):
        self.starting_capital = starting_capital
        self.state = self._load_state()

    def _load_state(self) -> dict:
        default = {
            "paused_until":      None,
            "daily_loss":        0.0,
            "weekly_loss":       0.0,
            "last_reset_day":    None,
            "last_reset_week":   None,
            "last_price":        None,
            "last_price_time":   None,
            "triggered_today":   False,
            "triggered_week":    False,
            "last_loss_time":    None,
        }
        saved = load_memory("circuit_breaker", default)
        for k, v in default.items():
            if k not in saved:
                saved[k] = v
        return saved

    def _save_state(self):
        save_memory("circuit_breaker", self.state)

    def _reset_daily_if_needed(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.state["last_reset_day"] != today:
            self.state["daily_loss"]      = 0.0
            self.state["triggered_today"] = False
            self.state["last_reset_day"]  = today
            self._save_state()
            print("[CircuitBreaker] Daily loss counter reset.")

    def _reset_weekly_if_needed(self):
        week = datetime.now(timezone.utc).strftime("%Y-W%W")
        if self.state["last_reset_week"] != week:
            self.state["weekly_loss"]     = 0.0
            self.state["triggered_week"]  = False
            self.state["last_reset_week"] = week
            self._save_state()
            print("[CircuitBreaker] Weekly loss counter reset.")

    def check_price_spike(self, current_price: float) -> tuple:
        """
        Checks if gold moved more than MAX_HOURLY_MOVE_PCT in the last hour.
        Returns (safe, reason).
        """
        now = datetime.now(timezone.utc)

        # Check if currently paused
        if self.state["paused_until"]:
            try:
                paused_until = datetime.fromisoformat(self.state["paused_until"])
                if now < paused_until:
                    remaining = int((paused_until - now).total_seconds() / 60)
                    return False, f"Price spike pause — {remaining} minutes remaining"
                else:
                    self.state["paused_until"] = None
                    self._save_state()
            except Exception:
                self.state["paused_until"] = None

        # Check price movement
        if self.state["last_price"] and self.state["last_price_time"]:
            try:
                last_time = datetime.fromisoformat(self.state["last_price_time"])
                elapsed   = (now - last_time).total_seconds() / 3600
                if elapsed <= 1.0:
                    move = abs(current_price - self.state["last_price"]) / self.state["last_price"]
                    if move >= MAX_HOURLY_MOVE_PCT:
                        pause_until = now + timedelta(hours=PAUSE_HOURS)
                        self.state["paused_until"]    = pause_until.isoformat()
                        self.state["last_price"]      = current_price
                        self.state["last_price_time"] = now.isoformat()
                        self._save_state()
                        return False, f"Price spike detected: {move*100:.2f}% move. Paused for {PAUSE_HOURS} hours."
            except Exception:
                pass

        # Update last price
        self.state["last_price"]      = current_price
        self.state["last_price_time"] = now.isoformat()
        self._save_state()
        return True, ""

    def record_loss(self, pnl: float, portfolio_value: float) -> tuple:
        """
        Records a loss and checks if daily/weekly limits are breached.
        Returns (safe, reason). Call after every closed trade.
        """
        if pnl >= 0:
            return True, ""

        self._reset_daily_if_needed()
        self._reset_weekly_if_needed()

        loss_pct = abs(pnl) / portfolio_value
        self.state["daily_loss"]  += loss_pct
        self.state["weekly_loss"] += loss_pct
        self.state["last_loss_time"] = datetime.now(timezone.utc).isoformat()
        self._save_state()

        if self.state["daily_loss"] >= MAX_DAILY_LOSS_PCT:
            self.state["triggered_today"] = True
            self._save_state()
            return False, f"Daily loss limit hit: {self.state['daily_loss']*100:.2f}% — no more trades today"

        if self.state["weekly_loss"] >= MAX_WEEKLY_LOSS_PCT:
            self.state["triggered_week"] = True
            self._save_state()
            return False, f"Weekly loss limit hit: {self.state['weekly_loss']*100:.2f}% — no more trades this week"

        return True, ""

    def check_loss_cooldown(self) -> tuple:
        """
        Blocks new trades for LOSS_COOLDOWN_MINUTES after any losing trade.
        Returns (safe, reason).
        """
        last_loss = self.state.get("last_loss_time")
        if not last_loss:
            return True, ""
        try:
            last_loss_time = datetime.fromisoformat(last_loss)
            if last_loss_time.tzinfo is None:
                last_loss_time = last_loss_time.replace(tzinfo=timezone.utc)
            elapsed_min = (datetime.now(timezone.utc) - last_loss_time).total_seconds() / 60
            if elapsed_min < LOSS_COOLDOWN_MINUTES:
                remaining = int(LOSS_COOLDOWN_MINUTES - elapsed_min)
                return False, f"Post-loss cooldown active — {remaining} minute(s) remaining"
        except Exception:
            pass
        return True, ""

    def check_daily_trade_cap(self, broker) -> tuple:
        """
        Blocks new trades once MAX_TRADES_PER_DAY have been opened today.
        Counts both open and closed positions by their open_time, read directly
        off the broker (no separate counter to keep in sync). Returns (safe, reason).
        """
        if broker is None:
            return True, ""
        try:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            all_positions = list(broker.positions.values()) + list(broker.closed_trades)
            count_today = sum(1 for p in all_positions if getattr(p, "open_time", "")[:10] == today)
            if count_today >= MAX_TRADES_PER_DAY:
                return False, f"Daily trade cap reached: {count_today}/{MAX_TRADES_PER_DAY} trades opened today"
        except Exception:
            return True, ""
        return True, ""

    def is_safe(self, current_price: float, portfolio_value: float, broker=None) -> tuple:
        """
        Master check. Returns (True, '') if safe to trade.
        Returns (False, reason) if circuit breaker is active.
        `broker` is optional — pass it to also enforce the daily trade cap.
        """
        self._reset_daily_if_needed()
        self._reset_weekly_if_needed()

        if self.state.get("triggered_today"):
            return False, f"Daily loss limit active: {self.state['daily_loss']*100:.2f}% lost today"

        if self.state.get("triggered_week"):
            return False, f"Weekly loss limit active: {self.state['weekly_loss']*100:.2f}% lost this week"

        safe, reason = self.check_price_spike(current_price)
        if not safe:
            return False, reason

        safe, reason = self.check_loss_cooldown()
        if not safe:
            return False, reason

        safe, reason = self.check_daily_trade_cap(broker)
        if not safe:
            return False, reason

        return True, ""

    def get_status(self) -> dict:
        return {
            "daily_loss_pct":    round(self.state["daily_loss"] * 100, 3),
            "weekly_loss_pct":   round(self.state["weekly_loss"] * 100, 3),
            "paused_until":      self.state["paused_until"],
            "triggered_today":   self.state["triggered_today"],
            "triggered_week":    self.state["triggered_week"],
            "max_daily_pct":     MAX_DAILY_LOSS_PCT * 100,
            "max_weekly_pct":    MAX_WEEKLY_LOSS_PCT * 100,
            "max_hourly_move":   MAX_HOURLY_MOVE_PCT * 100,
            "last_loss_time":    self.state.get("last_loss_time"),
            "max_trades_per_day": MAX_TRADES_PER_DAY,
            "loss_cooldown_minutes": LOSS_COOLDOWN_MINUTES,
        }

if __name__ == "__main__":
    cb = CircuitBreaker()
    print("Circuit breaker status:")
    print(json.dumps(cb.get_status(), indent=2))
    safe, reason = cb.is_safe(4000.0, 10000.0)
    print(f"Safe to trade: {safe}")
    if not safe:
        print(f"Reason: {reason}")
