"""
Trade Signal Engine — composite, human-readable XAUUSD trade signal.

Aggregates every real signal already available elsewhere in the bot: the
6-strategy library's live get_signal() output, the News Engine's Trading
Decision + market direction prediction, market structure bias, multi-
timeframe alignment, weekly bias, COT positioning, and DXY correlation —
into one composite score and a single BUY/SELL/HOLD-style classification
with real, traceable reasoning.

This is advisory/display only — it does NOT open, close, or size any
position. Live trade execution remains exclusively Orchestrator.run()'s
job (SMC_AGENT / gold_autotrader.py). This engine reads the same real,
already-computed agent state the live orchestrator saves every real cycle
(bot_memory["last_agent_snapshot"]) plus a fresh call to each strategy's
own get_signal(), so nothing here is a second execution path or a
fabricated number.

"High quality" gate: a directional call (BUY/SELL/STRONG_*) requires both
a minimum composite score AND at least MIN_AGREEING_FACTORS independent
inputs pointing the same direction — one dominant factor alone is not
enough. If the News Engine's own Trading Decision says PAUSE_NEW_ENTRIES
or EMERGENCY_STOP, the signal is forced to HOLD regardless of score,
respecting the same safety gate the live bot itself obeys.
"""
from datetime import datetime, timezone
from strategies.strategy_library import ALL_STRATEGIES
from database import load_memory


