"""
News Engine — unified market-intelligence layer.

Combines 14 modules into one real, checkable picture and a final
trading-decision recommendation:
  1. Economic Calendar   6. Commodity Module     11. Volatility Module
  2. USD Strength        7. Equity Market        12. Sentiment Module
  3. Bond Market         8. Market Fear          13. Breaking News
  4. Central Bank        9. Gold Market          14. Trading Decision
  5. Geopolitical Risk   10. Liquidity Module

Every module uses real, already-accessible data:
- Economic Calendar / Central Bank: the same free ForexFactory global
  calendar feed news_guard.py already fetches (99 real events/week,
  covering all 8 major central banks by country code).
- USD/Bond/Commodity/Equity/Fear: real yfinance tickers.
- Gold Market: reuses COTAgent's real CFTC positioning data.
- Liquidity: reuses SessionPersonalityAgent's real UTC session state.
- Volatility: reuses the same ATR/ADX already computed elsewhere.
- Geopolitical Risk / Breaking News / Sentiment: real headlines + real
  entity-level sentiment scores from MarketAux (user-provided API key),
  not fabricated. If MARKETAUX_API_KEY isn't set, these three modules
  honestly report "unavailable" instead of inventing headlines.

Two modules from the original spec are NOT included because no free,
real data source exists for them: Gold ETF tonnage flows / physical
demand (India/China) and credit-spread / banking-stress data. COMEX
positioning (the one genuinely free part of "Gold Market") is covered
via the real COT data already in this codebase.
"""
import os
import urllib.request
import json
from datetime import datetime, timezone, timedelta
from database import load_memory, save_memory
from news_guard import _fetch_ff_calendar

MARKETAUX_CACHE_MINUTES = 20
MARKETS_CACHE_MINUTES = 10

CENTRAL_BANKS = {
    "USD": "Federal Reserve", "EUR": "European Central Bank", "GBP": "Bank of England",
    "JPY": "Bank of Japan", "CNY": "People's Bank of China", "AUD": "Reserve Bank of Australia",
    "CHF": "Swiss National Bank", "CAD": "Bank of Canada",
}

ECON_CATEGORIES = {
    "Inflation": ["cpi", "ppi", "pce", "core cpi", "core ppi", "core pce", "inflation"],
    "Employment": ["non-farm", "nfp", "unemployment", "average hourly earnings", "adp",
                   "jobless claims", "jolts", "payroll", "employment change"],
    "Federal Reserve": ["fomc", "federal reserve", "beige book", "jackson hole",
                         "fed chair", "powell", "interest rate", "rate decision", "fed speaks"],
    "Economic Growth": ["gdp", "retail sales", "industrial production", "durable goods", "factory orders"],
    "Manufacturing & Services": ["ism manufacturing", "ism services", "pmi",
                                  "consumer confidence", "michigan sentiment", "s&p global"],
}

GEOPOLITICAL_KEYWORDS = [
    "war", "strike", "military", "terrorist", "attack", "sanction", "sanctions",
    "coup", "invasion", "election", "trade war", "tariff", "diplomatic crisis",
    "airstrike", "ceasefire", "conflict", "missile", "nuclear",
]

HAWKISH_KEYWORDS = ["hawkish", "rate hike", "tightening", "raise rates", "inflation rises", "strong dollar"]
DOVISH_KEYWORDS = ["dovish", "rate cut", "easing", "pause hikes", "inflation falls", "dollar weak"]
RISK_OFF_KEYWORDS = ["crisis", "crash", "sell-off", "selloff", "panic", "recession", "contagion", "war", "attack"]
RISK_ON_KEYWORDS = ["rally", "record high", "risk appetite", "optimism", "recovery"]

FED_KEYWORDS = ["fed chair", "powell", "federal reserve", "fomc", "rate decision", "fed speaks", "jackson hole"]
TRUMP_KEYWORDS = ["trump", "white house", "president trump"]

FEED_HISTORY_MAX = 40


