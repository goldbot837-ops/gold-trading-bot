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
from .market import market_context, resolve_instrument, supported_instruments, \
    get_live_price
from .scoring import score_signal
from .snapshot import build_indicator_snapshot, _compact_for_prompt, \
    merge_chart_context
from .board import compute_board, board_for_prompt
from .board_levels import display_decimals
from .trade_engine import analyze_signal
from .validate_levels import validate_levels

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
#  Chart price → instrument inference
# ─────────────────────────────────────────────────────────────────────────────
# When the uploaded chart's instrument cannot be identified by vision, we infer
# it from the chart's visible price scale. Each supported instrument has a
# typical price range; a chart price that uniquely matches one range names that
# instrument. When ranges overlap (e.g. NIFTY ~24,000 and NAS100 ~20,000), we
# disambiguate by comparing the chart price to each candidate's LIVE market
# price — the closest match wins. This is "stronger evidence" resolution: we
# never silently fall back to the selected dropdown instrument when a chart is
# uploaded, because that would mix two markets into one signal.
_CHART_PRICE_RANGES = {
    "XAU/USD": (1800, 5500),
    "XAG/USD": (15, 60),
    "BTC/USD": (30000, 200000),
    "ETH/USD": (1500, 8000),
    "NIFTY": (18000, 32000),
    "US30": (30000, 60000),
    "US500": (4000, 8000),
    "NAS100": (12000, 30000),
    "SENSEX": (60000, 120000),
    "EUR/USD": (0.7, 1.5),
    "GBP/USD": (0.8, 1.7),
    "USD/JPY": (100, 200),
    "USD/INR": (60, 110),
}