class TradeSignalEngine:
    name = "TRADE_SIGNAL_ENGINE"

    MIN_AGREEING_FACTORS = 3
    STRONG_THRESHOLD = 60
    BUY_THRESHOLD = 25

    def generate(self, df_1h, df_5m, df_4h=None, df_daily=None) -> dict:
        snapshot = load_memory("last_agent_snapshot", {}) or {}
        market      = snapshot.get("market", {}) or {}
        correlation = snapshot.get("correlation", {}) or {}
        weekly      = snapshot.get("weekly_bias", {}) or {}
        volume      = snapshot.get("volume", {}) or {}
        mtf         = snapshot.get("mtf", {}) or {}
        cot         = snapshot.get("cot", {}) or {}
        tv_ta       = snapshot.get("tradingview_ta", {}) or {}
        snapshot_time = snapshot.get("time")

        # Fresh per-strategy signals — the single highest-quality input,
        # since these already passed each strategy's own full rule set
        # (session/regime gates, structure, confirmation candles, etc.).
        strategy_signals = []
        for strat in ALL_STRATEGIES:
            try:
                sig = strat.get_signal(df_1h, df_5m, df_4h, df_daily)
            except Exception as e:
                sig = {"signal": "NONE", "reason": f"error: {e}"}
            strategy_signals.append({"strategy": strat.name, **sig})
        active = [s for s in strategy_signals if s.get("signal") in ("LONG", "SHORT")]

        # News Engine — real Trading Decision + composite market direction
        # prediction (already aggregates USD/bonds/geopolitics/sentiment/
        # fear/COT on its own — reused here, not recomputed).
        try:
            from agents.news_engine import NewsEngineAgent
            news_report = NewsEngineAgent().full_report(df_1h, df_5m)
        except Exception as e:
            news_report = {"error": str(e)}
        trading_decision = news_report.get("trading_decision", {}) or {}
        direction_pred    = news_report.get("market_direction_prediction", {}) or {}

        score = 0
        factors = []
        votes = []   # +1 bullish / -1 bearish per independent input, for the quality gate

        if active:
            strongest = max(active, key=lambda s: s.get("rr", 0))
            score += 40 if strongest["signal"] == "LONG" else -40
            votes.append(1 if strongest["signal"] == "LONG" else -1)
            factors.append(f"{strongest['strategy']} has a live {strongest['signal']} setup "
                            f"(R:R {strongest.get('rr', '?')}) — {strongest.get('reason', '')}")

        mbias = market.get("bias")
        if mbias == "BULLISH":
            score += 15; votes.append(1); factors.append("Market structure BULLISH")
        elif mbias == "BEARISH":
            score -= 15; votes.append(-1); factors.append("Market structure BEARISH")

        mtf_bias, mtf_score = mtf.get("bias"), mtf.get("score", 0) or 0
        if mtf_bias == "BULLISH":
            score += round(mtf_score / 100 * 20); votes.append(1)
            factors.append(f"Multi-timeframe alignment BULLISH ({mtf_score}%)")
        elif mtf_bias == "BEARISH":
            score -= round(mtf_score / 100 * 20); votes.append(-1)
            factors.append(f"Multi-timeframe alignment BEARISH ({mtf_score}%)")

        wbias, wconf = weekly.get("bias"), weekly.get("confidence", 0) or 0
        if wbias == "BULLISH":
            score += round(wconf / 100 * 15); votes.append(1)
            factors.append(f"Weekly bias BULLISH ({wconf}% confidence)")
        elif wbias == "BEARISH":
            score -= round(wconf / 100 * 15); votes.append(-1)
            factors.append(f"Weekly bias BEARISH ({wconf}% confidence)")

        dpred_score = direction_pred.get("score")
        if dpred_score is not None:
            score += round(dpred_score * 0.25)
            if abs(dpred_score) >= 20:
                votes.append(1 if dpred_score > 0 else -1)
                factors.append(f"News Engine market direction: {direction_pred.get('direction')} "
                                f"(score {dpred_score}, confidence {direction_pred.get('confidence')})")

        cbias = cot.get("bias")
        if cbias == "BULLISH":
            score += 10; votes.append(1); factors.append("COT: large speculators net long / building longs")
        elif cbias == "BEARISH":
            score -= 10; votes.append(-1); factors.append("COT: large speculators net short / building shorts")

        tv_bias = tv_ta.get("bias")
        if tv_ta.get("available") and tv_bias in ("BULLISH", "BEARISH"):
            if tv_bias == "BULLISH":
                score += 10; votes.append(1)
            else:
                score -= 10; votes.append(-1)
            factors.append(f"TradingView TA: {tv_ta.get('primary_recommendation')} "
                            f"({tv_ta.get('agreement', '')})")

        dxy_bias = correlation.get("dxy_bias")
        if dxy_bias == "WEAK_USD":
            score += 10; votes.append(1); factors.append("USD weakening — supportive for gold")
        elif dxy_bias == "STRONG_USD":
            score -= 10; votes.append(-1); factors.append("USD strengthening — headwind for gold")

        score = max(-100, min(100, score))
        bull_votes = sum(1 for v in votes if v > 0)
        bear_votes = sum(1 for v in votes if v < 0)
        agreeing = max(bull_votes, bear_votes)

        decision_action = trading_decision.get("action")
        forced_hold = decision_action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_STOP", "MANAGE_EXISTING_ONLY")

        if forced_hold:
            classification = "HOLD"
            quality_note = f"News Engine Trading Decision is {decision_action} — signal suppressed regardless of score"
        elif agreeing < self.MIN_AGREEING_FACTORS:
            classification = "HOLD"
            quality_note = (f"Only {agreeing} independent factor(s) agree — below the "
                             f"{self.MIN_AGREEING_FACTORS} needed for a high-quality call")
        elif score >= self.STRONG_THRESHOLD:
            classification = "STRONG_BUY"; quality_note = f"{agreeing} factors agree bullish"
        elif score >= self.BUY_THRESHOLD:
            classification = "BUY"; quality_note = f"{agreeing} factors agree bullish"
        elif score <= -self.STRONG_THRESHOLD:
            classification = "STRONG_SELL"; quality_note = f"{agreeing} factors agree bearish"
        elif score <= -self.BUY_THRESHOLD:
            classification = "SELL"; quality_note = f"{agreeing} factors agree bearish"
        else:
            classification = "HOLD"; quality_note = "Score inside the neutral band"

        confidence = min(100, abs(score))
        if volume.get("confirmed") is False:
            confidence = round(confidence * 0.7)
            factors.append(f"Volume not confirmed ({volume.get('volume_ratio', '?')}x) — confidence reduced")

        # Only surface concrete entry/SL/TP when a real, currently-live
        # strategy signal exists AND its direction agrees with the final
        # classification — never invent levels, and never show a LONG
        # trade plan under a SELL headline or vice-versa.
        signal_dir = 1 if classification in ("BUY", "STRONG_BUY") else (-1 if classification in ("SELL", "STRONG_SELL") else 0)
        trade_levels = None
        if active and signal_dir != 0:
            matching = [s for s in active if (s["signal"] == "LONG" and signal_dir > 0) or (s["signal"] == "SHORT" and signal_dir < 0)]
            if matching:
                best = max(matching, key=lambda s: s.get("rr", 0))
                trade_levels = {
                    "source_strategy": best["strategy"],
                    "entry": best.get("entry"), "sl": best.get("sl"),
                    "tp": best.get("tp"), "rr": best.get("rr"),
                }

        return {
            "time": datetime.now(timezone.utc).isoformat(),
            "signal": classification,
            "score": score,
            "confidence": confidence,
            "agreeing_factors": agreeing,
            "min_agreeing_required": self.MIN_AGREEING_FACTORS,
            "quality_note": quality_note,
            "factors": factors,
            "trade_levels": trade_levels,
            "strategy_signals": strategy_signals,
            "news_trading_decision": trading_decision,
            "market_direction_prediction": direction_pred,
            "tradingview_ta": tv_ta,
            "agent_snapshot_time": snapshot_time,
        }