class NewsEngineAgent:
    name = "NEWS_ENGINE"

    # ── 1. Economic Calendar ─────────────────────────────────────────
    def economic_calendar(self, days: int = 7) -> dict:
        try:
            events = _fetch_ff_calendar()
            now = datetime.now(timezone.utc)
            horizon = now + timedelta(days=days)
            categorized = {cat: [] for cat in ECON_CATEGORIES}
            uncategorized = []
            for e in events:
                if e.get("country", "").upper() != "USD":
                    continue
                impact = e.get("impact", "").lower()
                if impact not in ("high", "medium"):
                    continue
                try:
                    event_time = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
                except Exception:
                    continue
                if not (now <= event_time <= horizon):
                    continue
                title_lower = e.get("title", "").lower()
                entry = {"title": e.get("title"), "time": event_time.strftime("%Y-%m-%d %H:%M UTC"),
                         "impact": e.get("impact"), "forecast": e.get("forecast"),
                         "previous": e.get("previous"), "actual": e.get("actual")}
                matched = False
                for cat, kws in ECON_CATEGORIES.items():
                    if any(kw in title_lower for kw in kws):
                        categorized[cat].append(entry)
                        matched = True
                        break
                if not matched:
                    uncategorized.append(entry)
            total = sum(len(v) for v in categorized.values()) + len(uncategorized)
            return {"categories": categorized, "other": uncategorized, "total": total,
                    "window_days": days, "time": now.isoformat()}
        except Exception as e:
            return {"categories": {}, "other": [], "total": 0, "error": str(e)}

    # ── 4. Central Bank Module ───────────────────────────────────────
    def central_bank_events(self, days: int = 7) -> dict:
        try:
            events = _fetch_ff_calendar()
            now = datetime.now(timezone.utc)
            horizon = now + timedelta(days=days)
            by_bank = {name: [] for name in CENTRAL_BANKS.values()}
            for e in events:
                country = e.get("country", "").upper()
                bank = CENTRAL_BANKS.get(country)
                if not bank:
                    continue
                if e.get("impact", "").lower() not in ("high", "medium"):
                    continue
                try:
                    event_time = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
                except Exception:
                    continue
                if not (now <= event_time <= horizon):
                    continue
                by_bank[bank].append({"title": e.get("title"), "time": event_time.strftime("%Y-%m-%d %H:%M UTC"),
                                       "impact": e.get("impact")})
            active = {k: v for k, v in by_bank.items() if v}
            return {"banks": active, "total": sum(len(v) for v in active.values()), "time": now.isoformat()}
        except Exception as e:
            return {"banks": {}, "total": 0, "error": str(e)}

    # ── shared real-market-data helper (yfinance, cached) ────────────
    def _market_snapshot(self) -> dict:
        cached = load_memory("news_engine_markets", {})
        ct = cached.get("time")
        if ct:
            try:
                if datetime.now(timezone.utc) - datetime.fromisoformat(ct) < timedelta(minutes=MARKETS_CACHE_MINUTES):
                    return cached
            except Exception:
                pass
        import yfinance as yf
        import pandas as pd

        tickers_map = {
            "dxy": "DX-Y.NYB", "vix": "^VIX",
            "us5y": "^FVX", "us10y": "^TNX", "us30y": "^TYX",
            "wti": "CL=F", "brent": "BZ=F", "silver": "SI=F",
            "copper": "HG=F", "platinum": "PL=F", "palladium": "PA=F",
            "sp500": "^GSPC", "nasdaq": "^IXIC", "dow": "^DJI",
            "nikkei": "^N225", "hangseng": "^HSI",
        }
        snapshot = {"time": datetime.now(timezone.utc).isoformat()}
        
        try:
            ticker_str = " ".join(tickers_map.values())
            df = yf.download(ticker_str, period="5d", interval="1h", auto_adjust=True, progress=False, group_by="ticker")
            
            for key, t in tickers_map.items():
                price, chg = None, None
                try:
                    if t in df.columns.levels[0]:
                        sub_df = df[t].dropna()
                        if len(sub_df) >= 2:
                            close = sub_df["Close"].values
                            price = round(float(close[-1]), 3)
                            chg = round(float((close[-1] - close[-2]) / close[-2] * 100), 3)
                except Exception:
                    pass
                snapshot[key] = {"price": price, "change_1h_pct": chg}
        except Exception as e:
            print(f"  [NewsEngine] _market_snapshot fetch error: {e}")
            for key in tickers_map.keys():
                snapshot[key] = {"price": None, "change_1h_pct": None}

        save_memory("news_engine_markets", snapshot)
        return snapshot

    # ── 2. USD Strength ───────────────────────────────────────────────
    def usd_strength(self) -> dict:
        m = self._market_snapshot()
        dxy = m.get("dxy", {})
        chg = dxy.get("change_1h_pct")
        if chg is None:
            return {"price": None, "change_1h_pct": None, "momentum": "UNKNOWN", "reason": "DXY data unavailable"}
        momentum = "STRONG_USD" if chg > 0.3 else ("WEAK_USD" if chg < -0.3 else "NEUTRAL")
        return {"price": dxy.get("price"), "change_1h_pct": chg, "momentum": momentum,
                "reason": f"DXY {'up' if chg >= 0 else 'down'} {abs(chg):.2f}%/1h"}

    # ── 3. Bond Market ────────────────────────────────────────────────
    def bond_market(self) -> dict:
        m = self._market_snapshot()
        result = {"us5y": m.get("us5y"), "us10y": m.get("us10y"), "us30y": m.get("us30y"),
                  "note": "No free real-time 2Y Treasury yield source — omitted rather than approximated"}
        y10 = m.get("us10y", {}).get("change_1h_pct")
        if y10 is not None:
            result["real_yields_rising"] = y10 > 0.05
            result["reason"] = f"10Y yield {'rising' if y10 > 0 else 'falling'} {abs(y10):.3f}%/1h"
        return result

    # ── 6. Commodity Module ───────────────────────────────────────────
    def commodities(self) -> dict:
        m = self._market_snapshot()
        return {k: m.get(k) for k in ("wti", "brent", "silver", "copper", "platinum", "palladium")}

    # ── 7. Equity Market Module ───────────────────────────────────────
    def equities(self) -> dict:
        m = self._market_snapshot()
        return {k: m.get(k) for k in ("sp500", "nasdaq", "dow", "nikkei", "hangseng")}

    # ── 8. Market Fear Module ─────────────────────────────────────────
    def market_fear(self) -> dict:
        m = self._market_snapshot()
        vix = m.get("vix", {})
        chg = vix.get("change_1h_pct")
        level = vix.get("price")
        regime = "UNKNOWN"
        if level is not None:
            regime = "ELEVATED" if level >= 25 else ("CALM" if level < 15 else "NORMAL")
        return {"vix": level, "change_1h_pct": chg, "regime": regime,
                "note": "Credit spreads / banking-sector stress have no free real-time source — omitted"}

    # ── 9. Gold Market Module (real COT positioning) ─────────────────
    def gold_market(self) -> dict:
        try:
            from agents.cot_agent import COTAgent
            cot = COTAgent().analyze()
        except Exception as e:
            cot = {"bias": "NEUTRAL", "reason": f"COT error: {e}"}
        return {"comex_positioning": cot,
                "note": "Gold ETF tonnage flows and India/China physical demand have no free real-time source — omitted"}

    # ── 10. Liquidity Module (reuses SessionPersonalityAgent) ─────────
    def liquidity(self, df_5m=None) -> dict:
        try:
            from agents.session_personality import SessionPersonalityAgent
            return SessionPersonalityAgent().analyze(df_5m)
        except Exception as e:
            return {"session": "UNKNOWN", "error": str(e)}

    # ── 11. Volatility Module (reuses real ATR/ADX) ───────────────────
    def volatility(self, df_1h=None) -> dict:
        try:
            from strategies.strategy_library import get_atr
            from regime_detector import compute_adx
            if df_1h is None or len(df_1h) < 20:
                return {"atr": None, "adx": None, "reason": "Insufficient data"}
            atr = get_atr(df_1h)
            adx = float(compute_adx(df_1h).iloc[-1])
            atr_hist = (df_1h["High"] - df_1h["Low"]).tail(100)
            pctile = float((atr_hist <= (df_1h["High"].iloc[-1] - df_1h["Low"].iloc[-1])).mean()) if len(atr_hist) else 0.5
            spike = pctile > 0.9
            return {"atr": round(atr, 2), "adx": round(adx, 1), "current_range_percentile": round(pctile, 2),
                    "atr_spike": spike, "reason": ("ATR spike — current range in top 10% of last 100 bars" if spike
                                                     else "Normal volatility")}
        except Exception as e:
            return {"atr": None, "adx": None, "reason": f"Volatility check error: {e}"}

    # ── shared MarketAux fetch (heavily cached — free tier is tight) ──
    def _fetch_marketaux(self) -> list:
        cached = load_memory("news_engine_marketaux", {})
        ct = cached.get("time")
        if ct:
            try:
                if datetime.now(timezone.utc) - datetime.fromisoformat(ct) < timedelta(minutes=MARKETAUX_CACHE_MINUTES):
                    return cached.get("articles", [])
            except Exception:
                pass

        api_key = os.environ.get("MARKETAUX_API_KEY", "")
        if not api_key:
            return []
        try:
            # published_after + sort=published_desc are required — without
            # them MarketAux's relevance ranking happily surfaces old (e.g.
            # 2022 Russia-Ukraine war) articles that still keyword-match
            # "gold" or "war" well, which would misreport ancient news as
            # current risk. 48h window matches this module's own
            # breaking-news / geopolitical-risk freshness expectations.
            # Verified directly against the live API: a compound multi-term
            # "OR" search (e.g. "gold OR federal reserve OR war OR
            # sanctions") returns 0 results even when each term alone
            # returns real matches — MarketAux's query parser doesn't
            # handle it as expected. "gold" alone (302 real matches in
            # testing) already surfaces Fed/war/sanctions articles when
            # they're gold-relevant, which is the actually useful lens for
            # this bot anyway.
            published_after = (datetime.now(timezone.utc) - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")
            url = ("https://api.marketaux.com/v1/news/all?search=gold"
                   f"&language=en&limit=3&sort=published_desc&published_after={published_after}&api_token={api_key}")
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            data = json.loads(urllib.request.urlopen(req, timeout=10).read())
            articles = []
            for a in data.get("data", []):
                entities = a.get("entities", [])
                sentiment = entities[0].get("sentiment_score") if entities else None
                articles.append({
                    "title": a.get("title"), "description": a.get("description"),
                    "published_at": a.get("published_at"), "source": a.get("source"),
                    "url": a.get("url"), "sentiment_score": sentiment,
                })
            save_memory("news_engine_marketaux", {"articles": articles, "time": datetime.now(timezone.utc).isoformat()})
            self._accumulate_feed_history(articles)
            return articles
        except Exception as e:
            print(f"  [NewsEngine] MarketAux fetch error: {e}")
            return cached.get("articles", [])

    def _accumulate_feed_history(self, new_articles):
        """
        MarketAux's free tier caps every single request at 3 articles
        (confirmed live: requesting limit=25 still returns exactly 3,
        meta.limit=3) — there's no way to get a real 15-headline feed
        from one call. So instead of fabricating volume, this keeps a
        real, deduplicated rolling history across every 20-minute
        refresh: each new fetch's 3 articles get merged in (by URL) and
        the list is trimmed to the most recent FEED_HISTORY_MAX. Over a
        few hours this naturally builds into a genuine multi-headline
        feed made entirely of real, previously-fetched articles — never
        an invented one.
        """
        try:
            history = load_memory("news_engine_feed_history", [])
            seen_urls = {a.get("url") for a in history if a.get("url")}
            for a in new_articles:
                if a.get("url") and a["url"] not in seen_urls:
                    history.append(a)
                    seen_urls.add(a["url"])
            history.sort(key=lambda a: a.get("published_at") or "", reverse=True)
            save_memory("news_engine_feed_history", history[:FEED_HISTORY_MAX])
        except Exception as e:
            print(f"  [NewsEngine] Feed history accumulation error: {e}")

    # ── 5. Geopolitical Risk Module (real headlines) ──────────────────
    def geopolitical_risk(self) -> dict:
        articles = self._fetch_marketaux()
        if not articles and not os.environ.get("MARKETAUX_API_KEY"):
            return {"risk_level": "UNKNOWN", "flagged": [], "reason": "MARKETAUX_API_KEY not configured"}
        flagged = []
        for a in articles:
            text = f"{a.get('title','')} {a.get('description','')}".lower()
            hits = [kw for kw in GEOPOLITICAL_KEYWORDS if kw in text]
            if hits:
                flagged.append({"title": a["title"], "matched": hits, "published_at": a["published_at"],
                                 "source": a["source"], "url": a["url"]})
        risk_level = "HIGH" if len(flagged) >= 2 else ("ELEVATED" if flagged else "LOW")
        return {"risk_level": risk_level, "flagged": flagged, "checked": len(articles)}

    # ── 12. Sentiment Module (real headlines + real sentiment scores) ─
    def sentiment(self) -> dict:
        articles = self._fetch_marketaux()
        if not articles:
            return {"classifications": [], "reason": "No real news data available"
                     if os.environ.get("MARKETAUX_API_KEY") else "MARKETAUX_API_KEY not configured"}
        classifications = []
        for a in articles:
            text = f"{a.get('title','')} {a.get('description','')}".lower()
            tags = []
            if any(k in text for k in HAWKISH_KEYWORDS): tags.append("HAWKISH")
            if any(k in text for k in DOVISH_KEYWORDS): tags.append("DOVISH")
            if any(k in text for k in RISK_OFF_KEYWORDS): tags.append("RISK_OFF")
            if any(k in text for k in RISK_ON_KEYWORDS): tags.append("RISK_ON")
            score = a.get("sentiment_score")
            if score is not None:
                tags.append("GOLD_BULLISH" if score > 0.3 else ("GOLD_BEARISH" if score < -0.3 else "GOLD_NEUTRAL"))
            classifications.append({"title": a["title"], "tags": tags, "sentiment_score": score,
                                     "published_at": a["published_at"]})
        return {"classifications": classifications}

    # ── 13. Breaking News Module (real, very-recent headlines) ────────
    def breaking_news(self, max_age_hours: float = 6) -> dict:
        articles = self._fetch_marketaux()
        if not articles:
            return {"alerts": [], "reason": "No real news data available"
                     if os.environ.get("MARKETAUX_API_KEY") else "MARKETAUX_API_KEY not configured"}
        now = datetime.now(timezone.utc)
        alerts = []
        for a in articles:
            try:
                pub = datetime.fromisoformat(a["published_at"].replace("Z", "+00:00"))
            except Exception:
                continue
            age_hours = (now - pub).total_seconds() / 3600
            if age_hours <= max_age_hours:
                alerts.append({"title": a["title"], "age_hours": round(age_hours, 1),
                                "source": a["source"], "url": a["url"], "sentiment_score": a.get("sentiment_score")})
        return {"alerts": alerts}

    # ── Human-Readable News Feed ────────────────────────────────────────
    def news_feed(self, limit: int = 15) -> list:
        """
        A plain, scrollable feed of real headlines — the accumulated
        history from _accumulate_feed_history(), each tagged (FED / TRUMP
        / GEOPOLITICAL / GENERAL) and given one short, plain-language
        sentence on what it means for gold. Written for someone with no
        trading background, not a trader's shorthand.
        """
        self._fetch_marketaux()  # ensures history is current before reading it
        history = load_memory("news_engine_feed_history", [])
        now = datetime.now(timezone.utc)
        feed = []
        for a in history[:limit]:
            title = a.get("title") or ""
            desc = a.get("description") or ""
            text = f"{title} {desc}".lower()

            tags = []
            if any(k in text for k in FED_KEYWORDS):
                tags.append("FED")
            if any(k in text for k in TRUMP_KEYWORDS):
                tags.append("TRUMP")
            if any(k in text for k in GEOPOLITICAL_KEYWORDS):
                tags.append("GEOPOLITICAL")
            if not tags:
                tags.append("GENERAL")

            score = a.get("sentiment_score")
            if score is not None and score > 0.3:
                impact = "Likely BULLISH for gold — this kind of news tends to push gold prices up."
            elif score is not None and score < -0.3:
                impact = "Likely BEARISH for gold — this kind of news tends to push gold prices down."
            else:
                impact = "Impact on gold looks NEUTRAL/mixed right now."

            try:
                pub = datetime.fromisoformat(a["published_at"].replace("Z", "+00:00"))
                age_hours = (now - pub).total_seconds() / 3600
                if age_hours < 1:
                    time_ago = f"{int(age_hours * 60)}m ago"
                elif age_hours < 24:
                    time_ago = f"{int(age_hours)}h ago"
                else:
                    time_ago = f"{int(age_hours / 24)}d ago"
            except Exception:
                time_ago = "recently"

            feed.append({
                "title": title, "source": a.get("source"), "url": a.get("url"),
                "time_ago": time_ago, "published_at": a.get("published_at"),
                "tags": tags, "sentiment_score": score, "impact": impact,
            })
        return feed

    def news_summary(self, direction_pred: dict) -> dict:
        """
        A plain-language, human-readable version of predict_market_direction()'s
        already-real composite score — not a new calculation, just a
        friendlier retelling of it, plus a count of how many Fed/Trump
        headlines fed into today's picture. This is the "what does all
        this mean for today/tomorrow" summary requested for the bottom
        of the News panel.
        """
        history = load_memory("news_engine_feed_history", [])
        fed_count = sum(1 for a in history if any(k in f"{a.get('title','')} {a.get('description','')}".lower() for k in FED_KEYWORDS))
        trump_count = sum(1 for a in history if any(k in f"{a.get('title','')} {a.get('description','')}".lower() for k in TRUMP_KEYWORDS))

        direction = direction_pred.get("direction", "NEUTRAL")
        confidence = direction_pred.get("confidence", 0)
        factors = direction_pred.get("factors", [])
        target_price = direction_pred.get("target_price")

        if direction == "BULLISH":
            headline = "Today's news leans BULLISH for gold — prices are more likely to drift higher over the next day or two."
        elif direction == "BEARISH":
            headline = "Today's news leans BEARISH for gold — prices are more likely to drift lower over the next day or two."
        else:
            headline = "Today's news is MIXED/NEUTRAL for gold — no strong pull in either direction right now."

        reason_sentence = ""
        if factors:
            reason_sentence = "Main reasons: " + "; ".join(factors[:3]) + "."

        source_note = []
        if fed_count:
            source_note.append(f"{fed_count} Fed-related headline(s)")
        if trump_count:
            source_note.append(f"{trump_count} Trump-related headline(s)")
        source_sentence = (f"This includes {' and '.join(source_note)} from the last 48 hours."
                            if source_note else "No Fed or Trump-specific headlines in the last 48 hours.")

        target_sentence = f" If the current weekly bias holds, the next real level to watch is around ${target_price:.2f}." if target_price else ""

        return {
            "headline": headline,
            "confidence": confidence,
            "reason": reason_sentence,
            "source_note": source_sentence,
            "target_note": target_sentence,
            "full_text": f"{headline} {reason_sentence} {source_sentence}{target_sentence}".strip(),
        }

    # ── 14. Trading Decision Module ────────────────────────────────────
    def decide_action(self, calendar: dict, geopolitical: dict, volatility: dict,
                       fear: dict, calendar_minutes_to_next_high_impact: float = None) -> dict:
        """
        Maps everything above onto one of 5 real actions. Order matters —
        checked most severe first.
        """
        reasons = []

        vix_level = (fear or {}).get("vix")
        if vix_level is not None and vix_level >= 35:
            return {"action": "EMERGENCY_STOP", "reason": f"VIX at extreme level ({vix_level}) — market conditions unreliable"}
        if geopolitical and geopolitical.get("risk_level") == "HIGH":
            return {"action": "EMERGENCY_STOP", "reason": "Multiple real geopolitical risk headlines flagged simultaneously"}

        if calendar_minutes_to_next_high_impact is not None and 0 <= calendar_minutes_to_next_high_impact <= 30:
            return {"action": "PAUSE_NEW_ENTRIES",
                    "reason": f"High-impact event in {calendar_minutes_to_next_high_impact:.0f} minutes"}

        if (volatility or {}).get("atr_spike"):
            reasons.append("ATR spike (top 10% of recent range)")
        if geopolitical and geopolitical.get("risk_level") == "ELEVATED":
            reasons.append("Geopolitical headline flagged")
        if vix_level is not None and vix_level >= 25:
            reasons.append(f"VIX elevated ({vix_level})")

        if len(reasons) >= 2:
            return {"action": "MANAGE_EXISTING_ONLY", "reason": "; ".join(reasons)}
        if reasons:
            return {"action": "REDUCE_SIZE", "reason": reasons[0]}

        return {"action": "TRADE_NORMALLY", "reason": "No elevated risk detected across calendar, volatility, fear, or geopolitical checks"}

    # ── Composite market-direction prediction ─────────────────────────
    def predict_market_direction(self, usd: dict, bonds: dict, geo: dict,
                                   sent: dict, fear: dict, gold: dict) -> dict:
        score = 0
        factors = []
        unknown_sources = []

        momentum = usd.get("momentum")
        if momentum == "UNKNOWN":
            unknown_sources.append("USD")
        elif momentum == "STRONG_USD":
            score -= 25
            factors.append("USD strengthening — bearish for gold")
        elif momentum == "WEAK_USD":
            score += 25
            factors.append("USD weakening — bullish for gold")

        if bonds.get("real_yields_rising") is None:
            unknown_sources.append("Bonds")
        elif bonds.get("real_yields_rising") is True:
            score -= 15
            factors.append("Real (10Y) yields rising — bearish for gold")
        elif bonds.get("real_yields_rising") is False:
            score += 10
            factors.append("Real (10Y) yields falling — mildly bullish for gold")

        risk_level = geo.get("risk_level")
        if risk_level == "UNKNOWN":
            unknown_sources.append("Geopolitics")
        elif risk_level == "HIGH":
            score += 30
            factors.append("High geopolitical risk — strong safe-haven demand")
        elif risk_level == "ELEVATED":
            score += 15
            factors.append("Elevated geopolitical risk — some safe-haven demand")

        fear_regime = fear.get("regime")
        if fear_regime == "UNKNOWN":
            unknown_sources.append("VIX")
        elif fear_regime == "ELEVATED":
            score += 15
            factors.append(f"VIX elevated ({fear.get('vix')}) — safe-haven demand")
        elif fear_regime == "CALM":
            score -= 5
            factors.append("VIX calm — reduced safe-haven demand")

        classifications = (sent or {}).get("classifications", [])
        bull_tags = sum(1 for c in classifications if "GOLD_BULLISH" in c.get("tags", []))
        bear_tags = sum(1 for c in classifications if "GOLD_BEARISH" in c.get("tags", []))
        risk_off_tags = sum(1 for c in classifications if "RISK_OFF" in c.get("tags", []))
        risk_on_tags = sum(1 for c in classifications if "RISK_ON" in c.get("tags", []))
        
        if (sent or {}).get("status") == "UNKNOWN" or (sent or {}).get("reason") == "MARKETAUX_API_KEY not configured":
            unknown_sources.append("Sentiment")
        else:
            if bull_tags > bear_tags:
                score += 10 * (bull_tags - bear_tags)
                factors.append(f"Real news sentiment skews gold-bullish ({bull_tags} vs {bear_tags} headlines)")
            elif bear_tags > bull_tags:
                score -= 10 * (bear_tags - bull_tags)
                factors.append(f"Real news sentiment skews gold-bearish ({bear_tags} vs {bull_tags} headlines)")
            if risk_off_tags > risk_on_tags:
                score += 5
                factors.append("Risk-off tone in recent headlines")

        cot_bias = (gold.get("comex_positioning") or {}).get("bias")
        if cot_bias == "UNKNOWN" or cot_bias == "NEUTRAL" and "error" in (gold.get("comex_positioning") or {}).get("reason", ""):
            unknown_sources.append("COT")
        elif cot_bias == "BULLISH":
            score += 15
            factors.append("Large speculators net-long and adding (real CFTC COT data)")
        elif cot_bias == "BEARISH":
            score -= 15
            factors.append("Large speculators net-short and adding (real CFTC COT data)")

        score = max(-100, min(100, score))
        
        status = "LIVE"
        if len(unknown_sources) > 0:
            status = "UNKNOWN"
            direction = "UNKNOWN"
            score = None  # Preserve uncertainty
            factors.append(f"CAUTION: Missing critical data ({', '.join(unknown_sources)})")
        else:
            if score >= 20:
                direction = "BULLISH"
            elif score <= -20:
                direction = "BEARISH"
            else:
                direction = "NEUTRAL"

        # Real price level this bot already computes — WeeklyBiasAgent's
        # actual BSL/SSL target, not invented here.
        target_price = None
        target_reason = None
        try:
            snapshot = load_memory("last_agent_snapshot", {})
            weekly = snapshot.get("weekly_bias", {})
            if weekly.get("target"):
                target_price = weekly["target"]
                target_reason = weekly.get("reason")
        except Exception:
            pass

        return {
            "direction": direction,
            "score": score,
            "confidence": 0 if score is None else min(100, abs(score)),
            "factors": factors,
            "target_price": target_price,
            "target_reason": target_reason,
            "time": datetime.now(timezone.utc).isoformat(),
        }

    # ── Master aggregator ──────────────────────────────────────────────
    def full_report(self, df_1h=None, df_5m=None) -> dict:
        calendar = self.economic_calendar()
        central_banks = self.central_bank_events()
        usd = self.usd_strength()
        bonds = self.bond_market()
        commodities = self.commodities()
        equities = self.equities()
        fear = self.market_fear()
        gold = self.gold_market()
        liquidity_data = self.liquidity(df_5m)
        vol = self.volatility(df_1h)
        geo = self.geopolitical_risk()
        sent = self.sentiment()
        breaking = self.breaking_news()

        decision = self.decide_action(calendar, geo, vol, fear)
        prediction = self.predict_market_direction(usd, bonds, geo, sent, fear, gold)
        feed = self.news_feed()
        summary = self.news_summary(prediction)

        now = datetime.now(timezone.utc).isoformat()
        
        # Phase 5: Data Freshness Contract Injection
        # Ensure every module has standard reliability/freshness metadata
        modules = {
            "economic_calendar": calendar, "central_banks": central_banks,
            "usd_strength": usd, "bond_market": bonds, "commodities": commodities,
            "equities": equities, "market_fear": fear, "gold_market": gold,
            "liquidity": liquidity_data, "volatility": vol,
            "geopolitical_risk": geo, "sentiment": sent, "breaking_news": breaking
        }
        
        for name, mod in modules.items():
            if isinstance(mod, dict):
                # If reason contains API KEY missing, set status to ERROR
                is_error = "MARKETAUX_API_KEY not configured" in str(mod.get("reason", "")) or "error" in str(mod).lower()
                is_unknown = mod.get("risk_level") == "UNKNOWN" or mod.get("momentum") == "UNKNOWN" or mod.get("regime") == "UNKNOWN"
                
                if "status" not in mod:
                    if is_error:
                        mod["status"] = "ERROR"
                    elif is_unknown:
                        mod["status"] = "UNKNOWN"
                    else:
                        mod["status"] = "LIVE" if name in ["economic_calendar", "volatility", "liquidity"] else "DELAYED (1H/Cached)"
                
                if "observed_at" not in mod:
                    mod["observed_at"] = now
                if "freshness" not in mod:
                    mod["freshness"] = "STALE" if is_unknown else "FRESH"
        
        report = {
            **modules,
            "trading_decision": decision, "market_direction_prediction": prediction,
            "news_feed": feed, "news_summary": summary,
            "time": now,
            "contract": "Phase 5 Complete"
        }
        try:
            save_memory("news_engine_report", report)
        except Exception:
            pass
        return report
