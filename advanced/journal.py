"""
Journal & self-learning for the advanced package.

Every Advanced Analyzing signal is persisted with a sequential signal number,
and every resolved outcome (hit SL, hit TP, swept then reversed, WAIT proved
right/wrong) is recorded as a lesson with the *why*. The lesson store is fed
back into the Groq reasoning context so the engine learns from why predictions
failed — the memory design the product spec demands.

All DB calls go through database.py (shared Postgres). Failures are logged and
return None/[] — journaling must never crash the analysis pipeline, but the
missing write is still surfaced via the caller (never silent at the UI layer,
where the routes include a `journaled: false` flag).
"""
import logging

import database

log = logging.getLogger("advanced.journal")


def record_signal(signal, *, meta=None):
    """Persist a signal and return (signal_num, journaled). signal_num is None
    and journaled False when the write failed."""
    if not isinstance(signal, dict):
        return None, False
    try:
        payload = dict(signal)
        if meta:
            payload.setdefault("_meta", {}).update(meta)
        num = database.save_adv_signal(payload)
        return num, num is not None
    except Exception as e:
        log.error("record_signal failed: %s", e)
        return None, False


def recent_signals(limit=20):
    try:
        return database.get_adv_signals(limit=limit)
    except Exception as e:
        log.error("recent_signals failed: %s", e)
        return []


def stats(period="all"):
    """Period view of resolved Advanced Analyzing performance. Delegates to the
    shared DB helper so the route stays thin; win rate comes from resolved
    lessons only (hit_target/hit_sl), never Trade Quality."""
    try:
        return database.get_adv_stats(period=period)
    except Exception as e:
        log.error("stats failed: %s", e)
        return {"period": period, "signals": 0, "resolved": 0,
                "wins": 0, "losses": 0, "win_rate": None, "outcomes": {}}


def record_lesson(signal_num, outcome, notes, *, payload=None):
    """Record what happened to a signal and why. `outcome` is a stable slug
    (hit_sl / hit_target / swept_reversed / waited_out / no_resolution)."""
    try:
        database.save_adv_lesson(signal_num, outcome, notes or "", payload or {})
        return True
    except Exception as e:
        log.error("record_lesson failed: %s", e)
        return False


def lessons_context(limit=8):
    """Compact prose of recent lessons for the Groq prompt — so the engine
    reasons with its own track record, not in a vacuum."""
    try:
        rows = database.get_adv_lessons(limit=limit)
    except Exception as e:
        log.error("lessons_context failed: %s", e)
        return ""
    if not rows:
        return ""
    lines = ["Recent Advanced Analyzing lessons (learn from these):"]
    for r in rows:
        sig = r.get("signal_num")
        outcome = r.get("outcome") or "?"
        notes = (r.get("notes") or "").strip()
        line = f"- signal #{sig}: {outcome}"
        if notes:
            line += f" — {notes}"
        lines.append(line)
    return "\n".join(lines)


def resolve_signal(signal_num, outcome, notes=None):
    """Mark a past signal as resolved (user-driven outcome entry). Returns the
    lesson write result."""
    if notes is None:
        notes = f"User marked signal #{signal_num} as {outcome}."
    return record_lesson(signal_num, outcome, notes)
