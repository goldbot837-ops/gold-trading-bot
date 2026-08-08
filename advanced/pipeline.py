"""
Analysis pipeline for the advanced package — the single orchestrator.

This wires the stages together in the exact order the spec prescribes:

    market data  →  indicator snapshot  →  deterministic Signal Board  →
    [chart vision]  →  Groq TRADE reasoning  →  board merge (ground truth)
    →  deterministic scoring  →  journaling

It exists so the Flask routes stay thin and every failure mode is a typed,
JSON-safe result: `{"ok": ...}` always carries an `errors[]` list and keeps
any `partial` result produced before the failure. Nothing is swallowed.
"""
import logging
import uuid
from datetime import datetime, timezone

from . import journal
from .errors import AdvError, ConfigError, MarketDataError, error_envelope
from .market import market_context, resolve_instrument, supported_instruments
from .scoring import score_signal
from .snapshot import build_indicator_snapshot, _compact_for_prompt, \
    merge_chart_context
from .board import compute_board, board_for_prompt
from .trade_engine import analyze_signal

log = logging.getLogger("advanced.pipeline")


# ─────────────────────────────────────────────────────────────────────────────
#  Board-to-signal merge: enforce deterministic ground truth
# ─────────────────────────────────────────────────────────────────────────────

def _merge_board(signal, board):
    """Enforce the deterministic board as ground truth on the LLM signal.

    Board direction and levels are authoritative; the LLM supplies narrative
    (assessment, technical reasons, liquidity/psychology risk, conflicts). The
    merge guarantees no signal contradicts a live indicator.
    """
    if not board or not isinstance(board, dict):
        return signal

    verdict = board.get("verdict")
    direction = board.get("direction")
    entry_zone = board.get("entry_zone")

    # Board says TRADE and has structural levels → force all fields.
    if verdict == "TRADE" and direction and entry_zone:
        ez = entry_zone
        signal["verdict"] = "TRADE"
        signal["bias"] = "long" if direction == "buy" else "short"
        signal["entry_zone"] = {"low": ez["low"], "high": ez["high"]}
        signal["stop_loss"] = board["stop_loss"]
        signal["invalidation"] = board["invalidation"]
        signal["target_1"] = board["target_1"]
        signal["target_2"] = board["target_2"]
        signal["target_3"] = board["target_3"]
        signal["reward_risk"] = board["reward_risk"]
        signal["wait_reason"] = None

    # Board says TRADE but levels unavailable (e.g. no ATR) → align bias,
    # let the LLM's levels stand.
    elif verdict == "TRADE" and direction:
        signal["verdict"] = "TRADE"
        signal["bias"] = "long" if direction == "buy" else "short"
        signal["wait_reason"] = None

    # Board says WAIT → downgrade any directional LLM call, which would be
    # fabricated confluence (the code could not build a defensible signal).
    else:
        signal["verdict"] = "WAIT"
        signal["bias"] = "neutral"
        signal["entry_zone"] = None
        signal["stop_loss"] = None
        signal["invalidation"] = None
        signal["target_1"] = signal["target_2"] = signal["target_3"] = None
        signal["reward_risk"] = None
        signal["wait_reason"] = board.get("wait_reason") or (
            "Deterministic board shows no defensible direction — WAIT.")

    # Trade Quality is always authoritative from the board.
    sc = signal.setdefault("setup_confidence", {})
    sc["score"] = board.get("trade_quality", 0)
    sc["label"] = board.get("quality_label", "N/A")
    sc["note"] = ("Trade Quality — deterministic setup score computed from live "
                  "market data. It is NOT a win probability.")

    return signal


# ─────────────────────────────────────────────────────────────────────────────
#  Main pipeline
# ─────────────────────────────────────────────────────────────────────────────

