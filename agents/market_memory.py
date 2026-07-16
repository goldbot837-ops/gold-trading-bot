"""
Humanoid Layer 3 — Market Context Memory
Remembers what actually happened, historically, every time price visited
a given ~$5 level — mirrors how an experienced trader recognizes "we've
been here before" and weights a level by its own real track record
(bounced repeatedly vs. broken through cleanly) instead of treating
every price level as a blank slate.

Levels are bucketed to the nearest $5 (LEVEL_BUCKET_USD) since XAUUSD's
own tick size makes exact-price memory meaningless — nobody reacts to
$3987.13 specifically, but the $3985-3990 zone is real. Learns
retroactively from real historical OHLC bars (learn_from_history) —
every recorded visit/outcome comes from actual price action that
happened, nothing fabricated.
"""
from database import load_memory, save_memory

LEVEL_BUCKET_USD = 5.0
MAX_LEVELS = 500
REACTION_LOOKAHEAD_BARS = 6      # bars ahead to judge what happened after a visit
TOUCH_TOLERANCE_USD = 2.0        # how close price must get to "visit" a level


class MarketMemoryAgent:
    name = "MARKET_MEMORY"

    def _bucket(self, price: float) -> float:
        return round(price / LEVEL_BUCKET_USD) * LEVEL_BUCKET_USD

    def learn_from_history(self, df) -> int:
        """
        Scans real historical bars, finds every time price closed within
        TOUCH_TOLERANCE_USD of a bucketed level, and classifies what
        happened over the following REACTION_LOOKAHEAD_BARS bars:
        bounced (reversed away), broke through (continued past), or
        consolidated (stayed inside the zone). Returns how many visits
        were recorded this call.
        """
        if df is None or len(df) < REACTION_LOOKAHEAD_BARS + 5:
            return 0
        try:
            memory = load_memory("market_memory_levels", {})
            closes = df["Close"].values
            n = len(closes)
            new_visits = 0

            for i in range(0, n - REACTION_LOOKAHEAD_BARS):
                price = float(closes[i])
                level = self._bucket(price)
                if abs(price - level) > TOUCH_TOLERANCE_USD:
                    continue

                future = closes[i + 1:i + 1 + REACTION_LOOKAHEAD_BARS]
                future_max, future_min = float(future.max()), float(future.min())
                move_up = future_max - price
                move_down = price - future_min
                threshold = TOUCH_TOLERANCE_USD * 2

                if move_up > threshold and move_up > move_down * 1.5:
                    outcome, direction_after = "bounced_bullish", "UP"
                elif move_down > threshold and move_down > move_up * 1.5:
                    outcome, direction_after = "bounced_bearish", "DOWN"
                elif move_up > threshold * 2:
                    outcome, direction_after = "broke_through_up", "UP"
                elif move_down > threshold * 2:
                    outcome, direction_after = "broke_through_down", "DOWN"
                else:
                    outcome, direction_after = "consolidated", "FLAT"

                key = f"{level:.2f}"
                entry = memory.setdefault(key, {"level": level, "visits": 0, "history": []})
                entry["visits"] += 1
                entry["history"].append({"outcome": outcome, "direction_after": direction_after,
                                          "time": str(df.index[i])})
                entry["history"] = entry["history"][-20:]
                new_visits += 1

            if len(memory) > MAX_LEVELS:
                sorted_levels = sorted(memory.items(), key=lambda kv: kv[1]["visits"])
                for key, _ in sorted_levels[:len(memory) - MAX_LEVELS]:
                    del memory[key]

            save_memory("market_memory_levels", memory)
            return new_visits
        except Exception as e:
            print(f"  [MarketMemory] learn_from_history error: {e}")
            return 0

    def analyze(self, current_price: float) -> dict:
        """
        Looks up the memory for the level nearest current_price and
        returns a directional weighting — advisory, not a hard gate. If
        this level has bounced one way 3+ times, or broken through
        cleanly, that's a real, historically-grounded signal worth
        factoring into conviction.
        """
        try:
            level = self._bucket(current_price)
            memory = load_memory("market_memory_levels", {})
            entry = memory.get(f"{level:.2f}")
            if not entry or entry["visits"] < 3:
                return {"level": level, "visits": entry["visits"] if entry else 0,
                        "bias": "NEUTRAL", "weight": 0.0,
                        "reason": "Not enough history at this level yet"}

            history = entry["history"]
            bearish_bounces = sum(1 for h in history if h["outcome"] == "bounced_bearish")
            bullish_bounces = sum(1 for h in history if h["outcome"] == "bounced_bullish")
            breaks_up = sum(1 for h in history if h["outcome"] == "broke_through_up")
            breaks_down = sum(1 for h in history if h["outcome"] == "broke_through_down")

            if bearish_bounces >= 3 and bearish_bounces > bullish_bounces:
                return {"level": level, "visits": entry["visits"], "bias": "SHORT",
                        "weight": min(1.0, bearish_bounces / 5),
                        "reason": f"Price bounced bearishly from ${level:.2f} {bearish_bounces} times"}
            if bullish_bounces >= 3 and bullish_bounces > bearish_bounces:
                return {"level": level, "visits": entry["visits"], "bias": "LONG",
                        "weight": min(1.0, bullish_bounces / 5),
                        "reason": f"Price bounced bullishly from ${level:.2f} {bullish_bounces} times"}
            if breaks_up > breaks_down and breaks_up >= 2:
                return {"level": level, "visits": entry["visits"], "bias": "LONG",
                        "weight": min(1.0, breaks_up / 5),
                        "reason": f"Price has broken through ${level:.2f} cleanly upward {breaks_up} times — continuation bias"}
            if breaks_down > breaks_up and breaks_down >= 2:
                return {"level": level, "visits": entry["visits"], "bias": "SHORT",
                        "weight": min(1.0, breaks_down / 5),
                        "reason": f"Price has broken through ${level:.2f} cleanly downward {breaks_down} times — continuation bias"}

            return {"level": level, "visits": entry["visits"], "bias": "NEUTRAL", "weight": 0.0,
                    "reason": f"${level:.2f} has mixed history ({entry['visits']} visits) — no clear edge"}
        except Exception as e:
            return {"level": None, "visits": 0, "bias": "NEUTRAL", "weight": 0.0,
                    "reason": f"Market memory error: {e}"}

    def evolve(self, predicted_bias: str, actual_outcome: str):
        """Tracks whether a memory-based prediction was actually correct —
        surfaced on the dashboard as this layer's real accuracy over time."""
        try:
            acc = load_memory("market_memory_accuracy", {"correct": 0, "total": 0})
            acc["total"] += 1
            if predicted_bias in ("LONG", "SHORT") and actual_outcome == "WIN":
                acc["correct"] += 1
            save_memory("market_memory_accuracy", acc)
        except Exception as e:
            print(f"  [MarketMemory] Evolution error: {e}")
