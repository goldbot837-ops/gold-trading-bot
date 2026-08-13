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


# Lessons are learned from failures more than wins, so ordering is by outcome,
# not recency alone: losses surface first, wins last. Recent lessons still win
# ties (Python sort is stable; get_adv_lessons returns newest-first).
_OUTCOME_PRIORITY = {"hit_sl": 0, "swept_reversed": 1, "hit_target": 3,
                     "waited_out": 4, "no_resolution": 5}


def lessons_context(limit=8):
    """Compact prose of recent lessons for the LLM prompt — outcome-biased so
    the engine reasons with its failures in the foreground. Returns the last
    ``limit`` lessons, failures first (hit_sl/swept_reversed marked ⚠️)."""
    try:
        rows = database.get_adv_lessons(limit=limit * 2)  # fetch more to sort
    except Exception as e:
        log.error("lessons_context failed: %s", e)
        return ""
    if not rows:
        return ""
    rows.sort(key=lambda r: _OUTCOME_PRIORITY.get(r.get("outcome", ""), 2))
    rows = rows[:limit]
    lines = ["Recent Advanced Analyzing lessons (learn especially from failures):"]
    for r in rows:
        sig = r.get("signal_num")
        outcome = r.get("outcome") or "?"
        notes = (r.get("notes") or "").strip()
        marker = "⚠️" if outcome in ("hit_sl", "swept_reversed") else "✓"
        line = f"- {marker} signal #{sig}: {outcome}"
        if notes:
            line += f" — {notes}"
        lines.append(line)
    return "\n".join(lines)


def record_post_mortem(signal_num: int, trade_record: dict) -> bool:
    """Generate a structured post-trade post-mortem and persist to adv_lessons."""
    try:
        pnl = float(trade_record.get("pnl") or 0.0)
        close_reason = str(trade_record.get("close_reason") or "closed")

        if "tp" in close_reason.lower() or pnl > 0:
            outcome = "hit_target"
            notes = f"Trade closed with profit (+${pnl:.2f}) via {close_reason}"
        elif "sl" in close_reason.lower() or pnl < 0:
            outcome = "hit_sl"
            notes = f"Trade closed with loss (-${abs(pnl):.2f}) via {close_reason}"
        else:
            outcome = "no_resolution"
            notes = f"Trade closed neutral (${pnl:.2f}) via {close_reason}"

        payload = {
            "pnl": pnl,
            "close_reason": close_reason,
            "duration_hrs": trade_record.get("duration_hrs"),
            "open_price": trade_record.get("open_price"),
            "close_price": trade_record.get("close_price"),
            "trade_id": trade_record.get("trade_id")
        }

        return record_lesson(signal_num=signal_num, outcome=outcome, notes=notes, payload=payload)
    except Exception as e:
        log.error("record_post_mortem failed: %s", e)
        return False



def archive_old_signals(days=90):
    """Move signals older than ``days`` (and their lessons) into the archive
    tables so adv_signals stays lean for the dashboard. Returns the number of
    signals archived, or 0 on failure (never crashes the route)."""
    try:
        return database.archive_adv_signals(days=days)
    except Exception as e:
        log.error("archive_old_signals failed: %s", e)
        return 0


def pattern_analysis():
    """Compact prose of resolved-outcome patterns for the knowledge base —
    which bias, session, and quality band underperform. Renders the worst
    performers first; returns "" when nothing is resolved yet."""
    try:
        data = database.get_adv_pattern_analysis()
    except Exception as e:
        log.error("pattern_analysis failed: %s", e)
        return ""
    total = data.get("total") or {}
    if not total.get("resolved"):
        return ""
    lines = [f"Pattern analysis of {total['resolved']} resolved signals "
             f"(win rate {total.get('win_rate') or 0}%):"]
    for title, groups in (("by_bias", "bias"), ("by_session", "session"),
                          ("by_quality_band", "quality band")):
        for name, bucket in sorted(
                (data.get(title) or {}).items(),
                key=lambda kv: _group_win_rate(kv[1])[0] or 0):
            win, decided = _group_win_rate(bucket)
            if not decided:
                continue
            flag = " ⚠️ underperforming" if win is not None and win < 50 else ""
            lines.append(f"- {name} ({bucket.get('resolved')} resolved, "
                         f"win {win}%){flag}")
    return "\n".join(lines)


def _group_win_rate(bucket):
    """(win_rate, decided) for one outcome bucket — None rate when undecided."""
    wins = int(bucket.get("hit_target", 0))
    losses = int(bucket.get("hit_sl", 0))
    decided = wins + losses
    return (round(100.0 * wins / decided, 1) if decided else None, decided)


def resolve_signal(signal_num, outcome, notes=None):
    """Mark a past signal as resolved (user-driven outcome entry). Returns the
    lesson write result."""
    if notes is None:
        notes = f"User marked signal #{signal_num} as {outcome}."
    return record_lesson(signal_num, outcome, notes)
