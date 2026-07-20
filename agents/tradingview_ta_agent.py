"""
Agent — TradingView Technical Analysis Cross-Check.

Pulls TradingView's own public technical-analysis summary rating for
XAUUSD — the real "Strong Buy / Buy / Neutral / Sell / Strong Sell"
gauge shown on tradingview.com's own Technicals tab, computed from ~26
real oscillators (RSI, Stochastic, CCI, ADX, MACD, etc.) and moving
averages (SMA/EMA 10-200) — across three timeframes (1h/4h/1d), and
translates it into this bot's existing BULLISH/BEARISH/NEUTRAL
vocabulary.

Public data only via the tradingview-ta library — no TradingView
account, login, or API key required (same library the already-vetted
TradingView MCP server depends on). Purely advisory: one vote in
Orchestrator._consensus(), the same role COT/DXY correlation already
have — never a hard block on its own, and fails open (NEUTRAL,
available=False) if the library isn't installed or the fetch fails,
so a TradingView outage can never stop the bot from trading.

Cached (bot_memory, shared across both Railway services) for
CACHE_MINUTES to avoid hammering TradingView's public endpoint every
5-minute cycle — same pattern already used for the ForexFactory
calendar and Twelve Data 5m feed.
"""
import time
from datetime import datetime, timezone, timedelta
from database import load_memory, save_memory

CACHE_MINUTES = 15
SYMBOL = "XAUUSD"
SCREENER = "cfd"
EXCHANGE = "OANDA"


class TradingViewTAAgent:
    name = "TRADINGVIEW_TA_AGENT"

    def analyze(self) -> dict:
        try:
            cached = load_memory("tv_ta_cache", {})
        except Exception:
            cached = {}
        ct = cached.get("time")
        if ct:
            try:
                if datetime.now(timezone.utc) - datetime.fromisoformat(ct) < timedelta(minutes=CACHE_MINUTES):
                    return cached.get("result", self._unavailable("cached-empty"))
            except Exception:
                pass

        result = self._fetch()
        try:
            save_memory("tv_ta_cache", {"time": datetime.now(timezone.utc).isoformat(), "result": result})
        except Exception:
            pass
        return result

    def _fetch(self) -> dict:
        try:
            from tradingview_ta import TA_Handler, Interval
        except ImportError:
            return self._unavailable("tradingview-ta not installed")

        intervals = {
            "1h": Interval.INTERVAL_1_HOUR,
            "4h": Interval.INTERVAL_4_HOURS,
            "1d": Interval.INTERVAL_1_DAY,
        }
        per_tf = {}
        for i, (label, interval) in enumerate(intervals.items()):
            # TradingView's public (unauthenticated) TA endpoint rate-limits
            # a burst of back-to-back requests — confirmed live (three
            # requests fired with zero spacing got a 429 on all three).
            # The community-maintained tradingview-mcp server independently
            # found the same thing and added a documented ~0.8s minimum
            # spacing between calls; matched here with a bit of margin.
            if i > 0:
                time.sleep(1.0)
            try:
                h = TA_Handler(symbol=SYMBOL, screener=SCREENER, exchange=EXCHANGE, interval=interval)
                a = h.get_analysis()
                per_tf[label] = {
                    "recommendation": a.summary["RECOMMENDATION"],
                    "buy": a.summary["BUY"], "sell": a.summary["SELL"], "neutral": a.summary["NEUTRAL"],
                    "rsi": a.indicators.get("RSI"), "adx": a.indicators.get("ADX"),
                    "close": a.indicators.get("close"),
                }
            except Exception as e:
                per_tf[label] = {"error": str(e)}

        valid = {k: v for k, v in per_tf.items() if "error" not in v}
        if not valid:
            return {"bias": "NEUTRAL", "available": False,
                     "reason": "TradingView TA fetch failed on all timeframes", "timeframes": per_tf,
                     "time": datetime.now(timezone.utc).isoformat()}

        bull = sum(1 for v in valid.values() if "BUY" in v["recommendation"])
        bear = sum(1 for v in valid.values() if "SELL" in v["recommendation"])
        if bull > bear:
            bias = "BULLISH"
        elif bear > bull:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"

        primary = valid.get("1h", next(iter(valid.values())))
        return {
            "bias": bias,
            "available": True,
            "primary_recommendation": primary["recommendation"],
            "timeframes": valid,
            "agreement": (f"{max(bull, bear)}/{len(valid)} timeframes {bias.lower()}"
                          if bias != "NEUTRAL" else f"{len(valid)} timeframes split"),
            "reason": (f"TradingView TA: {primary['recommendation']} on 1h "
                       f"({primary['buy']} buy / {primary['sell']} sell / {primary['neutral']} neutral)"),
            "time": datetime.now(timezone.utc).isoformat(),
        }

    def _unavailable(self, reason: str) -> dict:
        return {"bias": "NEUTRAL", "available": False, "reason": reason,
                "time": datetime.now(timezone.utc).isoformat()}
