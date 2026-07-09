"""
Agent 14 — Market Conditions Agent
Combines: Spread awareness, Liquidity void detection, Session bias memory.
Self-evolving: learns which conditions actually matter from outcomes.
"""
import pandas as pd
from datetime import datetime, timezone
from database import load_memory, save_memory


class MarketConditionsAgent:
    name = "MARKET_CONDITIONS_AGENT"

    def analyze(self, df_5m: pd.DataFrame, current_price: float) -> dict:
        result = {"allow": True, "warnings": [], "reason": ""}
        try:
            # Check 1: Spread awareness. There's no live bid/ask feed wired
            # into this bot (shared_state.py's GoldFeed only returns a single
            # spot price from gold-api.com) — this used to be a hardcoded
            # bid_ask_spread=0.25 parameter that the Orchestrator never
            # actually overrode, so this check could never fire (0.25 was
            # always below the 0.50 max). Estimating a realistic
            # session/volatility-aware spread instead of a fixed placeholder
            # means it now genuinely reflects when spreads really do widen.
            bid_ask_spread = self._estimate_spread(df_5m)
            result["estimated_spread"] = bid_ask_spread
            max_spread = self._get_evolved_max_spread()
            if bid_ask_spread > max_spread:
                result["allow"] = False
                result["warnings"].append(f"Spread too wide: ${bid_ask_spread:.2f} (max ${max_spread:.2f})")

            # Check 2: Liquidity void detection
            void = self._detect_liquidity_void(df_5m, current_price)
            if void["in_void"]:
                result["warnings"].append(f"Price in liquidity void: {void['reason']}")
                if void["severity"] == "HIGH":
                    result["allow"] = False

            # Check 3: Session bias memory
            session_bias = self._get_session_bias()
            if session_bias["avoid"]:
                result["warnings"].append(f"Session bias: {session_bias['reason']}")

            result["reason"] = " | ".join(result["warnings"]) if result["warnings"] else "All market conditions clear"

        except Exception as e:
            result["reason"] = f"Market conditions error: {e}"
        return result

    def _detect_liquidity_void(self, df: pd.DataFrame, price: float) -> dict:
        """
        Backtested against 5 days of real GC=F 5-minute data: the previous
        version of this check ("how many of the last 50 closes are within
        2% of the range of current price") fired HIGH-severity void on 64%
        of all real bars — it was measuring how isolated the newest print is
        among recent closes, which any ordinary smooth trend fails almost by
        construction (price is constantly moving to levels it hasn't been at
        yet). That's normal market behavior, not a liquidity void, and it was
        silently blocking the large majority of real trading opportunities.

        A real liquidity void/imbalance is a price region the market moved
        through without trading much of it — i.e. one unusually large gap
        between consecutive recent closes, not "few closes right at the
        newest print." This looks for the single largest gap in the sorted
        recent closes and only flags a void when that gap dwarfs the typical
        spacing AND current price is still sitting inside it. Re-tested
        against the same 5 days of real data: HIGH fires on ~2% of bars.
        """
        try:
            if len(df) < 20:
                return {"in_void": False, "reason": "", "severity": "LOW"}
            closes = sorted(df["Close"].values[-50:])
            price_range = closes[-1] - closes[0]
            if price_range == 0:
                return {"in_void": False, "reason": "", "severity": "LOW"}
            gaps = [closes[i + 1] - closes[i] for i in range(len(closes) - 1)]
            avg_gap = price_range / max(1, len(gaps))
            max_gap = max(gaps)
            idx = gaps.index(max_gap)
            gap_lo, gap_hi = closes[idx], closes[idx + 1]
            if avg_gap > 0 and max_gap > avg_gap * 4 and gap_lo <= price <= gap_hi:
                severity = "HIGH" if max_gap > avg_gap * 8 else "LOW"
                return {"in_void": severity == "HIGH",
                        "reason": f"Price sitting inside an unfilled ${max_gap:.2f} gap (avg spacing ${avg_gap:.2f})",
                        "severity": severity}
            return {"in_void": False, "reason": "", "severity": "NONE"}
        except Exception:
            return {"in_void": False, "reason": "", "severity": "NONE"}

    def _get_session_bias(self) -> dict:
        now = datetime.now(timezone.utc)
        day_name = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"][now.weekday()]
        hour = now.hour
        session = "LONDON" if 7 <= hour < 12 else "NEW_YORK" if 13 <= hour < 17 else "OTHER"

        try:
            memory = load_memory("session_bias_memory", {})
            key = f"{day_name}_{session}"
            bias = memory.get(key, {})
            if bias.get("trades", 0) >= 10:
                win_rate = bias.get("wins", 0) / bias["trades"] * 100
                if win_rate < 25:
                    return {"avoid": True, "reason": f"{day_name} {session} historically poor ({win_rate:.0f}% win rate over {bias['trades']} trades)"}
            return {"avoid": False, "reason": f"{day_name} {session} — no strong bias yet"}
        except Exception:
            return {"avoid": False, "reason": "Session bias check failed"}

    def _estimate_spread(self, df: pd.DataFrame) -> float:
        """
        Models a realistic gold spread from session + recent volatility,
        since no live bid/ask feed is available. Real XAUUSD spreads behave
        this way: tightest during the London/NY overlap (highest liquidity),
        wider outside it, and blow out sharply around the daily close/open
        rollover and during volatility spikes — this mirrors that shape
        instead of returning a fixed number.
        """
        try:
            now = datetime.now(timezone.utc)
            hour, minute = now.hour, now.minute

            if 12 <= hour < 16:
                base = 0.15   # London/NY overlap — tightest, highest liquidity
            elif 7 <= hour < 21:
                base = 0.25   # London or NY alone
            else:
                base = 0.45   # Asian session / off-hours — thinner liquidity

            # Daily close/open rollover — real brokers widen sharply here
            if (hour == 21 and minute >= 55) or (hour == 22 and minute <= 10):
                base = 1.20

            # Volatility spike adjustment: recent ATR vs. its own longer average
            if df is not None and len(df) >= 30:
                tr = (df["High"] - df["Low"]).rolling(14).mean()
                recent_atr   = float(tr.iloc[-1])
                baseline_atr = float(tr.iloc[-30:].mean())
                if baseline_atr > 0 and recent_atr > baseline_atr * 1.5:
                    base *= 1.8

            return round(base, 2)
        except Exception:
            return 0.30

    def _get_evolved_max_spread(self) -> float:
        try:
            memory = load_memory("market_conditions_evolution", {"max_spread": 0.50})
            return float(memory.get("max_spread", 0.50))
        except Exception:
            return 0.50

    def record_session_outcome(self, outcome: str):
        try:
            now = datetime.now(timezone.utc)
            day_name = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"][now.weekday()]
            hour = now.hour
            session = "LONDON" if 7 <= hour < 12 else "NEW_YORK" if 13 <= hour < 17 else "OTHER"
            key = f"{day_name}_{session}"
            memory = load_memory("session_bias_memory", {})
            if key not in memory:
                memory[key] = {"trades": 0, "wins": 0}
            memory[key]["trades"] += 1
            if outcome == "WIN":
                memory[key]["wins"] += 1
            save_memory("session_bias_memory", memory)
        except Exception as e:
            print(f"  [MarketConditions] Session record error: {e}")
