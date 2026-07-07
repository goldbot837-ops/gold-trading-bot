"""
Trade Quality Scorer
Scores every trade 1-100 based on how many agents agree,
confidence levels, R:R quality, and market conditions.
Higher score = bigger position size.
Self-evolving: learns which score thresholds actually predict wins.
"""
from datetime import datetime, timezone
from database import load_memory, save_memory


class TradeQualityScorer:
    name = "QUALITY_SCORER"

    SCORE_WEIGHTS = {
        "rr_ratio":          20,  # max 20 points
        "agent_agreement":   25,  # max 25 points
        "session_quality":   15,  # max 15 points
        "mtf_alignment":     20,  # max 20 points
        "volume_strength":   10,  # max 10 points
        "weekly_bias":       10,  # max 10 points
    }

    def score(self, decision: dict, agent_results: dict) -> dict:
        total = 0
        breakdown = {}

        # R:R quality (max 20)
        rr = decision.get("rr", 0)
        rr_score = min(20, int(rr * 6))
        breakdown["rr_ratio"] = rr_score
        total += rr_score

        # Agent agreement (max 25)
        agents_checked = 0
        agents_passed  = 0
        for key, val in agent_results.items():
            if isinstance(val, dict):
                agents_checked += 1
                if val.get("confirmed", True) and val.get("allow", True) and val.get("safe_to_trade", True):
                    agents_passed += 1
        agreement_pct = (agents_passed / agents_checked * 100) if agents_checked > 0 else 50
        agreement_score = int(agreement_pct * 0.25)
        breakdown["agent_agreement"] = agreement_score
        total += agreement_score

        # Session quality (max 15)
        news = agent_results.get("news", {})
        news_confidence = news.get("confidence", 0)
        session_score = min(15, int(news_confidence * 0.15))
        breakdown["session_quality"] = session_score
        total += session_score

        # MTF alignment (max 20)
        mtf = agent_results.get("mtf", {})
        mtf_score_raw = mtf.get("score", 50)
        mtf_score = min(20, int(mtf_score_raw * 0.20))
        breakdown["mtf_alignment"] = mtf_score
        total += mtf_score

        # Volume strength (max 10)
        volume = agent_results.get("volume", {})
        vol_ratio = volume.get("volume_ratio", 1.0)
        vol_score = min(10, int(vol_ratio * 4))
        breakdown["volume_strength"] = vol_score
        total += vol_score

        # Weekly bias alignment (max 10)
        weekly = agent_results.get("weekly", {})
        weekly_conf = weekly.get("confidence", 0)
        weekly_score = min(10, int(weekly_conf * 0.10))
        breakdown["weekly_bias"] = weekly_score
        total += weekly_score

        # Size multiplier based on score
        size_mult = self._get_size_multiplier(total)

        result = {
            "score":        total,
            "breakdown":    breakdown,
            "grade":        self._get_grade(total),
            "size_mult":    size_mult,
            "reason":       f"Trade quality: {total}/100 ({self._get_grade(total)}) — size {size_mult}x"
        }

        self._record_score(total, decision.get("action", "NONE"))
        return result

    def _get_grade(self, score: int) -> str:
        if score >= 80: return "A+ ELITE"
        if score >= 65: return "A STRONG"
        if score >= 50: return "B DECENT"
        if score >= 35: return "C WEAK"
        return "D SKIP"

    def _get_size_multiplier(self, score: int) -> float:
        evolved = self._get_evolved_thresholds()
        if score >= evolved["elite"]:   return 1.5
        if score >= evolved["strong"]:  return 1.0
        if score >= evolved["decent"]:  return 0.75
        if score >= evolved["weak"]:    return 0.5
        return 0.0  # skip trade entirely

    def _get_evolved_thresholds(self) -> dict:
        try:
            memory = load_memory("quality_scorer_evolution", {
                "elite": 80, "strong": 65, "decent": 50, "weak": 35
            })
            return memory
        except Exception:
            return {"elite": 80, "strong": 65, "decent": 50, "weak": 35}

    def _record_score(self, score: int, action: str):
        try:
            history = load_memory("trade_quality_history", [])
            history.append({"score": score, "action": action,
                           "time": datetime.now(timezone.utc).isoformat(),
                           "outcome": None})
            history = history[-200:]
            save_memory("trade_quality_history", history)
        except Exception:
            pass

    def record_outcome(self, score: int, outcome: str):
        """Self-evolve thresholds based on which scores actually win."""
        try:
            history = load_memory("trade_quality_history", [])
            for h in reversed(history):
                if h["score"] == score and h["outcome"] is None:
                    h["outcome"] = outcome
                    break
            save_memory("trade_quality_history", history)

            completed = [h for h in history if h.get("outcome")]
            if len(completed) < 20:
                return

            memory = self._get_evolved_thresholds()
            for grade, threshold_key in [("elite", "elite"), ("strong", "strong"),
                                          ("decent", "decent"), ("weak", "weak")]:
                above = [h for h in completed if h["score"] >= memory[threshold_key]]
                below = [h for h in completed if h["score"] < memory[threshold_key]]
                if len(above) >= 8 and len(below) >= 8:
                    above_wr = sum(1 for h in above if h["outcome"] == "WIN") / len(above)
                    below_wr = sum(1 for h in below if h["outcome"] == "WIN") / len(below)
                    old = memory[threshold_key]
                    if above_wr > below_wr + 0.15:
                        memory[threshold_key] = min(95, memory[threshold_key] + 2)
                    elif below_wr > above_wr + 0.15:
                        memory[threshold_key] = max(20, memory[threshold_key] - 2)
                    if memory[threshold_key] != old:
                        print(f"  [QualityScorer] Self-evolved {threshold_key} threshold: {old} → {memory[threshold_key]}")

            save_memory("quality_scorer_evolution", memory)
        except Exception as e:
            print(f"  [QualityScorer] Evolution error: {e}")