def _infer_instrument_from_chart(chart_price):
    """Infer the chart's instrument from its visible price scale.

    Returns the canonical instrument key when the price uniquely matches one
    supported instrument's typical range, or the closest live-price match when
    multiple ranges overlap. Returns None only when no supported instrument's
    range plausibly contains the chart price — the caller must then BLOCK
    rather than fall back to the selected instrument.
    """
    if not chart_price or chart_price <= 0:
        return None

    candidates = [k for k, (lo, hi) in _CHART_PRICE_RANGES.items()
                  if lo <= chart_price <= hi]

    if len(candidates) == 0:
        return None

    # Confirm (or disambiguate) candidates against their live market price.
    # An intraday chart is typically within 1-2% of the live price.  For a
    # unique match the live price confirms the identification; for multiple
    # overlaps it picks the closest match.
    best_key, best_div = None, float('inf')
    for key in candidates:
        try:
            quote = get_live_price(key)
            live = quote.get("price", 0) if quote else 0
            if live > 0:
                div = abs(live - chart_price) / chart_price
                if div < best_div:
                    best_div = div
                    best_key = key
        except Exception:
            continue

    # Require the best match to be within 10% to avoid a false identification.
    # An intraday chart tracks its market within a few percent; anything
    # further is either a stale screenshot or a different market.  A looser
    # 15% threshold let SOL/USDT ~185 (not a supported instrument) slip
    # through as USD/JPY — real USD/JPY was ~158, only ~15% from 185.
    if best_key and best_div < 0.10:
        return best_key

    return None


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
        is analyzed and its instrument is not supported, the pipeline returns a
        clear error instead of mixing chart evidence from one market with live
        data from another.  When the chart is readable but its instrument
        cannot be identified at all, the chart context stays primary and the
        signal is computed from the chart's visible data (instrument flagged
        UNKNOWN / unconfirmed).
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
    # HARD ISOLATION: when the chart's instrument is NOT reliably identified
    # (UNKNOWN / unsupported / absent ticker) but the chart is readable, we try
    # to resolve it from the chart's visible price scale (`_infer_instrument_
    # _from_chart`). If the price uniquely names a supported instrument, that
    # instrument drives ALL market data. If the price cannot be matched, the
    # CHART stays the primary context (price/structure/levels all come from the
    # screenshot) and the selected dropdown instrument is used ONLY as market-
    # data fill (ATR/RSI/EMA/session clock) the chart cannot show — it is never
    # claimed as the chart's instrument, and the data-isolation guards below
    # still block a genuine cross-market mix (live price diverging >25% from
    # the chart price).
    detected_td = None
    chart_instrument_uncertain = False
    chart_instrument_unknown = False
    _supported = ", ".join(sorted(supported_instruments()))

    # Parse the chart context up front (structured vision data, else prose
    # fallback) so the fallback decision below can tell a readable chart from
    # an unreadable upload.
    chart_ctx = None
    if vision_summary:
        if isinstance(vision_chart_data, dict) and vision_chart_data.get("usable"):
            chart_ctx = vision_chart_data
        else:
            from .vision import parse_chart_context  # prose fallback
            chart_ctx = parse_chart_context(vision_summary)
    chart_readable = bool(chart_ctx and chart_ctx.get("usable"))

    # HARD ISOLATION: when a chart is uploaded but its context is unreadable
    # (no price, no timeframe, no structure extracted), the chart CANNOT be
    # the source of truth. Return a clear error instead of silently falling
    # back to live data for the selected instrument — that would mix two
    # markets into one signal.
    if vision_summary and not chart_readable:
        return error_envelope(
            AdvError(
                "The uploaded chart could not be analyzed — no readable "
                "price, timeframe, or structure was extracted. The chart "
                "must be the sole source of truth for the analysis; "
                "falling back to the selected instrument would produce a "
                "signal for the wrong market. Please upload a clearer "
                "chart that clearly shows its ticker, price scale, and "
                "candlestick pattern.",
                code="chart_unreadable",
                details={"selected": instrument,
                         "vision_instrument": vision_instrument}),
            partial={"stage": "chart_context"})

    if vision_instrument:
        try:
            detected_td = resolve_instrument(vision_instrument)["td"]
        except MarketDataError:
            # Vision detected a specific instrument label that isn't in the
            # supported registry (e.g. SOL/USDT, AAPL). Try to infer the
            # chart's actual supported instrument from its price scale —
            # never fall back to the selected instrument.
            if chart_readable:
                chart_price = (chart_ctx or {}).get("price")
                inferred = _infer_instrument_from_chart(chart_price)
                if inferred:
                    detected_td = resolve_instrument(inferred)["td"]
                    chart_instrument_uncertain = True
                    detected_label = vision_instrument
                else:
                    return error_envelope(
                        AdvError(
                            "Chart screenshot shows %s, which is not a "
                            "supported Advanced Analyzing instrument, and "
                            "the chart price could not be matched to a "
                            "supported instrument (%s). Supported "
                            "instruments: %s."
                            % (vision_instrument,
                               (str(chart_price) if chart_price
                                else "no readable price"), _supported),
                            code="unsupported_instrument",
                            details={"detected": vision_instrument,
                                     "chart_price": chart_price}),
                        partial={"stage": "instrument",
                                 "detected": vision_instrument,
                                 "selected": instrument})
            else:
                return error_envelope(
                    AdvError(
                        "Chart screenshot shows %s, which is not a supported "
                        "Advanced Analyzing instrument, and the chart has no "
                        "readable price context to analyze on its own. "
                        "Supported instruments: %s."
                        % (vision_instrument, _supported),
                        code="unsupported_instrument",
                        details={"detected": vision_instrument}),
                    partial={"stage": "instrument",
                             "detected": vision_instrument,
                             "selected": instrument})
    elif vision_summary:
        if chart_readable:
            # Chart is clearly analyzable but its ticker could not be read.
            # Infer the instrument from the chart's price scale — DO NOT
            # reject and DO NOT silently claim the selected instrument.
            chart_price = (chart_ctx or {}).get("price")
            inferred = _infer_instrument_from_chart(chart_price)
            if inferred:
                detected_td = resolve_instrument(inferred)["td"]
                chart_instrument_uncertain = True
                detected_label = None
            else:
                # Chart is readable (price/timeframe/structure) but the
                # instrument could not be matched to a supported market — e.g.
                # the chart is stale, or the live quote check that confirms a
                # candidate failed. Do NOT reject a readable chart. The chart
                # context stays PRIMARY and the signal is computed from the
                # chart's visible data; the selected instrument is used only
                # as market-data fill (ATR/RSI/EMA/session clock), never as
                # the chart's claimed instrument. The data-isolation guards
                # below still block any genuine cross-market mix.
                chart_instrument_unknown = True
                detected_label = None
        else:
            return error_envelope(
                AdvError(
                    "The uploaded chart's instrument could not be reliably "
                    "identified and no readable price/context could be "
                    "extracted from the chart, so no signal was generated. "
                    "Re-upload a sharper chart that clearly shows its "
                    "ticker/axis label and price scale, or remove the "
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

    # When the chart instrument was inferred (vision could not confirm it),
    # the board and signal must say so — the market is resolved from the
    # chart's price scale, not confirmed by the chart's ticker.
    if chart_instrument_uncertain:
        if detected_label:
            instrument_label = "%s (inferred — vision saw %s)" % (
                inst["label"], detected_label)
        else:
            instrument_label = "%s (inferred)" % inst["label"]
    elif chart_instrument_unknown:
        # Readable chart, but no supported instrument could be identified —
        # never present the selected instrument as if the chart confirmed it.
        instrument_label = "UNKNOWN (chart instrument unconfirmed)"

    # 1. Market context (4h/1h non-negotiable; 1d/5m best-effort).
    try:
        frames, quote, warnings = market_context(symbol=inst["td"])
        partial["market"] = {"frames": list(frames.keys()),
                             "quote": quote,
                             "warnings": warnings}
    except AdvError as e:
        return error_envelope(e,
                              partial={"stage": "market_data",
                                       "instrument": instrument_label})

    # 1b. Price-appropriate display precision. Low-priced instruments
    # (EUR/USD ~1.09, GBP/USD ~1.28) keep the 2-dp config default but need
    # more precision for key levels and ATR-scaled levels, otherwise every
    # level rounds onto the same price and the signal collapses. Derived from
    # the live price so it tracks the actual market, not a hard-coded value.
    try:
        _h1 = ((frames.get("1h") or {}).get("df") or (frames.get("4h") or {}).get("df"))
        _price_now = float(_h1["Close"].iloc[-1])
    except Exception:
        _price_now = (quote or {}).get("price") if isinstance(quote, dict) else (quote or 0.0)
    decimals = display_decimals(_price_now, decimals)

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
    chart_meta = None
    if chart_ctx and chart_ctx.get("usable"):
        merged_snap, chart_meta = merge_chart_context(snap, chart_ctx,
                                                      decimals=decimals)
        if chart_meta is not None:
            snap = merged_snap
            snapshot_text = _compact_for_prompt(snap)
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
    # An uncertain/unsupported chart instrument is never presented as a
    # confirmed market on the board — it is flagged so the UI can show the
    # signal is chart-driven, not confirmed to be the selected instrument.
    if board and (chart_instrument_uncertain or chart_instrument_unknown):
        board["instrument_confirmed"] = False
        board.setdefault("data_sources", {})["live_cross_check"] = (
            "from %s" % inst["label"])

    # ── Hard level sanity (data-isolation guard) ─────────────────────────────
    # When a chart is uploaded, the board must live in the SAME market as the
    # chart. Two independent guards block a mixed-market signal:
    #
    #  (a) chart-vs-live divergence: the resolved instrument's live price must
    #      be close to the chart price. If they diverge by more than 25%, the
    #      resolved instrument is NOT the chart's market — its ATR/RSI/EMA
    #      would be wrong-market data even though the chart price is primary.
    #  (b) level price-scale: every board level (entry, SL, invalidation,
    #      TP1/2/3) must be within 50% of the chart price — otherwise two
    #      price scales were mixed into one board.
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

    # An inferred chart instrument is a material caveat: the analysis is
    # chart-driven and the market was resolved from the chart's price scale,
    # not confirmed by the chart's ticker — say so plainly.
    if chart_instrument_uncertain:
        warnings = list(warnings or [])
        warnings.append(
            "The uploaded chart's instrument was inferred from the chart's "
            "price scale (not confirmed by the chart's ticker). All market "
            "data and trade levels are from %s." % inst["label"])

    # Unknown chart instrument: the chart was readable but no supported
    # instrument could be confirmed — the signal is chart-driven, with the
    # selected instrument used only for market data that the chart cannot show.
    if chart_instrument_unknown:
        warnings = list(warnings or [])
        warnings.append(
            "The chart's instrument could not be confirmed (ticker not "
            "readable / price not matched to a supported market). The signal "
            "is built from the chart's visible data; market data is filled "
            "from %s as an unconfirmed cross-check." % inst["label"])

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
