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

from . import journal
from .errors import AdvError, ConfigError, MarketDataError, error_envelope
from .market import market_context, resolve_instrument, supported_instruments
from .scoring import score_signal
from .snapshot import build_indicator_snapshot, _compact_for_prompt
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
                 vision_instrument=None, user_note="", journal_signal=True):
    """Run a full Advanced Analyzing cycle.

    Parameters
    ----------
    instrument : str
        Canonical instrument key (e.g. "XAU/USD", "BTC/USD"). Unknown keys
        raise immediately with the supported list.
    vision_summary : str | None
        Optional Gemini chart-analysis text (already computed by /adv/vision).
    vision_instrument : str | None
        The instrument the screenshot showed (if detected), for cross-check.
    user_note : str
        Optional analyst note from the user.

    Returns a JSON-safe dict:
      {"ok": True, "board": {...}, "signal": {...}, "score": {...},
       "snapshot": {...}, "warnings": [...], "vision": {...} | None,
       "journaled": bool, "signal_num": int | None}
    or, on failure:
      {"ok": False, "errors": [...], "partial": {...}}
    """
    partial = {}
    errors = []

    # ── Resolve instrument ──────────────────────────────────────────────────
    try:
        inst = resolve_instrument(instrument)
    except MarketDataError as e:
        return error_envelope(e, partial={"stage": "instrument", "instrument": instrument})
    decimals = inst["decimals"]
    instrument_label = inst["label"]

    # ── Cross-check screenshot vs selected instrument ───────────────────────
    if vision_instrument and vision_instrument != inst["td"]:
        warnings_cross = (
            f"Chart screenshot shows {vision_instrument} but analysis ran on "
            f"{instrument_label} — instruments do not match. Live market data "
            f"is for {instrument_label}, not the charted instrument."
        )
    else:
        warnings_cross = None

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

    # Prepend the cross-check warning to the board's warnings list if set.
    if warnings_cross and board:
        board.setdefault("warnings", []).insert(0, warnings_cross)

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

    out = {
        "ok": True,
        "board": board,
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