def run_analysis(*, instrument="XAU/USD", vision_summary=None,
                 vision_instrument=None, vision_chart_data=None,
                 user_note="", journal_signal=True):
    """Run a full Advanced Analyzing cycle.

    Parameters
    ----------
    instrument : str
        Canonical instrument key (e.g. "XAU/USD", "BTC/USD"). Unknown keys
        raise immediately with the supported list.
    vision_summary : str | None
        Optional Gemini chart-analysis text (already computed by /adv/vision).
    vision_instrument : str | None
        The instrument the screenshot showed (if detected).  When a screenshot
        is analyzed but the detected instrument is unsupported or
        unidentified, the pipeline returns a clear error instead of silently
        falling back to the selected instrument — this prevents mixing chart
        evidence from one market with live data from another.
    vision_chart_data : dict | None
        Structured chart context parsed from the uploaded screenshot (from
        /adv/vision).  When present and usable it becomes the PRIMARY analysis
        snapshot: price, structure, key levels, zones, liquidity and session
        range all come FROM THE CHART.  Live data fills only what a chart
        cannot show (ATR/RSI/EMA, session clock) as a cross-check.  If absent
        but vision_summary is present, the chart context is parsed from the
        vision prose instead.
    user_note : str
        Optional analyst note from the user.

    Returns a JSON-safe dict:
      {"ok": True, "board": {...}, "signal": {...}, "score": {...},
       "snapshot": {...}, "warnings": [...], "vision": {...} | None,
       "analysis_id": str, "analyzed_at": str, "journaled": bool,
       "signal_num": int | None}
    or, on failure:
      {"ok": False, "errors": [...], "partial": {...}}
    """
    partial = {}
    errors = []

    # Unique run identity — proves each analysis is fresh and traceable (the
    # user asked to verify "unique analysis/run ID and correct instrument +
    # timestamp" on screenshot-driven signals).
    analysis_id = uuid.uuid4().hex[:12]
    analyzed_at = datetime.now(timezone.utc).isoformat()

    # ── Resolve instrument ──────────────────────────────────────────────────
    # A reliably detected chart instrument (from the uploaded screenshot) is
    # authoritative over the default/selected instrument. The pipeline must
    # analyze what the chart shows — the default XAU/USD selection must never
    # override a detected chart instrument, or market data from two different
    # instruments would be mixed into one signal.
    #
    # CRITICAL: when a screenshot is being analyzed (vision_summary or
    # vision_instrument present) but the chart instrument is unsupported or
    # unidentified, we MUST return a clear report instead of silently falling
    # back to the selected instrument. Mixing chart evidence from one market
    # with live data from another is exactly the bug we prevent here.
    detected_td = None
    _supported = ", ".join(sorted(supported_instruments()))
    if vision_instrument:
        try:
            detected_td = resolve_instrument(vision_instrument)["td"]
        except MarketDataError:
            # Vision detected a specific instrument label (e.g. BTC/USDT,
            # SENSEX) that isn't in the supported registry.  Do NOT fall back
            # to the selected instrument — that mixes chart evidence from one
            # market with live data from another.  Report clearly instead.
            return error_envelope(
                AdvError(
                    "Chart screenshot shows %s, which is not a supported "
                    "Advanced Analyzing instrument. No signal was generated "
                    "to avoid mixing %s chart evidence with %s data. "
                    "Supported instruments: %s."
                    % (vision_instrument, vision_instrument, instrument,
                       _supported),
                    code="unsupported_instrument",
                    details={"detected": vision_instrument}),
                partial={"stage": "instrument",
                         "detected": vision_instrument,
                         "selected": instrument})
    elif vision_summary:
        # A screenshot was analyzed but the chart's instrument could not be
        # reliably identified.  Do NOT silently fall back to the selected
        # instrument — the summary may contain chart evidence from a
        # completely different market.
        return error_envelope(
            AdvError(
                "The uploaded chart's instrument could not be reliably "
                "identified, so no signal was generated. Re-upload a chart "
                "that clearly shows its ticker/axis label, or remove the "
                "screenshot and run analysis on the selected instrument.",
                code="unidentified_chart_instrument",
                details={"selected": instrument}),
            partial={"stage": "instrument"})
    try:
        inst = resolve_instrument(detected_td or instrument)
    except MarketDataError as e:
        return error_envelope(e, partial={"stage": "instrument", "instrument": instrument})
    decimals = inst["decimals"]
    instrument_label = inst["label"]

    # 1. Market context (4h/1h non-negotiable; 1d/5m best-effort).
    try:
        frames, quote, warnings = market_context(include_5m=True,
                                                 symbol=inst["td"])
        partial["market"] = {"frames": list(frames.keys()),
                             "quote": quote,
                             "warnings": warnings}
    except AdvError as e:
        return error_envelope(e,
                              partial={"stage": "market_data",
                                       "instrument": instrument_label})

    # 2. Deterministic indicator snapshot.
    try:
        snap = build_indicator_snapshot(frames, quote, decimals=decimals)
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

    # 2b. Screenshot chart context is PRIMARY when a chart is uploaded.  The
    # deterministic snapshot above is live-data derived; when the user analyzed
    # a screenshot, the chart's visible values (price, structure, key levels,
    # zones, liquidity, session range) REPLACE the matching snapshot fields so
    # the board and signal are computed FROM THE CHART.  Live values the chart
    # cannot show (ATR/RSI/EMA, session clock) stay as a cross-check fill and
    # are never silently replaced.  chart_meta is None when no usable chart
    # context exists (button-only flow) or when the chart price was unusable.
    chart_ctx = None
    chart_meta = None
    if vision_summary:
        ctx = None
        if isinstance(vision_chart_data, dict) and vision_chart_data.get("usable"):
            ctx = vision_chart_data
        else:
            from .vision import parse_chart_context  # prose fallback
            ctx = parse_chart_context(vision_summary)
        if ctx and ctx.get("usable"):
            merged_snap, chart_meta = merge_chart_context(snap, ctx,
                                                          decimals=decimals)
            if chart_meta is not None:
                snap = merged_snap
                snapshot_text = _compact_for_prompt(snap)
                chart_ctx = ctx
                # Refresh the partial snapshot so a partial failure report
                # still shows the chart price as primary.
                partial["snapshot"] = {
                    "live_price": snap["live_price"],
                    "sources": snap["sources"],
                    "structure_4h": (snap["structure"]["4h"] or {}).get("regime"),
                    "structure_1h": (snap["structure"]["1h"] or {}).get("regime"),
                    "session": snap["current_session"],
                    "price_is_chart": True,
                }

    # 3. Deterministic Signal Board (PRIMARY result — always visible).
    try:
        board = compute_board(snap, instrument=instrument_label, quote=quote,
                              decimals=decimals, warnings=warnings or [])
        partial["board"] = board
    except Exception as e:
        log.error("board build failed: %s", e)
        board = None
        partial["board"] = None
        errors.append({"code": "board_error",
                       "message": "Signal Board could not be computed.",
                       "details": {"error": str(e)}})

    # When the chart is primary, mark the board's price source and attach the
    # chart context so the UI can show the signal was built FROM THE CHART.
    if board and chart_meta:
        board["chart_context"] = chart_meta
        board["price_status"] = {"label": "CHART",
                                 "detail": "from uploaded chart screenshot",
                                 "ok": True}
        board["data_sources"] = dict(board.get("data_sources") or {})
        board["data_sources"]["price"] = "from uploaded chart"

    # 4. Groq TRADE reasoning (vision findings folded in as secondary input).
    try:
        signal = analyze_signal(
            snapshot_text, frames=frames, quote=quote,
            vision_findings=vision_summary,
            user_note=user_note,
            instrument=instrument_label,
            board=board,
        )
    except AdvError as e:
        return error_envelope(e, partial={**partial, "stage": "trade_engine"})

    # 5. Merge: enforce deterministic board as ground truth on the LLM signal.
    signal = _merge_board(signal, board)
    # Stamp the canonical instrument on the signal so history / journaling can
    # show it per-row (multi-instrument dashboard).
    signal["instrument"] = instrument_label
    # Stamp run identity on the signal too — it persists into the journal's
    # JSON payload so every stored row links back to its run.
    signal["analysis_id"] = analysis_id
    signal["analyzed_at"] = analyzed_at

    # 6. Deterministic scoring / "Setup Confidence" (independent checks).
    score_result = score_signal(signal, snap)
    # Board trade_quality wins on setup_confidence (primary display field);
    # score_result.checks remain as an independent validation view.
    if board:
        sc = signal.setdefault("setup_confidence", {})
        sc["score"] = board["trade_quality"]
        sc["label"] = board["quality_label"]
        sc["note"] = ("Trade Quality — deterministic setup score computed from "
                      "live market data. It is NOT a win probability.")
    else:
        signal["setup_confidence"] = score_result["setup_confidence"]
    signal["assessment"] = score_result["assessment"]
    partial["signal"] = signal
    partial["score"] = {"score": score_result["score"],
                        "label": score_result["label"],
                        "ok": score_result["ok"],
                        "checks": score_result["checks"]}

    # ── Final consistency check (chart / analysis / live-data / signal) ─────
    # Every instrument label that reaches the user must belong to the same
    # market. If any of them diverge, fail loudly instead of rendering a board
    # built from mixed instruments.
    if detected_td and detected_td != inst["td"]:
        return error_envelope(AdvError(
            "Instrument mismatch: chart instrument %s diverged from the "
            "analysis instrument %s." % (detected_td, inst["td"]),
            code="instrument_mismatch"), partial=partial)
    for _field, _value in (("Signal Board", board.get("instrument") if board else None),
                           ("signal", signal.get("instrument"))):
        if _value and _value != instrument_label:
            return error_envelope(AdvError(
                "Instrument mismatch: the %s instrument %r differs from the "
                "analysis instrument %r." % (_field, _value, instrument_label),
                code="instrument_mismatch"), partial=partial)

    # 7. Journaling (never crashes the pipeline; result flagged).
    signal_num, journaled = None, False
    if journal_signal:
        try:
            signal_num, journaled = journal.record_signal(signal)
        except Exception as e:  # journaling is best-effort but surfaced
            log.error("journaling failed: %s", e)
            errors.append({"code": "journal_error",
                           "message": "Signal produced but could not be saved.",
                           "details": {"error": str(e)}})

    # Surface chart-vs-live divergence as a visible warning so the user knows
    # the signal was built from the uploaded chart, not the live feed.
    if chart_meta and chart_meta.get("divergence_pct") is not None:
        warnings = list(warnings or [])
        warnings.append(
            "Chart price %s differs from the live %s price by %.3f%% — "
            "this signal was built from the uploaded chart."
            % (chart_meta["chart_price"], instrument_label,
               chart_meta["divergence_pct"]))

    out = {
        "ok": True,
        "board": board,
        "signal": signal,
        "score": partial["score"],
        "snapshot": partial["snapshot"],
        "warnings": warnings or [],
        "vision": {"summary": vision_summary, "chart_data": chart_ctx}
                 if vision_summary else None,
        "analysis_id": analysis_id,
        "analyzed_at": analyzed_at,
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
