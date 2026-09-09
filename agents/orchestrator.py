"""
Agent 5 — Orchestrator Agent
Coordinates all agents and makes the final trading decision.
Combines: News bias + Market structure + SMC signal + Risk validation
"""

import sys
import os
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents.news_agent import NewsAgent
from agents.market_agent import MarketAgent
from agents.risk_agent import RiskAgent
from agents.agent_memory import (
    record_agent_signal, get_agent_confidence_multiplier
)
from agents.volume_agent import VolumeAgent
from agents.mtf_agent import MTFAgent
from agents.correlation_agent import CorrelationAgent
from agents.weekly_bias_agent import WeeklyBiasAgent
from agents.volatility_filter_agent import VolatilityFilterAgent
from agents.psychology_agent import PsychologyAgent
from agents.market_conditions_agent import MarketConditionsAgent
from agents.quality_scorer import TradeQualityScorer
from agents.strategy_selector_agent import StrategySelectorAgent
from agents.cot_agent import COTAgent
from agents.tpsl_agent import TPSLAgent
from agents.tradingview_ta_agent import TradingViewTAAgent

# Humanoid intelligence layers (10) — advisory/gating layers that run
# after the core agent consensus already approved a candidate signal.
from agents.emotional_discipline import EmotionalDisciplineAgent
from agents.risk_personality import RiskPersonalityAgent
from agents.market_memory import MarketMemoryAgent
from agents.self_reflection import SelfReflectionAgent
from agents.conviction_scorer import ConvictionScorerAgent
from agents.session_personality import SessionPersonalityAgent
from agents.trade_narrator import TradeNarratorAgent
from agents.false_signal_detector import FalseSignalDetectorAgent
from agents.market_intuition import MarketIntuitionAgent
from agents.news_engine import NewsEngineAgent


