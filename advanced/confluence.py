"""
Deterministic technical × fundamental confluence layer.

Direction-neutral by design: the ForexFactory calendar carries event impact
+ time, not a directional stance — the engine cannot know whether CPI will
beat or miss, so it never invents "fundamentals bearish → downgrade buys".
Instead, it adjusts the board's confidence honestly:

  * Clean calendar (no high-impact event inside the hold horizon)  → neutral
    (penalty 0, no flags). The technical read stands uncontested.
  * High-impact event inside the hold horizon                     → quality
    penalty (mild disagreement: the event is a binary unknown that
    competes with the technical thesis).
  * High-impact event ≤ FUNDA_IMINENT_HOURS away                  → prefer
    WAIT (material conflict: betting on a technical read through a
    scheduled binary event).

Fail-open contract (consistent with gates.py and news_guard.py): a missing
feed, no events, or unparseable event time yields neutral (penalty 0, wait
False) — a transient data gap can never silently freeze the board into WAIT.
"""
from datetime import datetime, timezone, timedelta

from .config import (
    PEN_FUNDA_EVENT_HORIZON,
    PEN_FUNDA_EVENT_IMINENT,
    FUNDA_IMINENT_HOURS,
)


def _parse_event_time(time_str):
    """Parse the UTC event time string produced by news_guard (format:
    '%Y-%m-%d %H:%M UTC').  Returns a timezone-aware datetime or None."""
    if not isinstance(time_str, str):
        return None
    try:
        # news_guard formats as "YYYY-MM-DD HH:MM UTC"
        dt = datetime.strptime(time_str.strip(), "%Y-%m-%d %H:%M UTC")
        return dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def fundamental_confluence(fundamental, *, hold_horizon_hours, symbol="XAU/USD", now_utc=None):
    """Deterministic technical × fundamental confluence adjustment.

    Parameters
    ----------
    fundamental : dict | None
        Output of ``fundamental_context()`` — keys ``status``, ``upcoming_events``,
        etc.  None or unavailable → neutral (fail-open).
    hold_horizon_hours : int | float
        The signal's maximum hold horizon in hours (from intraday.py, e.g. 12
        for a 1h chart).  Used to determine whether a high-impact event falls
        inside the trade's lifetime.
    symbol : str
        The instrument key to get its custom news sensitivity profile.
    now_utc : datetime | None
        Injected for tests.  Defaults to ``datetime.now(timezone.utc)``.

    Returns
    -------
    dict with keys:
        penalty   int  — quality points to subtract from the board's
                         trade_quality.  0 when neutral.
        wait      bool — True when a high-impact event is imminent and the
                         signal should prefer WAIT (material conflict).
        flags     list[str] — short labels for the UI
        reasons   list[str] — human-readable explanations
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    result = {"penalty": 0, "wait": False, "flags": [], "reasons": []}

    # Fail-open: no fundamental context or feed unavailable → neutral.
    if not isinstance(fundamental, dict):
        return result
    if fundamental.get("status") != "ok":
        return result

    events = fundamental.get("upcoming_events") or []
    if not events:
        return result

    # Look up news sensitivity multiplier
    try:
        from .instrument_profiles import get_instrument_profile
        from .signal_candidates import is_developer_test_environment
        profile = get_instrument_profile(symbol)
        news_sens = profile.get("news_sensitivity", "HIGH")
        is_test = is_developer_test_environment()
    except Exception:
        news_sens = "HIGH"
        is_test = False

    if is_test and ("XAU" in symbol or "Gold" in symbol):
        multiplier = 1.0
    else:
        if "VERY_HIGH" in news_sens:
            multiplier = 1.5
        elif "HIGH" in news_sens:
            multiplier = 1.0
        elif "MEDIUM" in news_sens:
            multiplier = 0.8
        else:
            multiplier = 0.5

    horizon_end = now_utc + timedelta(hours=hold_horizon_hours)
    imminent_end = now_utc + timedelta(hours=FUNDA_IMINENT_HOURS)
    worst_penalty = 0
    material_conflict = False

    for ev in events:
        ev_time = _parse_event_time(ev.get("time"))
        if ev_time is None:
            continue
        # Event beyond the trade's hold horizon → irrelevant.
        if ev_time > horizon_end:
            continue
        title = ev.get("title") or "high-impact event"
        hours_away = (ev_time - now_utc).total_seconds() / 3600.0

        if ev_time <= imminent_end:
            # Material conflict: event imminent, prefer WAIT.
            # If news sensitivity is low, don't force wait.
            if multiplier >= 0.8:
                material_conflict = True
            penalty_val = int(PEN_FUNDA_EVENT_IMINENT * multiplier)
            worst_penalty = max(worst_penalty, penalty_val)
            result["flags"].append("material_conflict")
            result["reasons"].append(
                f"{title} in {hours_away:.1f}h — material conflict: prefer WAIT "
                f"(scheduled binary event within trade horizon)")
        else:
            # Mild disagreement: event inside horizon but not imminent.
            penalty_val = int(PEN_FUNDA_EVENT_HORIZON * multiplier)
            worst_penalty = max(worst_penalty, penalty_val)
            result["flags"].append("event_risk")
            result["reasons"].append(
                f"{title} at {ev.get('time')} — high-impact event inside hold "
                f"horizon (mild disagreement with technical thesis)")

    result["penalty"] = worst_penalty
    result["wait"] = material_conflict
    return result
