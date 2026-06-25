import os, json
import numpy as np
from datetime import datetime
from database import save_memory, load_memory, save_trade, get_all_trades, save_episode, get_episodes

DEFAULT_PARAMS = {
    "stop_loss_pct":    0.020,
    "take_profit_pct":  0.040,
    "position_size":    0.050,
    "generation":       1,
    "episode":          1,
    "total_lessons":    [],
}

class BotBrain:
    def __init__(self):
        self.params = self._load_params()
        print(f"[Brain] Gen {self.params['generation']} Episode {self.params['episode']}")

    def _load_params(self):
        saved = load_memory("bot_params", DEFAULT_PARAMS.copy())
        for k, v in DEFAULT_PARAMS.items():
            if k not in saved:
                saved[k] = v
        return saved

    def _save_params(self):
        save_memory("bot_params", self.params)

    def get_position_size(self, portfolio_value, recent_pnl):
        base = self.params["position_size"]
        if len(recent_pnl) < 5:
            return base
        wins   = [p for p in recent_pnl if p > 0]
        losses = [p for p in recent_pnl if p <= 0]
        if not wins or not losses:
            return base
        win_rate = len(wins) / len(recent_pnl)
        avg_win  = abs(np.mean(wins))
        avg_loss = abs(np.mean(losses))
        if avg_loss == 0:
            return base
        b = avg_win / avg_loss
        p = win_rate
        q = 1 - p
        kelly = (b * p - q) / b
        half_kelly = kelly * 0.5
        return max(0.01, min(0.10, round(half_kelly, 3)))

    def record_trade(self, trade_data):
        save_trade(trade_data)
        self._extract_lesson(trade_data)

    def _extract_lesson(self, trade):
        pnl    = trade.get("pnl", 0)
        reason = trade.get("close_reason", "")
        lesson = {"time": datetime.now().isoformat(), "pnl": pnl,
                  "reason": reason, "learned": ""}
        if reason == "stop_loss" and pnl < 0:
            lesson["learned"] = "Stop loss triggered."
            self.params["stop_loss_pct"] = min(0.030, self.params["stop_loss_pct"] * 1.05)
        elif reason == "take_profit" and pnl > 0:
            lesson["learned"] = "Take profit hit."
            self.params["take_profit_pct"] = min(0.080, self.params["take_profit_pct"] * 1.05)
        else:
            lesson["learned"] = "Trade recorded."
        self.params["total_lessons"].append(lesson)
        self._save_params()

    def check_episode_end(self, portfolio_value, start_capital):
        return_pct = (portfolio_value - start_capital) / start_capital
        if portfolio_value >= 15000:
            return True, "goal_reached"
        if return_pct <= -0.20:
            return True, "drawdown_limit"
        return False, ""

    def end_episode(self, portfolio_value, start_capital, reason):
        trades   = get_all_trades()
        wins     = [t for t in trades if t.get("pnl", 0) > 0]
        win_rate = len(wins) / len(trades) if trades else 0
        pnls     = [t.get("pnl", 0) for t in trades]
        sharpe   = np.mean(pnls) / np.std(pnls) if len(pnls) > 1 and np.std(pnls) > 0 else 0
        max_dd   = abs(min(0, (portfolio_value - start_capital) / start_capital))
        lessons  = [f"Episode {self.params['episode']} ended: {reason}"]
        if reason == "goal_reached":
            self.params["position_size"] = min(0.08, self.params["position_size"] * 1.1)
        elif reason == "drawdown_limit":
            self.params["position_size"] = max(0.02, self.params["position_size"] * 0.8)
            self.params["stop_loss_pct"] = max(0.015, self.params["stop_loss_pct"] * 0.9)
        save_episode({
            "episode_num": self.params["episode"],
            "start_capital": start_capital,
            "end_capital": portfolio_value,
            "total_trades": len(trades),
            "win_rate": win_rate,
            "sharpe": sharpe,
            "max_drawdown": max_dd,
            "lessons": lessons,
            "ended_reason": reason,
        })
        self.params["episode"] += 1
        if self.params["episode"] % 3 == 0:
            self.params["generation"] += 1
        self._save_params()

    def get_status(self):
        return {
            "generation":      self.params["generation"],
            "episode":         self.params["episode"],
            "stop_loss_pct":   self.params["stop_loss_pct"],
            "take_profit_pct": self.params["take_profit_pct"],
            "position_size":   self.params["position_size"],
            "total_lessons":   len(self.params.get("total_lessons", [])),
            "episodes":        get_episodes(),
            "last_lessons":    self.params.get("total_lessons", [])[-3:],
        }
