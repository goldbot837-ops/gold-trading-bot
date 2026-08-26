"""
Brain-primary merge + chart-isolation guards for the advanced pipeline.

The Brain (LLM) produces the primary signal through independent reasoning.
The deterministic board serves as validation evidence — it may agree or
disagree, but the Brain's output is authoritative. Structural safety guards
(chart_divergence_guard, level_scale_guard) remain as hard blockers.
"""
import logging as _logging
from .errors import AdvError, error_envelope
from .validate_levels import validate_levels
from .board_levels import display_decimals

_log = _logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
#  Brain-primary merge: Brain is ground truth, board is validation
# ─────────────────────────────────────────────────────────────────────────────

def merge_board(signal, board):
    """Brain-primary merge. Brain output is ground truth; board is validation.

    - If Brain and Board AGREE → confidence boost, log agreement
    - If Brain and Board DISAGREE → Brain wins, log divergence
    - Fundamental conflict (confluence.wait) penalises quality, never
      forces WAIT — signal stays directional with a quality_warning.
    - Structural level validation: invalid Brain levels null the levels
      and apply a heavy quality penalty (direction preserved).
    - Board trade_quality is informational only (logged, not forced onto signal)
    - Structural safety guards remain as hard blockers
    """
    if not board or not isinstance(board, dict):
        return signal

    trace = signal.setdefault("_trace", {})
    brain_verdict = signal.get("verdict")
    brain_bias = signal.get("bias")

    board_verdict = board.get("verdict")
    board_direction = board.get("direction")
    board_entry_zone = board.get("entry_zone")

    # ── Board agreement / disagreement logging ──
    board_agrees = _check_board_agreement(signal, board)
    if board_agrees:
        trace["board_divergence"] = "AGREE"
        _log.info("Brain-Board AGREE on %s %s", brain_verdict, brain_bias)
    else:
        trace["board_divergence"] = "DISAGREE"
        _log.warning("Brain-Board DISAGREE: Brain=%s %s, Board=%s %s",
                     brain_verdict, brain_bias, board_verdict, board_direction)

    # ── Align signal directional fields to Brain bias authority ──
    # The board computes directional_confidence, direction_state, and direction from evidence voting.
    # If the Brain verdict is TRADE, its directional bias (long/short) is authoritative.
    # Ensure the signal's direction_state and direction reflect the Brain's bias.
    if brain_verdict == "TRADE" and brain_bias in ("long", "short"):
        if brain_bias == "long":
            signal["direction_state"] = "BUY"
            signal["direction"] = "bullish"
        else:
            signal["direction_state"] = "SELL"
            signal["direction"] = "bearish"
        trace["direction_aligned_to_bias"] = brain_bias

    # Propagate other missing or non-conflicting fields from board
    for _field in ("directional_confidence", "direction_state", "direction"):
        if _field not in signal or signal.get(_field) is None:
            _val = board.get(_field)
            if _val is not None:
                signal[_field] = _val
                trace[f"board_{_field}"] = _val


    # ── Brain is TRADE → validate Brain's levels, use as primary ──
    if brain_verdict == "TRADE":
        # Fundamental conflict (e.g. imminent NFP) penalises quality, never
        # forces WAIT — the signal stays directional with a quality warning.
        confluence = board.get("confluence") or {}
        if not isinstance(confluence, dict):
            confluence = {}
        if confluence.get("wait") or confluence.get("penalty", 0) > 0:
            _penalty = confluence.get("penalty", 15)
            trace["confluence_penalty"] = _penalty
            _log.info("Board confluence penalty %d applied to quality", _penalty)
            sc = signal.setdefault("setup_confidence", {})
            cur = sc.get("score", 50)
            sc["score"] = max(0, cur - _penalty)
            sc["label"] = "Weak" if sc["score"] < 50 else sc.get("label", "Moderate")
            _reasons = confluence.get("reasons") or []
            signal["quality_warning"] = (
                "Fundamental conflict: " + "; ".join(_reasons)
                if _reasons else "Fundamental conflict — reduced quality")

        # If Board also says TRADE, optionally boost confidence (informational)
        if board_verdict == "TRADE" and board_direction:
            sc = signal.setdefault("setup_confidence", {})
            _board_quality = board.get("trade_quality", 0)
            if _board_quality > 0:
                # Informational: board agrees this is a quality setup
                trace["board_trade_quality"] = _board_quality
                _log.info("Board agrees TRADE (quality=%d), Brain confidence=%s",
                          _board_quality, sc.get("score", "?"))

        # Validate Brain's levels against structural safety
        _lp = board.get("live_price")
        _ez = signal.get("entry_zone")
        if (_ez and _ez.get("low") is not None and _ez.get("high") is not None
                and _lp):
            _side = "buy" if brain_bias == "long" else "sell"
            _llm_levels = {
                "entry_zone": {"low": _ez["low"], "high": _ez["high"]},
                "entry_kind": signal.get("entry_kind", "market"),
                "entry_note": "",
                "stop_loss": signal.get("stop_loss"),
                "invalidation": signal.get("invalidation"),
                "target_1": signal.get("target_1"),
                "target_2": signal.get("target_2"),
                "target_3": signal.get("target_3"),
                "reward_risk": signal.get("reward_risk"),
            }
            _dec = display_decimals(_lp, 2)
            _fixed, _issues = validate_levels(
                _llm_levels, side=_side, price=_lp,
                atr=board.get("atr"), decimals=_dec,
                tf=board.get("chart_timeframe"))
            if _fixed:
                _fz = _fixed.get("entry_zone") or {}
                signal["entry_zone"] = _fz or None
                signal["stop_loss"] = _fixed.get("stop_loss")
                signal["invalidation"] = _fixed.get("invalidation")
                signal["target_1"] = _fixed.get("target_1")
                signal["target_2"] = _fixed.get("target_2")
                signal["target_3"] = _fixed.get("target_3")
                signal["reward_risk"] = _fixed.get("reward_risk")
                trace["levels_validated"] = True
            else:
                # Brain's levels are structurally invalid → heavy quality
                # penalty; direction stays intact so the user still sees
                # the best available LONG/SHORT opportunity.
                signal["entry_zone"] = None
                signal["stop_loss"] = None
                signal["invalidation"] = None
                signal["target_1"] = signal["target_2"] = signal["target_3"] = None
                signal["reward_risk"] = None
                _issue_text = "; ".join(_issues) if _issues else "validation failure"
                signal["quality_warning"] = (
                    "Brain levels rejected by validation: " + _issue_text)
                sc = signal.setdefault("setup_confidence", {})
                sc["score"] = max(0, sc.get("score", 50) - 35)
                sc["label"] = "Weak" if sc["score"] < 50 else sc.get("label", "Moderate")
                trace["levels_validated"] = False
                trace["levels_rejection"] = _issues
                _log.warning("Brain TRADE levels rejected: %s", _issues)

        return signal

    # ── Brain returned something unexpected → leave as-is (safety catches it) ──
    return signal