class Orchestrator:
    name = "ORCHESTRATOR"

    def __init__(self):
        self.news_agent   = NewsAgent()
        self.market_agent = MarketAgent()
        self.risk_agent   = RiskAgent()
        self.volume_agent     = VolumeAgent()
        self.mtf_agent        = MTFAgent()
        self.correlation_agent = CorrelationAgent()
        self.weekly_bias_agent = WeeklyBiasAgent()
        self.volatility_filter    = VolatilityFilterAgent()
        self.psychology_agent     = PsychologyAgent()
        self.market_conditions    = MarketConditionsAgent()
        self.quality_scorer       = TradeQualityScorer()
        self.strategy_selector    = StrategySelectorAgent()
        self.cot_agent            = COTAgent()
        self.tpsl_agent           = TPSLAgent()
        self.tradingview_ta_agent = TradingViewTAAgent()

        # Humanoid intelligence layers
        self.emotional_discipline = EmotionalDisciplineAgent()
        self.risk_personality     = RiskPersonalityAgent()
        self.market_memory        = MarketMemoryAgent()
        self.self_reflection      = SelfReflectionAgent()
        self.conviction_scorer    = ConvictionScorerAgent()
        self.session_personality  = SessionPersonalityAgent()
        self.trade_narrator       = TradeNarratorAgent()
        self.false_signal_detector = FalseSignalDetectorAgent()
        self.market_intuition     = MarketIntuitionAgent()
        self.news_engine          = NewsEngineAgent()

    def _safe_result(self, future, default, label):
        try:
            return future.result()
        except Exception as e:
            print(f"  [{label}] Error: {e} — using defaults")
            return default

    def _consensus(self, direction, news, market, mtf, correlation, weekly,
                    volume, vol_filter, psychology, mkt_cond, risk, cot, tv_ta) -> dict:
        """
        9-of-12 agent consensus gate. Counts only the agents that produce a real
        pre-trade directional or approve/block signal — Monitor, Trade Manager,
        Position Scaling, and the Orchestrator itself are excluded since they
        have no pre-trade opinion. The selected strategy's own signal counts as
        one vote (it's the candidate direction being evaluated).
        """
        # Agent biases use BULLISH/BEARISH/NEUTRAL; the candidate signal direction
        # uses LONG/SHORT — map the latter onto the former before comparing.
        expected_bias = {"LONG": "BULLISH", "SHORT": "BEARISH"}.get(direction, direction)
        dxy_bias = correlation.get("dxy_bias", "NEUTRAL")
        votes = {
            "NEWS_AGENT":              news.get("bias") in (expected_bias, "NEUTRAL"),
            "MARKET_AGENT":            market.get("bias") in (expected_bias, "NEUTRAL"),
            "SMC_AGENT":               True,  # the candidate signal itself
            "MTF_AGENT":               mtf.get("bias") in (expected_bias, "NEUTRAL"),
            "CORRELATION_AGENT":       not ((dxy_bias == "STRONG_USD" and direction == "LONG") or
                                             (dxy_bias == "WEAK_USD" and direction == "SHORT")),
            "WEEKLY_BIAS_AGENT":       weekly.get("bias") in (expected_bias, "NEUTRAL"),
            "VOLUME_AGENT":            bool(volume.get("confirmed")),
            "VOLATILITY_FILTER_AGENT": bool(vol_filter.get("allow", True)),
            "PSYCHOLOGY_AGENT":        True,  # sizing-only, never a directional veto
            "MARKET_CONDITIONS_AGENT": bool(mkt_cond.get("allow", True)),
            "RISK_AGENT":              bool(risk.get("approved")),
            "COT_AGENT":               cot.get("bias", "NEUTRAL") in (expected_bias, "NEUTRAL"),
            # Advisory, same as COT — never a hard block on its own. Fails
            # open to NEUTRAL (an automatic "agree") if TradingView's public
            # endpoint is unavailable, so an outage there can never stop
            # the bot from trading.
            "TRADINGVIEW_TA_AGENT":    tv_ta.get("bias", "NEUTRAL") in (expected_bias, "NEUTRAL"),
        }
        agree = sum(1 for v in votes.values() if v)
        detail = ", ".join(f"{k}={'Y' if v else 'N'}" for k, v in votes.items())
        return {"agree": agree, "total": len(votes), "required": 9, "votes": votes, "detail": detail}

    def run(self, df_1h, df_5m, portfolio_value: float = 10000.0) -> dict:
        """
        Runs all agents and returns final decision.
        Downloads ALL timeframe data ONCE at the start and reuses across agents.
        """
        print(f"\n[Orchestrator] Running all agents...")

        # Download all extra timeframes ONCE here — never again inside individual agents
        import pandas as pd
        from twelve_data_helper import get_daily as td_daily, get_4h as td_4h
        try:
            df_daily = td_daily("XAU/USD", "1y")
            df_4h    = td_4h("XAU/USD", "60d")
            if df_daily is not None:
                df_daily = df_daily.dropna()
            if df_4h is not None:
                df_4h = df_4h.dropna()
            d_len = len(df_daily) if df_daily is not None else 0
            h_len = len(df_4h) if df_4h is not None else 0
            print(f"  [Orchestrator] Data loaded: Daily={d_len}bars 4H={h_len}bars 1H={len(df_1h)}bars 5M={len(df_5m)}bars")
        except Exception as _de:
            print(f"  [Orchestrator] Data download error: {_de}")
            df_daily = df_4h = None

        current_px = float(df_5m["Close"].iloc[-1]) if df_5m is not None and len(df_5m) > 0 else 0

        # Run all independent, I/O-bound agents in parallel — none of these depend
        # on each other's output, only on the market data already loaded above.
        # Threads (not processes) are correct since every call here is network/DB
        # bound, not CPU-bound, so the GIL never becomes the bottleneck.
        # Trade-off: we no longer short-circuit on an early gate (e.g. NewsAgent
        # blocking) before running the rest — a blocked cycle still pays for all
        # 9 calls, accepted in exchange for turning a multi-minute sequential
        # scan into a few seconds.
        with ThreadPoolExecutor(max_workers=11) as pool:
            f_news    = pool.submit(self.news_agent.analyze)
            f_market  = pool.submit(self.market_agent.analyze, df_1h, df_5m)
            f_psych   = pool.submit(self.psychology_agent.analyze, portfolio_value)
            f_mktcond = pool.submit(self.market_conditions.analyze, df_5m, current_px)
            f_corr    = pool.submit(self.correlation_agent.analyze, "NONE")
            f_weekly  = pool.submit(self.weekly_bias_agent.analyze, df_daily)
            f_volfilt = pool.submit(self.volatility_filter.analyze)
            f_volume  = pool.submit(self.volume_agent.analyze, df_5m)
            f_mtf     = pool.submit(self.mtf_agent.analyze, df_daily, df_4h, df_1h, df_5m)
            f_cot     = pool.submit(self.cot_agent.analyze)
            f_tv_ta   = pool.submit(self.tradingview_ta_agent.analyze)

            news        = f_news.result()
            market      = f_market.result()
            psychology  = self._safe_result(f_psych, {"state": "CONFIDENT", "size_multiplier": 1.0, "min_rr": 1.5, "min_confluence": 4}, "PsychologyAgent")
            mkt_cond    = self._safe_result(f_mktcond, {"allow": True, "reason": "Error — defaulting to allow"}, "MarketConditions")
            correlation = self._safe_result(f_corr, {"confirmed": True, "dxy_change": 0, "dxy_bias": "NEUTRAL", "reason": "Error — defaulting to allow"}, "CorrelationAgent")
            weekly      = f_weekly.result()
            vol_filter  = self._safe_result(f_volfilt, {"allow": True, "reason": "Error — defaulting to allow"}, "VolFilter")
            volume      = f_volume.result()
            mtf         = f_mtf.result()
            cot         = self._safe_result(f_cot, {"bias": "NEUTRAL", "net_change": 0, "reason": "Error — defaulting to neutral"}, "COTAgent")
            tv_ta       = self._safe_result(f_tv_ta, {"bias": "NEUTRAL", "available": False, "reason": "Error — defaulting to neutral"}, "TradingViewTAAgent")

        # Persist every agent's real, just-computed output — regardless of
        # where this function returns below — so the dashboard can show real
        # last-known agent state instead of static placeholder text. This is
        # the only place all of these are guaranteed to be available
        # together, since several early-return checks below would otherwise
        # skip saving whichever agents haven't printed yet.
        try:
            from datetime import datetime, timezone
            from database import save_memory
            save_memory("last_agent_snapshot", {
                "time": datetime.now(timezone.utc).isoformat(),
                "news": news, "market": market, "psychology": psychology,
                "market_conditions": mkt_cond, "correlation": correlation,
                "weekly_bias": weekly, "volatility_filter": vol_filter,
                "volume": volume, "mtf": mtf, "cot": cot, "tradingview_ta": tv_ta,
            })
        except Exception as _se:
            print(f"  [Orchestrator] Agent snapshot save error: {_se}")

        # ── Phase 1: Record heartbeats for every agent that ran successfully ──
        try:
            from error_health import record_heartbeat
            for agent_name in ("news_agent", "market_agent", "psychology_agent",
                               "market_conditions", "correlation_agent",
                               "weekly_bias_agent", "volatility_filter",
                               "volume_agent", "mtf_agent", "cot_agent",
                               "tradingview_ta_agent"):
                record_heartbeat(agent_name)
        except Exception:
            pass

        # Agent 1: News
        print(f"  [NewsAgent]   Bias={news['bias']} | Safe={news['safe_to_trade']} | {news['reason']}")
        news_conditions = {"session": news.get("bias", "NEUTRAL"), "regime": "N/A"}
        news_multiplier = get_agent_confidence_multiplier("NEWS_AGENT", news_conditions)
        print(f"  [NewsAgent]   Confidence multiplier: {news_multiplier:.2f}x (from learned patterns)")

        if not news["safe_to_trade"]:
            return {"action": "SKIP", "reason": f"NewsAgent blocked: {news['reason']}", "agents": {"news": news}}

        # Agent 2: Market structure
        print(f"  [MarketAgent] Bias={market['bias']} | Trend={market['trend']} | {len(market['fvgs'])} FVGs")

        # Agent 13: Psychology & Drawdown state
        print(f"  [PsychologyAgent] State={psychology['state']} | Size={psychology['size_multiplier']}x | {psychology['reason'][:80]}")

        # Agent 14: Market conditions (spread, liquidity void, session bias)
        print(f"  [MarketConditions] Allow={mkt_cond['allow']} | {mkt_cond['reason'][:80]}")
        if not mkt_cond["allow"]:
            return {"action": "SKIP", "reason": f"MarketConditions: {mkt_cond['reason']}", "agents": {}}

        # Agent 10: Correlation check (DXY) — direction unknown yet, just check DXY state
        print(f"  [CorrelationAgent] DXY={correlation['dxy_change']}% | Confirmed={correlation['confirmed']} | {correlation['reason']}")

        # Agent 11: Weekly bias (uses pre-downloaded daily data)
        print(f"  [WeeklyBias]       Bias={weekly['bias']} | Confidence={weekly['confidence']} | {weekly['reason']}")

        # Agent 12: Market open volatility filter
        print(f"  [VolFilter]        Allow={vol_filter['allow']} | {vol_filter['reason']}")
        if not vol_filter["allow"]:
            return {"action": "SKIP", "reason": f"VolFilter: {vol_filter['reason']}", "agents": {}}

        # Agent 7: Volume confirmation (advisory - one vote in the 9/12
        # consensus gate below + a quality-score input, never a hard block).
        # Audit finding: as a hard pre-selector gate this blocked 12 of 14
        # real cycles in one live window (real GC=F volume was genuinely
        # thin), stopping ALL 5 strategies from even being tried — and it
        # can never self-calibrate its threshold since it prevents the very
        # trades it would need to learn from. Downgraded to advisory, same
        # as COT/DXY below, per explicit instruction.
        print(f"  [VolumeAgent]  Confirmed={volume['confirmed']} | Ratio={volume['volume_ratio']}x | {volume['reason']}")

        # Agent 8: MTF confluence (uses pre-downloaded data)
        print(f"  [MTFAgent]     Bias={mtf['bias']} | Score={mtf['score']} | Allow={mtf['allow']} | {mtf['reason']}")
        if not mtf["allow"]:
            return {"action": "SKIP", "reason": f"MTFAgent rejected: {mtf['reason']}", "agents": {"news": news, "volume": volume, "mtf": mtf}}

        # Agent 16: Commitment of Traders (institutional positioning, advisory - one vote, never a hard block)
        print(f"  [COTAgent]     Bias={cot['bias']} | NetChange={cot.get('net_change', 0):+,} | {cot['reason']}")

        # Agent 17: TradingView TA cross-check (public technical-analysis rating, advisory - one vote, never a hard block)
        print(f"  [TradingViewTA] Bias={tv_ta.get('bias')} | Available={tv_ta.get('available')} | {tv_ta.get('reason', '')}")

        # Strategy Selector: pick best strategy for current conditions
        try:
            adx_val = 20.0
            reason_txt = market.get("reason", "")
            if "ADX=" in reason_txt:
                adx_part = reason_txt.split("ADX=")[1].split()[0].rstrip(",)")
                adx_val = float(adx_part)
        except Exception:
            adx_val = 20.0

        regime = market.get("trend", "UNKNOWN")
        selection = self.strategy_selector.select(
            regime=regime,
            session=news.get("bias", "NEUTRAL"),
            adx=adx_val,
            mtf_bias=mtf.get("bias", "NEUTRAL"),
            dxy_bias=correlation.get("dxy_bias", "NEUTRAL"),
            weekly_bias=weekly.get("bias", "NEUTRAL"),
            volume_ratio=volume.get("volume_ratio", 1.0),
        )

        # Try candidates in ranked order until one actually has a live
        # signal. A strategy scoring highest on ideal-conditions match
        # doesn't mean it has a real setup right now (confirmation candle,
        # displacement, HTF alignment all still have to line up) — only
        # trying the #1 pick and giving up on NONE was silently discarding
        # real signals sitting a rank or two lower every single cycle.
        signal = {"signal": "NONE"}
        chosen_name, chosen_score, tried = None, 0, []
        for candidate in selection["ranked"]:
            sig = candidate["strategy"].get_signal(df_1h, df_5m, df_4h, df_daily)
            tried.append(f"{candidate['name']}={sig.get('signal','NONE')}")
            if sig.get("signal") in ("LONG", "SHORT"):
                signal = sig
                chosen_name, chosen_score = candidate["name"], candidate["score"]
                break

        print(f"  [StrategySelector] Tried: {', '.join(tried[:8])}"
              f"{' ...' if len(tried) > 8 else ''}")

        try:
            from datetime import datetime as _dt, timezone as _tz
            from database import save_memory as _save_mem
            _save_mem("last_strategy_attempt", {
                "time": _dt.now(_tz.utc).isoformat(),
                "regime": regime, "tried": tried, "n_ranked": len(selection["ranked"]),
                "chosen": chosen_name,
            })
        except Exception:
            pass

        if signal.get("signal") == "NONE":
            return {"action": "SKIP",
                    "reason": f"No signal from any of {len(selection['ranked'])} eligible strategies this cycle",
                    "agents": {}}

        print(f"  [SelectedStrategy] {chosen_name} (score {chosen_score}/100): Signal={signal['signal']} | {signal.get('reason','')[:60]}")
        self.strategy_selector.record_selection(chosen_name, regime, news.get("bias", "NEUTRAL"), chosen_score)

        # TPSLAgent takes over risk-parameter sizing from here — replaces
        # whatever static ATR-multiplier SL/TP the strategy itself proposed
        # with this (strategy, regime)'s self-evolved multipliers, so stop
        # and target distances actually adapt from real trade outcomes
        # instead of being fixed forever inside the strategy's own code.
        #
        # Exception: strategies registered in gold_autotrader's
        # STRATEGY_CUSTOM_EXIT_STRATEGIES (currently just AVP_MEAN_REVERSION)
        # target fair value itself (POC/HVN) rather than a fixed ATR
        # multiple — TPSLAgent overriding that TP would silently throw away
        # the entire point of the strategy. Skipped for those, unless the
        # strategy has been auto-demoted back to the universal policy for
        # rapid losses (get_strategy_exit_mode() reflects that demotion).
        tpsl_key = None
        try:
            from gold_autotrader import get_strategy_exit_mode
            custom_exit = get_strategy_exit_mode(chosen_name) == "custom"
        except Exception:
            custom_exit = False

        if custom_exit:
            print(f"  [TPSLAgent] Skipped — {chosen_name} targets its own fair-value TP "
                  f"(SL={signal['sl']:.2f} TP={signal['tp']:.2f})")
        else:
            try:
                from strategies.strategy_library import get_atr
                atr_5m = get_atr(df_5m)
                tpsl = self.tpsl_agent.decide(chosen_name, regime, signal["signal"],
                                               float(signal.get("entry", current_px)), atr_5m)
                signal["sl"], signal["tp"], signal["rr"] = tpsl["sl"], tpsl["tp"], tpsl["rr"]
                tpsl_key = tpsl["key"]
                print(f"  [TPSLAgent] {tpsl_key}: SL={signal['sl']:.2f} TP={signal['tp']:.2f} "
                      f"(sl_mult={tpsl['sl_mult']} tp_mult={tpsl['tp_mult']} rr={tpsl['rr']})")
            except Exception as _te:
                print(f"  [TPSLAgent] Error: {_te} — keeping strategy's own SL/TP")

        from strategies.strategy_library import get_session as _get_session
        smc_conditions = {"session": _get_session(), "regime": market.get("trend", "UNKNOWN")}
        smc_multiplier = get_agent_confidence_multiplier("SMC_AGENT", smc_conditions)

        if signal["signal"] == "NONE":
            return {"action": "SKIP", "reason": f"SMCAgent: {signal['reason']}", "agents": {"news": news, "market": market, "signal": signal}}

        # Confluence check: News bias must align with SMC signal
        if news["bias"] != "NEUTRAL":
            if signal["signal"] == "LONG" and news["bias"] == "BEARISH":
                return {"action": "SKIP", "reason": f"SMC says LONG but news is BEARISH — no confluence", "agents": {"news": news, "market": market, "signal": signal}}
            if signal["signal"] == "SHORT" and news["bias"] == "BULLISH":
                return {"action": "SKIP", "reason": f"SMC says SHORT but news is BULLISH — no confluence", "agents": {"news": news, "market": market, "signal": signal}}

        # Market structure alignment
        if signal["signal"] == "LONG" and market["bias"] == "BEARISH":
            print(f"  [Orchestrator] Warning: LONG signal against BEARISH market structure — proceeding with caution")
        if signal["signal"] == "SHORT" and market["bias"] == "BULLISH":
            print(f"  [Orchestrator] Warning: SHORT signal against BULLISH market structure — proceeding with caution")

        # Agent 4: Risk validation
        risk = self.risk_agent.validate(signal, portfolio_value)
        print(f"  [RiskAgent]   Approved={risk['approved']} | {risk['reason']}")

        if not risk["approved"]:
            return {"action": "SKIP", "reason": f"RiskAgent blocked: {risk['reason']}", "agents": {"news": news, "market": market, "signal": signal, "risk": risk}}

        # Agent consensus gate: require at least 9 of 13 pre-trade agents to agree
        consensus = self._consensus(signal["signal"], news, market, mtf, correlation,
                                     weekly, volume, vol_filter, psychology, mkt_cond, risk, cot, tv_ta)
        print(f"  [Consensus]   {consensus['agree']}/{consensus['total']} agree (need {consensus['required']}) | {consensus['detail']}")
        if consensus["agree"] < consensus["required"]:
            return {"action": "SKIP",
                    "reason": f"Consensus {consensus['agree']}/{consensus['total']} agents agree (need {consensus['required']})",
                    "agents": {"news": news, "market": market, "signal": signal, "risk": risk, "consensus": consensus}}

        # Score trade quality using all agent results
        try:
            agent_results = {
                "news": news, "market": market, "volume": volume,
                "mtf": mtf, "weekly": weekly, "correlation": correlation,
            }
            quality = self.quality_scorer.score(signal, agent_results)
            print(f"  [QualityScorer]   Score={quality['score']}/100 | Grade={quality['grade']} | Size={quality['size_mult']}x")

            if quality["size_mult"] == 0:
                return {"action": "SKIP", "reason": f"Quality score too low ({quality['score']}/100) — trade not worth taking", "agents": agent_results}

            # Adjust lot size by quality score
            final_lot = round(risk["lot_size"] * quality["size_mult"], 4)
            final_lot = max(0.01, final_lot)
        except Exception as _qe:
            print(f"  [QualityScorer] Error: {_qe} — using default size")
            quality = {"score": 50, "grade": "B DECENT", "size_mult": 1.0}
            final_lot = risk["lot_size"]

        # Apply learned agent confidence multipliers (self-evolving sizing)
        learned_mult = max(0.5, min(1.3, news_multiplier)) * max(0.5, min(1.3, smc_multiplier))
        final_lot = round(final_lot * learned_mult, 4)
        final_lot = max(0.01, final_lot)
        print(f"  [Orchestrator] Learned confidence multiplier applied: {learned_mult:.2f}x (news={news_multiplier:.2f}x, smc={smc_multiplier:.2f}x)")

        # ── Humanoid Intelligence Layers ─────────────────────────────
        # Ten advisory/gating layers on top of the consensus that already
        # approved this candidate — the difference between "technically a
        # valid setup" and "a setup an experienced trader would actually
        # size up and take right now." Run concurrently via
        # ThreadPoolExecutor: most of these do real network/DB I/O
        # (inter-market fetch, trade-history reads for self-reflection/
        # market-memory/conviction), which is a genuine wall-clock win
        # under the GIL even though the handful of pure-computation
        # layers (momentum acceleration, microstructure) don't themselves
        # get faster from threading.
        from strategies.strategy_library import get_session as _get_real_session
        real_session = _get_real_session()
        direction = signal["signal"]
        try:
            atr_5m = get_atr(df_5m)
        except Exception:
            atr_5m = 0.0
        gold_1h_change_pct = 0.0
        try:
            if len(df_5m) > 12:
                base = float(df_5m["Close"].iloc[-12])
                gold_1h_change_pct = (current_px - base) / base * 100 if base else 0.0
        except Exception:
            pass

        with ThreadPoolExecutor(max_workers=8) as hpool:
            h_emotional  = hpool.submit(self.emotional_discipline.analyze, portfolio_value)
            h_risk_pers  = hpool.submit(self.risk_personality.analyze, df_1h)
            h_mem        = hpool.submit(self.market_memory.analyze, current_px)
            h_inter      = hpool.submit(self.correlation_agent.get_inter_market_score, direction, gold_1h_change_pct)
            h_session    = hpool.submit(self.session_personality.analyze, df_5m)
            h_false_sig  = hpool.submit(self.false_signal_detector.analyze, signal["entry"], df_5m, atr_5m)
            h_intuition  = hpool.submit(self.market_intuition.analyze, df_5m, direction)
            h_reflection = hpool.submit(self.self_reflection.maybe_generate)
            h_news_engine = hpool.submit(self.news_engine.full_report, df_1h, df_5m)

            emotional   = self._safe_result(h_emotional, {"state": "NORMAL", "size_multiplier": 1.0, "min_consensus_required": 9, "trade_allowed": True, "reason": "error default"}, "EmotionalDiscipline")
            risk_pers   = self._safe_result(h_risk_pers, {"mode": "NORMAL", "size_multiplier": 1.0, "trade_allowed": True, "reason": "error default"}, "RiskPersonality")
            mkt_memory  = self._safe_result(h_mem, {"bias": "NEUTRAL", "weight": 0.0, "reason": "error default"}, "MarketMemory")
            inter_market = self._safe_result(h_inter, {"conviction_multiplier": 1.0, "score": 50, "flags": [], "reason": "error default"}, "InterMarket")
            session_pers = self._safe_result(h_session, {"session": real_session, "size_multiplier": 1.0, "reason": "error default"}, "SessionPersonality")
            false_signal = self._safe_result(h_false_sig, {"false_signal_score": 0, "action": "CLEAR", "size_multiplier": 1.0, "reason": "error default"}, "FalseSignalDetector")
            intuition   = self._safe_result(h_intuition, {"composite_score": 0, "reason": "error default"}, "MarketIntuition")
            reflection  = self._safe_result(h_reflection, {"generated": False}, "SelfReflection")
            news_engine_report = self._safe_result(h_news_engine, {"trading_decision": {"action": "TRADE_NORMALLY", "reason": "error default"}}, "NewsEngine")

        print(f"  [EmotionalDiscipline] State={emotional['state']} | Size={emotional['size_multiplier']}x | {emotional['reason']}")
        print(f"  [RiskPersonality]     Mode={risk_pers['mode']} | {risk_pers['reason']}")
        print(f"  [MarketMemory]        Bias={mkt_memory['bias']} | Weight={mkt_memory['weight']} | {mkt_memory['reason']}")
        print(f"  [InterMarket]         Score={inter_market['score']}/100 | Multiplier={inter_market['conviction_multiplier']}x | {inter_market['reason']}")
        print(f"  [SessionPersonality]  {session_pers['session']} | {session_pers['reason']}")
        print(f"  [FalseSignalDetector] Score={false_signal['false_signal_score']}% | Action={false_signal['action']} | {false_signal['reason']}")
        print(f"  [MarketIntuition]     Composite={intuition['composite_score']:+d} | {intuition['reason']}")
        if reflection.get("generated"):
            print(f"  [SelfReflection]      Daily report generated for {reflection['report']['date']} — {reflection['report']['win_rate']}% WR, ${reflection['report']['total_pnl']:+.2f}")
        news_decision = news_engine_report.get("trading_decision", {"action": "TRADE_NORMALLY", "reason": "no report"})
        print(f"  [NewsEngine]          {news_decision['action']} — {news_decision['reason']}")

        # Conviction scorer combines consensus + quality + historical win
        # rate + inter-market alignment into a single 1-10 score. Only
        # 7+ proceeds.
        conviction = self.conviction_scorer.score(consensus, quality, chosen_name, regime, real_session, inter_market)
        print(f"  [ConvictionScorer]    {conviction['reason']}")
        if not conviction["proceed"]:
            return {"action": "SKIP", "reason": f"ConvictionScorer: {conviction['reason']}",
                    "agents": {"news": news, "market": market, "signal": signal, "conviction": conviction}}

        # Emotional discipline / risk personality hard gates
        if not emotional["trade_allowed"]:
            return {"action": "SKIP", "reason": f"EmotionalDiscipline: {emotional['reason']}",
                    "agents": {"emotional": emotional}}
        if consensus["agree"] < emotional.get("min_consensus_required", 9):
            return {"action": "SKIP",
                    "reason": f"EmotionalDiscipline requires {emotional['min_consensus_required']}/{consensus['total']} consensus (only {consensus['agree']} agreed)",
                    "agents": {"emotional": emotional, "consensus": consensus}}
        if not risk_pers.get("trade_allowed", True):
            return {"action": "SKIP", "reason": f"RiskPersonality: {risk_pers['reason']}",
                    "agents": {"risk_personality": risk_pers}}
        if false_signal["false_signal_score"] >= 90:
            return {"action": "SKIP", "reason": f"FalseSignalDetector: {false_signal['reason']}",
                    "agents": {"false_signal": false_signal}}

        # News Engine's Trading Decision Module (module 14 of the news
        # engine spec) — real gate on top of everything else, driven by
        # the calendar/geopolitical/volatility/fear checks that just ran.
        if news_decision["action"] in ("EMERGENCY_STOP", "PAUSE_NEW_ENTRIES", "MANAGE_EXISTING_ONLY"):
            return {"action": "SKIP", "reason": f"NewsEngine: {news_decision['action']} — {news_decision['reason']}",
                    "agents": {"news_engine": news_decision}}
        news_engine_size_mult = 0.5 if news_decision["action"] == "REDUCE_SIZE" else 1.0

        # Combine every humanoid-layer size multiplier with the existing
        # quality/confidence-adjusted lot size from above.
        combined_size_mult = (conviction["size_multiplier"] * emotional["size_multiplier"] *
                               risk_pers["size_multiplier"] * session_pers["size_multiplier"] *
                               false_signal["size_multiplier"] * news_engine_size_mult)
        final_lot = round(final_lot * combined_size_mult, 4)
        final_lot = max(0.01, final_lot)
        print(f"  [Orchestrator] Humanoid-layer size multiplier applied: {combined_size_mult:.2f}x -> final lot {final_lot}")

        # Trade narrator writes the narrative and can refuse a setup
        # whose narrative pattern has historically lost too often.
        narrative = self.trade_narrator.write_narrative(chosen_name, signal, consensus, conviction, regime, real_session, quality)
        print(f"  [TradeNarrator]       {narrative['narrative']}")
        if narrative.get("refused"):
            return {"action": "SKIP", "reason": f"TradeNarrator: {narrative['refuse_reason']}",
                    "agents": {"narrative": narrative}}

        # All agents agree — execute trade
        final_decision = {
            "action":        signal["signal"],
            "entry":         signal["entry"],
            "sl":            signal["sl"],
            "tp":            signal["tp"],
            "rr":            signal["rr"],
            "lot_size":      final_lot,
            "quality":       quality,
            "confluence":    signal.get("confluence", []),
            "reason":        signal["reason"],
            "strategy_name": chosen_name,
            "tpsl_key":      tpsl_key,
            # Every agent's raw output, not just the four originally exposed
            # here - gold_autotrader.py needs volume/mtf/correlation/weekly/
            # vol_filter's actual values at trade-open time so each agent's
            # evolve() can be called with the exact data that led to this
            # trade when it eventually closes. Without this, evolve() has no
            # way to know what to learn from.
            "agents": {
                "news": news, "market": market, "signal": signal, "risk": risk,
                "volume": volume, "mtf": mtf, "correlation": correlation,
                "weekly": weekly, "vol_filter": vol_filter, "cot": cot,
                "consensus": consensus,
                # Humanoid intelligence layers — same reason as above:
                # each layer's own evolve() needs the exact values that
                # led to THIS trade once it closes.
                "emotional": emotional, "risk_personality": risk_pers,
                "market_memory": mkt_memory, "inter_market": inter_market,
                "session_personality": session_pers, "false_signal": false_signal,
                "intuition": intuition, "conviction": conviction, "narrative": narrative,
                "real_session": real_session, "news_engine": news_decision,
            }
        }
        try:
            from agents.meta_decision_engine import MetaDecisionEngine
            final_decision["rationale"] = MetaDecisionEngine().summarize(final_decision)
        except Exception as _me:
            print(f"  [MetaDecisionEngine] Error: {_me}")
        return final_decision
