"""
Deterministic board-merge + chart-isolation guards for the advanced pipeline.

Extracted from the pipeline orchestrator (Phase 4 refactor) so the board's
ground-truth enforcement over LLM signals and the chart-vs-market isolation
checks are independently testable. Every function here is pure: dicts in,
JSON-safe dict / None out. No I/O and no monkeypatch-sensitive imports — the
pipeline keeps the ``analyze_signal`` / ``get_live_price`` module references
that the chart-isolation tests patch.
"""
from .errors import AdvError, error_envelope
from .validate_levels import validate_levels
from .board_levels import display_decimals


# ─────────────────────────────────────────────────────────────────────────────
#  Board-to-signal merge: enforce deterministic ground truth
# ─────────────────────────────────────────────────────────────────────────────

def merge_board(signal, board):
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
    # let the LLM's levels stand — but only after they survive the validation
    # layer. The board could not build structural levels, so the LLM levels are
    # the only levels available; sanitize or drop them rather than letting a
    # hallucinated price, a crossed stop, or an off-market target reach the
    # signal. Without an entry zone there is nothing to validate (no-op).
    elif verdict == "TRADE" and direction:
        signal["verdict"] = "TRADE"
        signal["bias"] = "long" if direction == "buy" else "short"
        signal["wait_reason"] = None

        _ez = signal.get("entry_zone")
        _lp = board.get("live_price")
        if (_ez and _ez.get("low") is not None and _ez.get("high") is not None
                and _lp):
            _side = "buy" if direction == "buy" else "sell"
            _llm_levels = {
                "entry_zone": {"low": _ez["low"], "high": _ez["high"]},
                "entry_kind": "market",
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
            else:
                # Irrecoverably bad levels (price-scale hallucination, ...) —
                # the board's structural path already failed, and these are the
                # only remaining levels. Without actionable levels a TRADE is
                # not usable, so downgrade to WAIT and say why.
                signal["verdict"] = "WAIT"
                signal["bias"] = "neutral"
                signal["entry_zone"] = None
                signal["stop_loss"] = None
                signal["invalidation"] = None
                signal["target_1"] = signal["target_2"] = signal["target_3"] = None
                signal["reward_risk"] = None
                signal["wait_reason"] = (
                    "Levels rejected by validation layer: " +
                    "; ".join(_issues) if _issues else
                    "Levels rejected by validation layer.")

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
