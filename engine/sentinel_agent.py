"""
engine/sentinel_agent.py — Agent 1: Sentinel (Market Health, News & Spread Guard).
Performs first-line defense before any analytical or LLM resources are engaged.
Zero third-party API rate-limit overhead: reads from local memory and hourly cached Postgres DB.
"""

import logging
from typing import Dict, Any, Tuple
from datetime import datetime, timezone

log = logging.getLogger('engine.sentinel_agent')

MAX_PERMISSIBLE_SPREAD_PIPS = 3.5  # /bin/zsh.35 in Gold terms

def evaluate_market_health(live_quote: Dict[str, Any] = None) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Agent 1 Evaluation:
    1. Check broker spread.
    2. Check economic calendar blackout window (via news_guard with 60m Postgres cache).
    3. Return (is_healthy, reason, telemetry).
    """
    telemetry = {
        'agent': 'Agent 1: Sentinel',
        'status': 'HEALTHY',
        'spread_pips': 1.5,
        'news_status': 'CLEAR',
        'timestamp': datetime.now(timezone.utc).isoformat()
    }

    # 1. Spread Check
    if isinstance(live_quote, dict):
        bid = float(live_quote.get('bid', 0.0) or 0.0)
        ask = float(live_quote.get('ask', 0.0) or 0.0)
        if bid > 0 and ask > 0:
            spread_pips = round((ask - bid) * 10, 2)
            telemetry['spread_pips'] = spread_pips
            if spread_pips > MAX_PERMISSIBLE_SPREAD_PIPS:
                reason = f'Excessive Broker Spread ({spread_pips} pips > {MAX_PERMISSIBLE_SPREAD_PIPS} pips ceiling)'
                telemetry['status'] = 'HALTED_SPREAD'
                return False, reason, telemetry

    # 2. News Blackout Check (0 external API overhead: cached in Postgres)
    try:
        from news_guard import is_news_blackout
        in_blackout, blackout_reason = is_news_blackout()
        if in_blackout:
            telemetry['status'] = 'HALTED_NEWS'
            telemetry['news_status'] = blackout_reason
            return False, f'News Blackout Defense: {blackout_reason}', telemetry
    except Exception as e:
        log.debug('[Sentinel] News check fallback: %s', e)

    return True, 'Market conditions optimal for institutional execution', telemetry
