"""
Analysis pipeline for the advanced package — the single orchestrator.

This wires the stages together in the exact order the spec prescribes:

    market data  →  indicator snapshot  →  [chart vision]  →  Groq TRADE
    reasoning  →  deterministic scoring  →  journaling

It exists so the Flask routes stay thin and every failure mode is a typed,
JSON-safe result: `{"ok": ...}` always carries an `errors[]` list and keeps
any `partial` result produced before the failure. Nothing is swallowed.
"""
import logging

from . import journal
from .errors import AdvError, ConfigError, error_envelope
from .market import market_context
from .scoring import score_signal
from .snapshot import build_indicator_snapshot, _compact_for_prompt
from .trade_engine import analyze_signal

log = logging.getLogger("advanced.pipeline")


def run_analysis(*, vision_summary=None, user_note="", journal_signal=True):
    """Run a full Advanced Analyzing cycle.

    Returns a JSON-safe dict:
      {"ok": True, "signal": {...}, "score": {...}, "snapshot": {...},
       "warnings": [...], "vision": {...} | None, "journaled": bool,
       "signal_num": int | None}
    or, on failure:
      {"ok": False, "errors": [...], "partial": {...}}

    Never raises into the route — every failure becomes an error envelope.
    """
    partial = {}
    errors = []

    # 1. Market context (4h/1h non-negotiable; 1d/5m best-effort).
    try:
        frames, quote, warnings = market_context(include_5m=True)
        partial["market"] = {"frames": list(frames.keys()),
                             "quote": quote,
                             "warnings": warnings}
    except AdvError as e:
        return error_envelope(e,
                              partial={"stage": "market_data"})

    # 2. Deterministic indicator snapshot.
    try:
        snap = build_indicator_snapshot(frames, quote)
        snapshot_text = _compact_for_prompt(snap)
        partial["snapshot"] = {
            "live_price": snap["live_price"],
            "sources": snap["sources"],
            "structure_4h": (snap["structure"]["4h"] or {}).get("regime"),
            "structure_1h": (snap["structure"]["1h"] or {}).get("regime"),
            "session": snap["current_session"],
        }
    except AdvError as e:
        return error_envelope(e, partial={"stage": "snapshot", **partial})

    # 3. Groq TRADE reasoning (vision findings folded in as secondary input).
    try:
        signal = analyze_signal(snapshot_text, frames=frames, quote=quote,
                                vision_findings=vision_summary,
                                user_note=user_note)
    except AdvError as e:
        return error_envelope(e, partial={**partial, "stage": "trade_engine"})

    # 4. Deterministic scoring / "Setup Confidence".
    score_result = score_signal(signal, snap)
    signal["setup_confidence"] = score_result["setup_confidence"]
    signal["assessment"] = score_result["assessment"]
    partial["signal"] = signal
    partial["score"] = {"score": score_result["score"],
                        "label": score_result["label"],
                        "ok": score_result["ok"],
                        "checks": score_result["checks"]}

    # 5. Journaling (never crashes the pipeline; result flagged).
    signal_num, journaled = None, False
    if journal_signal:
        try:
            signal_num, journaled = journal.record_signal(signal)
        except Exception as e:  # journaling is best-effort but surfaced
            log.error("journaling failed: %s", e)
            errors.append({"code": "journal_error",
                           "message": "Signal produced but could not be saved.",
                           "details": {"error": str(e)}})

    out = {
        "ok": True,
        "signal": signal,
        "score": partial["score"],
        "snapshot": partial["snapshot"],
        "warnings": warnings or [],
        "vision": {"summary": vision_summary} if vision_summary else None,
        "journaled": journaled,
        "signal_num": signal_num,
    }
    if errors:
        out["errors"] = errors
    return out


def run_vision(image_bytes):
    """Chart-screenshot analysis (Gemini). Returns {"ok": True, ...} or an
    error envelope — used as a separate endpoint so the UI can offer vision
    without forcing a full TRADE cycle."""
    try:
        from .vision import analyze_chart
        return analyze_chart(image_bytes)
    except AdvError as e:
        return error_envelope(e)
    except Exception as e:
        return error_envelope(AdvError(str(e), code="vision_error"))
