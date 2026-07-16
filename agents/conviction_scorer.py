"""
Humanoid Layer 6 — Conviction Scoring
Combines everything the bot already knows about a candidate trade into a
single 1-10 conviction score before it's allowed to fire — mirrors how
an experienced trader doesn't take every technically-valid setup, they
weigh how STRONGLY everything agrees. Only trades scoring 7+ proceed;
position size scales with how strong the conviction actually is.

Four factors (max points in parentheses), each recomputed from real,
already-available agent/layer output this same cycle — nothing here is
a second opinion invented on top, it's a combination of what already ran:
  1. Agent agreement       (max 3) — Orchestrator._consensus()'s agree/total ratio
  2. Setup quality          (max 3) — TradeQualityScorer's 0-100 score
  3. Historical win rate    (max 2) — this exact strategy+regime+session's real track record
  4. Inter-market alignment (max 2) — CorrelationAgent's inter-market conviction multiplier

Self-evolving: after each trade closes, records which factor's sub-score
was strong/weak and whether the trade won, then nudges each factor's
weight toward whichever factors have actually predicted real outcomes.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class ConvictionScorerAgent:
    name = "CONVICTION_SCORER"

    MIN_CONVICTION_TO_TRADE = 7
    SIZE_BY_SCORE = {7: 0.7, 8: 1.0, 9: 1.3, 10: 1.5}
    DEFAULT_WEIGHTS = {"agreement": 1.0, "quality": 1.0, "win_rate": 1.0, "inter_market": 1.0}

    def score(self, consensus: dict, quality: dict, strategy_name: str,
              regime: str, session: str, inter_market: dict) -> dict:
        try:
            weights = self._get_evolved_weights()

            total = max(1, consensus.get("total", 12))
            agree = consensus.get("agree", 0)
            ratio = agree / total
            required_ratio = consensus.get("required", 9) / total
            if ratio >= 0.95:
                agreement_pts = 3
            elif ratio >= 0.85:
                agreement_pts = 2
            elif ratio >= required_ratio:
                agreement_pts = 1
            else:
                agreement_pts = 0

            q = quality.get("score", 50)
            if q >= 80:
                quality_pts = 3
            elif q >= 60:
                quality_pts = 2
            elif q >= 40:
                quality_pts = 1
            else:
                quality_pts = 0

            evolution = load_memory("strategy_selector_evolution", {})
            key = f"{strategy_name}:{regime}:{session}"
            hist = evolution.get(key, {"wins": 0, "trades": 0})
            if hist.get("trades", 0) >= 5:
                win_rate_pts = round((hist["wins"] / hist["trades"]) * 2, 2)
            else:
                win_rate_pts = 1.0  # not enough history yet — neutral, not penalized

            mult = inter_market.get("conviction_multiplier", 1.0)
            if mult >= 1.0:
                inter_pts = 2
            elif mult >= 0.8:
                inter_pts = 1
            else:
                inter_pts = 0

            weighted = (agreement_pts * weights["agreement"] + quality_pts * weights["quality"] +
                        win_rate_pts * weights["win_rate"] + inter_pts * weights["inter_market"])
            max_possible = (3 * weights["agreement"] + 3 * weights["quality"] +
                            2 * weights["win_rate"] + 2 * weights["inter_market"])
            score_10 = round((weighted / max_possible) * 10) if max_possible > 0 else 0
            score_10 = max(0, min(10, score_10))

            proceed = score_10 >= self.MIN_CONVICTION_TO_TRADE
            size_mult = self.SIZE_BY_SCORE.get(score_10, round(score_10 * 0.1, 2))

            result = {
                "score": score_10,
                "proceed": proceed,
                "size_multiplier": size_mult if proceed else 0.0,
                "breakdown": {
                    "agreement_pts": agreement_pts, "quality_pts": quality_pts,
                    "win_rate_pts": win_rate_pts, "inter_market_pts": inter_pts,
                },
                "reason": (f"Conviction {score_10}/10 (agreement={agreement_pts}/3, quality={quality_pts}/3, "
                           f"win_rate={win_rate_pts}/2, inter_market={inter_pts}/2)" +
                           ("" if proceed else " — below the 7/10 minimum, trade skipped")),
                "time": datetime.now(timezone.utc).isoformat(),
            }
            save_memory("last_conviction_score", result)
            return result
        except Exception as e:
            return {"score": 0, "proceed": False, "size_multiplier": 0.0, "breakdown": {},
                    "reason": f"Conviction scoring error: {e} — blocking trade to be safe",
                    "time": datetime.now(timezone.utc).isoformat()}

    def _get_evolved_weights(self) -> dict:
        try:
            memory = load_memory("conviction_scorer_evolution", {"weights": dict(self.DEFAULT_WEIGHTS), "samples": []})
            return {**self.DEFAULT_WEIGHTS, **memory.get("weights", {})}
        except Exception:
            return dict(self.DEFAULT_WEIGHTS)

    def evolve(self, breakdown: dict, outcome: str):
        """
        Records which factor's sub-score was strong/weak for this trade
        and whether it won, then nudges each factor's weight toward
        whichever factors actually predicted real outcomes rather than a
        fixed, hand-picked weighting forever.
        """
        try:
            memory = load_memory("conviction_scorer_evolution", {"weights": dict(self.DEFAULT_WEIGHTS), "samples": []})
            samples = memory.get("samples", [])
            samples.append({"breakdown": breakdown, "outcome": outcome,
                             "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-150:]
            memory["samples"] = samples

            if len(samples) >= 30:
                weights = dict(memory.get("weights", self.DEFAULT_WEIGHTS))
                for factor, pts_key, max_pts in [
                    ("agreement", "agreement_pts", 3), ("quality", "quality_pts", 3),
                    ("win_rate", "win_rate_pts", 2), ("inter_market", "inter_market_pts", 2),
                ]:
                    high = [s for s in samples if s["breakdown"].get(pts_key, 0) >= max_pts * 0.66]
                    low = [s for s in samples if s["breakdown"].get(pts_key, 0) < max_pts * 0.66]
                    if len(high) >= 8 and len(low) >= 8:
                        high_wr = sum(1 for s in high if s["outcome"] == "WIN") / len(high)
                        low_wr = sum(1 for s in low if s["outcome"] == "WIN") / len(low)
                        old = weights.get(factor, 1.0)
                        if high_wr > low_wr + 0.15:
                            weights[factor] = min(2.0, old + 0.1)
                        elif low_wr > high_wr + 0.15:
                            weights[factor] = max(0.3, old - 0.1)
                memory["weights"] = weights
                print(f"  [ConvictionScorer] Self-evolved factor weights: {weights}")

            save_memory("conviction_scorer_evolution", memory)
        except Exception as e:
            print(f"  [ConvictionScorer] Evolution error: {e}")

    def get_accuracy(self) -> dict:
        """Real accuracy: of trades that scored at/above the trade
        threshold, what fraction actually won?"""
        try:
            memory = load_memory("conviction_scorer_evolution", {"samples": []})
            samples = memory.get("samples", [])
            traded = [s for s in samples if sum(s["breakdown"].values()) >= self.MIN_CONVICTION_TO_TRADE]
            if not traded:
                return {"accuracy": None, "sample_size": 0}
            wins = sum(1 for s in traded if s["outcome"] == "WIN")
            return {"accuracy": round(wins / len(traded) * 100, 1), "sample_size": len(traded)}
        except Exception:
            return {"accuracy": None, "sample_size": 0}
