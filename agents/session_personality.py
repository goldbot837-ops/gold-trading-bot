"""
Humanoid Layer 7 — Session Personality Engine
Adopts a different trading "personality" depending on the real UTC time
of day — mirrors how an experienced trader treats the Asian range, the
London open's manipulation risk, the NY open's momentum, and London
close's profit-taking very differently rather than trading every hour
of the day the same way.

Session windows (UTC, standard forex convention):
  ASIAN        00:00-07:00  range trading, POC mean reversion preferred
  LONDON_OPEN  07:00-07:15  expect a manipulation/fake move first
  LONDON_MAIN  07:15-12:00  normal trend/structure trading
  NY_OPEN      12:00-13:00  momentum continuation or reversal of London
  NY_MAIN      13:00-15:00  normal trend/structure trading
  LONDON_CLOSE 15:00-17:00  profit-taking, fade extended moves
  OFF          17:00-24:00  reduced size, no strong personality

Self-evolving: tracks which strategies actually perform best in each
session from real trade outcomes, and adjusts that session's overall
fit weight accordingly.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class SessionPersonalityAgent:
    name = "SESSION_PERSONALITY"

    WINDOWS_UTC = [
        (0, 7, "ASIAN"),
        (7, 7.25, "LONDON_OPEN"),
        (7.25, 12, "LONDON_MAIN"),
        (12, 13, "NY_OPEN"),
        (13, 15, "NY_MAIN"),
        (15, 17, "LONDON_CLOSE"),
    ]

    PERSONALITIES = {
        "ASIAN": {
            "mode": "RANGE", "preferred_style": "POC_MEAN_REVERSION", "avoid": ["BREAKOUT"],
            "size_multiplier": 0.8,
            "reason": "Asian session — range-bound, mean reversion toward POC preferred, avoiding breakout strategies",
        },
        "LONDON_OPEN": {
            "mode": "MANIPULATION_WATCH", "preferred_style": "JUDAS_SWING_PO3", "avoid": ["BREAKOUT_CHASE"],
            "size_multiplier": 0.5,
            "reason": "London open — expect a manipulation move in the first 15 minutes; wait for the fake move then trade the reversal",
        },
        "LONDON_MAIN": {
            "mode": "TREND", "preferred_style": "TREND_FOLLOWING", "avoid": [],
            "size_multiplier": 1.0,
            "reason": "London main session — normal trend/structure trading",
        },
        "NY_OPEN": {
            "mode": "MOMENTUM", "preferred_style": "TREND_FOLLOWING", "avoid": [],
            "size_multiplier": 1.0,
            "reason": "NY open — expect momentum continuation or reversal of the London move; trend-following preferred",
        },
        "NY_MAIN": {
            "mode": "TREND", "preferred_style": "TREND_FOLLOWING", "avoid": [],
            "size_multiplier": 1.0,
            "reason": "NY main session — normal trend/structure trading",
        },
        "LONDON_CLOSE": {
            "mode": "PROFIT_TAKING", "preferred_style": "FADE_EXTENDED_MOVE", "avoid": ["NEW_BREAKOUT"],
            "size_multiplier": 0.6,
            "reason": "London close — profit-taking mode; fade extended moves and reduce size",
        },
        "OFF": {
            "mode": "QUIET", "preferred_style": None, "avoid": ["ALL"],
            "size_multiplier": 0.5,
            "reason": "Outside main sessions — reduced size, no strong personality preference",
        },
    }

    def get_current_session(self) -> str:
        now = datetime.now(timezone.utc)
        hour_frac = now.hour + now.minute / 60.0
        for start, end, name in self.WINDOWS_UTC:
            if start <= hour_frac < end:
                return name
        return "OFF"

    def analyze(self, df_5m=None) -> dict:
        try:
            session = self.get_current_session()
            personality = dict(self.PERSONALITIES.get(session, self.PERSONALITIES["OFF"]))
            personality["session"] = session
            personality["strategy_fit_weight"] = self._get_evolved_fit(session)

            if session == "ASIAN" and df_5m is not None and len(df_5m) > 0:
                asian_range = self._mark_asian_range(df_5m)
                if asian_range:
                    personality["asian_range_high"] = asian_range["high"]
                    personality["asian_range_low"] = asian_range["low"]
                    save_memory("asian_session_range", {**asian_range, "time": datetime.now(timezone.utc).isoformat()})
            else:
                stored = load_memory("asian_session_range", {})
                if stored:
                    personality["asian_range_high"] = stored.get("high")
                    personality["asian_range_low"] = stored.get("low")

            personality["time"] = datetime.now(timezone.utc).isoformat()
            save_memory("session_personality_state", personality)
            return personality
        except Exception as e:
            return {"session": "OFF", "mode": "QUIET", "size_multiplier": 0.5,
                    "reason": f"Session personality error: {e}", "time": datetime.now(timezone.utc).isoformat()}

    def _mark_asian_range(self, df_5m):
        try:
            today = datetime.now(timezone.utc).date()
            idx = df_5m.index
            if idx.tz is not None:
                idx = idx.tz_convert("UTC")
            mask = (idx.date == today) & (idx.hour < 7)
            asian_bars = df_5m[mask]
            if len(asian_bars) < 3:
                return None
            return {"high": round(float(asian_bars["High"].max()), 2), "low": round(float(asian_bars["Low"].min()), 2)}
        except Exception:
            return None

    def _get_evolved_fit(self, session):
        try:
            memory = load_memory("session_personality_evolution", {})
            return memory.get(session, {}).get("fit_weight", 1.0)
        except Exception:
            return 1.0

    def evolve(self, session: str, strategy_name: str, outcome: str):
        """Tracks which strategies actually perform best in each session
        from real trade outcomes; adjusts that session's overall fit
        weight accordingly."""
        try:
            memory = load_memory("session_personality_evolution", {})
            entry = memory.setdefault(session, {"strategies": {}, "fit_weight": 1.0})
            bucket = entry["strategies"].setdefault(strategy_name, {"wins": 0, "trades": 0})
            bucket["trades"] += 1
            if outcome == "WIN":
                bucket["wins"] += 1

            total_trades = sum(s["trades"] for s in entry["strategies"].values())
            total_wins = sum(s["wins"] for s in entry["strategies"].values())
            if total_trades >= 10:
                wr = total_wins / total_trades
                entry["fit_weight"] = round(max(0.5, min(1.5, 0.5 + wr)), 2)

            memory[session] = entry
            save_memory("session_personality_evolution", memory)
        except Exception as e:
            print(f"  [SessionPersonality] Evolution error: {e}")

    def best_strategy_for_session(self, session: str = None) -> str:
        """Which strategy has historically performed best in this
        session — real trade data only, requires >=5 real trades."""
        try:
            memory = load_memory("session_personality_evolution", {})
            session = session or self.get_current_session()
            entry = memory.get(session, {}).get("strategies", {})
            eligible = {k: v for k, v in entry.items() if v["trades"] >= 5}
            if not eligible:
                return None
            best = max(eligible.items(), key=lambda kv: kv[1]["wins"] / kv[1]["trades"])
            return best[0]
        except Exception:
            return None
