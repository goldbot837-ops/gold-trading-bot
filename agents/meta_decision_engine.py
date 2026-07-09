"""
Agent 18 — Meta Decision Engine
Every piece needed to explain a trade already exists — consensus votes,
quality score, TPSL sizing, which strategy was picked and why — but it's
scattered across a dozen agents' log lines with no single legible place
to read "why did this trade happen." This doesn't make any decision
itself (the consensus gate, RiskAgent, and QualityScorer already decided
whether/how to trade); it consolidates what they already decided into
one human-readable rationale, attached to the trade record so it's still
readable weeks later, not just in that cycle's log output.
"""


class MetaDecisionEngine:
    name = "META_DECISION_ENGINE"

    def summarize(self, decision: dict) -> dict:
        agents = decision.get("agents", {})
        news        = agents.get("news", {})
        market      = agents.get("market", {})
        mtf         = agents.get("mtf", {})
        correlation = agents.get("correlation", {})
        weekly      = agents.get("weekly", {})
        cot         = agents.get("cot", {})
        consensus   = agents.get("consensus", {})
        quality     = decision.get("quality", {})

        factors = []

        def add(label, value, favorable):
            factors.append({"label": label, "value": str(value), "favorable": bool(favorable)})

        add("Strategy", decision.get("strategy_name", "--"), True)
        add("News bias", news.get("bias", "--"), news.get("bias", "NEUTRAL") != "NEUTRAL")
        add("Market structure", f"{market.get('bias', '--')} / {market.get('trend', '--')}",
            market.get("bias", "NEUTRAL") != "NEUTRAL")
        add("MTF alignment", f"{mtf.get('score', 0)}/100", bool(mtf.get("allow")))
        add("DXY correlation", correlation.get("dxy_bias", "--"), bool(correlation.get("confirmed", True)))
        add("Weekly bias", f"{weekly.get('bias', '--')} ({weekly.get('confidence', 0)}%)",
            weekly.get("bias", "NEUTRAL") != "NEUTRAL")
        add("COT institutional", cot.get("bias", "--"), cot.get("bias", "NEUTRAL") != "NEUTRAL")
        add("Agent consensus", f"{consensus.get('agree', 0)}/{consensus.get('total', 0)} (need {consensus.get('required', '--')})",
            consensus.get("agree", 0) >= consensus.get("required", 999))
        add("Quality score", f"{quality.get('score', '--')}/100 ({quality.get('grade', '--')})",
            (quality.get("score") or 0) >= 60)
        add("Reward:Risk", decision.get("rr", "--"), (decision.get("rr") or 0) >= 1.5)

        favorable_values = [f["value"] for f in factors if f["favorable"]]

        return {
            "action":          decision.get("action"),
            "strategy":        decision.get("strategy_name"),
            "confidence_score": quality.get("score"),
            "grade":           quality.get("grade"),
            "rr":              decision.get("rr"),
            "lot_size":        decision.get("lot_size"),
            "factors":         factors,
            "summary":         " · ".join(favorable_values[:6]) if favorable_values else "No strongly favorable factors — trade approved on minimum thresholds only",
        }