def _check_board_agreement(signal, board):
    """Check if Brain's directional bias agrees with the board's direction.

    Returns True if they agree, False if they disagree.
    Neutral/None directions are treated as agreeing (non-directional).
    """
    brain_bias = signal.get("bias")
    board_direction = board.get("direction")

    if not board_direction or board_direction == "neutral":
        return True
    if not brain_bias or brain_bias == "neutral":
        return True

    # long ↔ buy, short ↔ sell
    board_long = board_direction == "buy"
    brain_long = brain_bias == "long"
    return board_long == brain_long


# ─────────────────────────────────────────────────────────────────────────────
#  Chart-vs-market isolation guards
# ─────────────────────────────────────────────────────────────────────────────
# When a chart is uploaded, the board must live in the SAME market as the
# chart. Two independent guards block a mixed-market signal:
#
#  (a) chart-vs-live divergence: the resolved instrument's live price must be
#      close to the chart price. If they diverge by more than 25%, the resolved
#      instrument is NOT the chart's market — its ATR/RSI/EMA would be wrong-
#      market data even though the chart price is primary.
#  (b) level price-scale: every board level (entry, SL, invalidation, TP1/2/3)
#      must be within 50% of the chart price — otherwise two price scales were
#      mixed into one board.

def chart_divergence_guard(board, chart_meta, instrument_label, partial):
    """Guard (a): chart price vs the resolved instrument's live price. Returns
    an error envelope when they diverge >25%, else None."""
    if board and chart_meta and chart_meta.get("divergence_pct") is not None:
        if chart_meta["divergence_pct"] > 25.0:
            return error_envelope(
                AdvError(
                    "Data-isolation guard: the chart price (%s) diverges from "
                    "the %s live price by %.1f%% — the chart and the market "
                    "data used are different instruments. Signal blocked."
                    % (chart_meta["chart_price"], instrument_label,
                       chart_meta["divergence_pct"]),
                    code="instrument_mismatch"),
                partial=partial)
    return None


def level_scale_guard(board, chart_ctx, partial):
    """Guard (b): every board level must sit on the chart's price axis. Returns
    an error envelope when any level is >50% from the chart price, else None."""
    if board and chart_ctx and chart_ctx.get("usable") and chart_ctx.get("price"):
        _cp = chart_ctx["price"]
        if _cp > 0:
            _level_fields = [
                ("entry_low", (board.get("entry_zone") or {}).get("low")),
                ("entry_high", (board.get("entry_zone") or {}).get("high")),
                ("stop_loss", board.get("stop_loss")),
                ("invalidation", board.get("invalidation")),
                ("target_1", board.get("target_1")),
                ("target_2", board.get("target_2")),
                ("target_3", board.get("target_3")),
            ]
            for _fname, _fval in _level_fields:
                if _fval is not None and abs(_fval - _cp) / _cp > 0.5:
                    return error_envelope(
                        AdvError(
                            "Data-isolation guard: board %s (%s) is more than "
                            "50%% away from the chart price (%s) — the board "
                            "was built from a different market than the chart. "
                            "Signal blocked."
                            % (_fname, _fval, _cp),
                            code="level_mismatch"),
                        partial=partial)
    return None
