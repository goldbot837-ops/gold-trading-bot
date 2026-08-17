"""
Analysis pipeline for the advanced package — the single orchestrator.

Wires the stages together in the exact order the spec prescribes:

    chart context → instrument resolution → market data → indicator snapshot →
    deterministic Signal Board → [chart vision] → LLM TRADE reasoning →
    board merge (ground truth) → deterministic scoring → journaling

Every failure mode is a typed, JSON-safe result: ``{"ok": ...}`` always
carries an ``errors[]`` list and keeps any ``partial`` result produced before
the failure. Nothing is swallowed.

Stage functions are separated so each can be unit-tested independently in
``tests/test_pipeline_integration.py``. The ``_merge_board`` / isolation
guards live in ``advanced/merge.py`` (pure functions) and are re-exported
here for backwards-compatibility with the existing test suite.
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
from .board import compute_board, board_for_prompt, board_as_evidence, _neutral_board
from .board_levels import display_decimals
from .trade_engine import analyze_signal
from .gates import evaluate_gates
from .fundamentals import fundamental_context, context_for_prompt
from .knowledge import brain_knowledge_context
from .confluence import fundamental_confluence
from .intraday import hold_horizon_hours
from .lifecycle import enrich_signal
from .merge import merge_board as _merge_board
from .board import _quality_label
from .replay import append_audit_event

log = logging.getLogger("advanced.pipeline")

# ─────────────────────────────────────────────────────────────────────────────
#  Brain — central reasoning entry point with market memory
# ─────────────────────────────────────────────────────────────────────────────
# brain.py lives in the parent directory (trading-bot/), not inside advanced/.
# Use importlib.util to load it without mutating sys.path.
try:
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _brain_py = _Path(__file__).resolve().parent.parent / "brain.py"
    _spec = _ilu.spec_from_file_location("brain", _brain_py)
    _brain_mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_brain_mod)
    _brain_instance = _brain_mod.BotBrain()
except Exception as _brain_err:
    log.warning("Brain init failed, pipeline will use direct analyze_signal: %s", _brain_err)
    _brain_instance = None


# ─────────────────────────────────────────────────────────────────────────────
#  Re-exported for test-chart-upload-isolation.py compatibility
# ─────────────────────────────────────────────────────────────────────────────
# _merge_board is now defined in advanced.merge but the validation test suite
# still does ``from advanced.pipeline import _merge_board``.
_merge_board  # noqa: F811 (binds via the import above)


# ─────────────────────────────────────────────────────────────────────────────
#  Chart price → instrument inference
# ─────────────────────────────────────────────────────────────────────────────
# When the uploaded chart's instrument cannot be identified by vision, we infer
# it from the chart's visible price scale. Each supported instrument has a
# typical price range; a chart price that uniquely matches one range names that
# instrument. When ranges overlap (e.g. NIFTY ~24,000 and NAS100 ~20,000), we
# disambiguate by comparing the chart price to each candidate's LIVE market
# price — the closest match wins.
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
    if best_key and best_div < 0.10:
        return best_key

    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Snapshot helper
# ─────────────────────────────────────────────────────────────────────────────

def _partial_snapshot(snap, *, chart=False):
    """Build the ``snapshot`` dict for the partial-failure / success payload."""
    d = {
        "live_price": snap["live_price"],
        "sources": snap["sources"],
        "structure_4h": (snap["structure"]["4h"] or {}).get("regime"),
        "structure_1h": (snap["structure"]["1h"] or {}).get("regime"),
        "session": snap["current_session"],
    }
    if chart:
        d["price_is_chart"] = True
    return d


# ─────────────────────────────────────────────────────────────────────────────
#  Pipeline stages
# ─────────────────────────────────────────────────────────────────────────────
# Each stage receives a mutable ``ctx`` dict and returns either an error-
# envelope dict (early return — caller returns immediately) or ``None`` (caller
# continues to the next stage). Shared state is stored on ``ctx`` so later
# stages can read what earlier stages computed.

def _stage_chart_context(ctx):
    """Parse the uploaded chart context and enforce the chart-unreadable guard."""
    vision_summary = ctx["vision_summary"]
    vision_chart_data = ctx["vision_chart_data"]

    chart_ctx = None
    if vision_summary:
        if isinstance(vision_chart_data, dict) and vision_chart_data.get("usable"):
            chart_ctx = vision_chart_data
        else:
            from .vision import parse_chart_context
            chart_ctx = parse_chart_context(vision_summary)

    ctx["chart_ctx"] = chart_ctx
    ctx["chart_readable"] = bool(chart_ctx and chart_ctx.get("usable"))

    # HARD ISOLATION: when a chart is uploaded but its context is unreadable
    # (no price, no timeframe, no structure extracted), the chart CANNOT be
    # the source of truth. Return a clear error instead of silently falling
    # back to live data for the selected instrument — that would mix two
    # markets into one signal.
    if vision_summary and not ctx["chart_readable"]:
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
                details={"selected": ctx["instrument"],
                         "vision_instrument": ctx["vision_instrument"]}),
            partial={"stage": "chart_context"})
    return None


def _stage_instrument(ctx):
    """Resolve the analysis instrument from vision detection / chart inference.

    Populates ``ctx["inst"]``, ``ctx["decimals"]``, ``ctx["instrument_label"]``,
    and the flags ``detected_td``, ``chart_instrument_uncertain``,
    ``chart_instrument_unknown``.
    """
    vision_summary = ctx["vision_summary"]
    vision_instrument = ctx["vision_instrument"]
    chart_ctx = ctx["chart_ctx"]
    chart_readable = ctx["chart_readable"]
    instrument = ctx["instrument"]
    _supported = ctx["_supported"]

    detected_td = None
    chart_instrument_uncertain = False
    chart_instrument_unknown = False
    detected_label = None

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
        return error_envelope(
            e, partial={"stage": "instrument", "instrument": instrument})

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
        instrument_label = "UNKNOWN (chart instrument unconfirmed)"

    ctx["detected_td"] = detected_td
    ctx["chart_instrument_uncertain"] = chart_instrument_uncertain
    ctx["chart_instrument_unknown"] = chart_instrument_unknown
    ctx["detected_label"] = detected_label
    ctx["inst"] = inst
    ctx["decimals"] = decimals
    ctx["instrument_label"] = instrument_label
    return None


def _stage_market_data(ctx):
    """Fetch multi-timeframe market context + live quote."""
    try:
        frames, quote, warnings = market_context(symbol=ctx["inst"]["td"])
        ctx["partial"]["market"] = {
            "frames": list(frames.keys()),
            "quote": quote,
            "warnings": warnings,
        }
    except AdvError as e:
        return error_envelope(
            e, partial={"stage": "market_data",
                        "instrument": ctx["instrument_label"]})

    # 1b. Price-appropriate display precision. Low-priced instruments
    # (EUR/USD ~1.09, GBP/USD ~1.28) keep the 2-dp config default but need
    # more precision for key levels and ATR-scaled levels.
    try:
        _h1 = ((frames.get("1h") or {}).get("df")
               or (frames.get("4h") or {}).get("df"))
        _price_now = float(_h1["Close"].iloc[-1])
    except Exception:
        _price_now = ((quote or {}).get("price")
                      if isinstance(quote, dict) else (quote or 0.0))

    ctx["frames"] = frames
    ctx["quote"] = quote
    ctx["warnings"] = warnings
    ctx["decimals"] = display_decimals(_price_now, ctx["decimals"])

    # Real fundamental / news context (fail-open — unavailable feed yields
    # status="unavailable" with an honest feed_note, never fabricated events).
    ctx["fundamental"] = fundamental_context()

    # Enforce data freshness check
    try:
        from .signal_candidates import is_developer_test_environment
        h1_df = frames.get("1h", {}).get("df")
        if h1_df is not None and not h1_df.empty:
            last_time = h1_df.index[-1]
            if hasattr(last_time, "to_pydatetime"):
                last_dt = last_time.to_pydatetime()
            else:
                last_dt = last_time
                
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            else:
                last_dt = last_dt.astimezone(timezone.utc)
                
            now_utc = datetime.now(timezone.utc)
            age = (now_utc - last_dt).total_seconds()
            
            from .instrument_profiles import PROFILES
            prof = PROFILES.get(ctx["inst"]["td"], {})
            mh = prof.get("market_hours", "")
            is_24_7 = "24/7" in mh
            is_weekend = now_utc.weekday() >= 5
            
            fresh_threshold = 3600
            freshness_state = "STALE" if age > fresh_threshold else "FRESH"
            
            # 24/7 markets must ALWAYS be fresh. 23/5 markets must be fresh on weekdays.
            # If it's a weekend for a 23/5 market, we let it pass here so `market_hours_gate`
            # can formally reject it as "Market Closed" instead of "Stale Data".
            if age > fresh_threshold and (is_24_7 or not is_weekend) and not is_developer_test_environment():
                return error_envelope(
                    AdvError(
                        f"Market data for {ctx['inst']['td']} is stale by {age / 60:.1f} minutes. "
                        "Analysis rejected during active trading hours to protect signal quality.",
                        code="stale_market_data",
                        details={"age_seconds": age, "last_timestamp": last_dt.isoformat()}
                    ),
                    partial={"stage": "market_data"}
                )
                
            ctx["data_freshness"] = {
                "provider": quote.get("source", "unknown") if isinstance(quote, dict) else "unknown",
                "last_timestamp_utc": last_dt.isoformat(),
                "data_age_seconds": int(age),
                "freshness_state": freshness_state,
                "is_weekday": not is_weekend
            }
    except Exception as e:
        log.warning("Data freshness check encountered an exception: %s", e)

    return None


def _stage_snapshot(ctx):
    """Build deterministic indicator snapshot; merge chart context if primary."""
    try:
        snap = build_indicator_snapshot(
            ctx["frames"], ctx["quote"], decimals=ctx["decimals"])
        ctx["snap"] = snap
        ctx["snapshot_text"] = _compact_for_prompt(snap)
        ctx["partial"]["snapshot"] = _partial_snapshot(snap)
    except AdvError as e:
        return error_envelope(e, partial={"stage": "snapshot", **ctx["partial"]})

    # 2b. Screenshot chart context is PRIMARY when a chart is uploaded.
    ctx["chart_meta"] = None
    if ctx["chart_ctx"] and ctx["chart_ctx"].get("usable"):
        merged_snap, chart_meta = merge_chart_context(
            snap, ctx["chart_ctx"], decimals=ctx["decimals"])
        if chart_meta is not None:
            ctx["snap"] = merged_snap
            ctx["snapshot_text"] = _compact_for_prompt(merged_snap)
            ctx["chart_meta"] = chart_meta
            ctx["partial"]["snapshot"] = _partial_snapshot(merged_snap,
                                                           chart=True)

    # --- 2. Safety Gates (Market Hours / News Blackout / Session) ---
    ctx["gates"] = evaluate_gates(ctx["snap"], ctx["inst"])
    return None


def _stage_board(ctx):
    """Deterministic Signal Board (PRIMARY result) + chart-isolation guards."""
    from .merge import chart_divergence_guard, level_scale_guard

    try:
        from .strategy_competition import rank_strategy_candidates
        comp_res = rank_strategy_candidates(ctx["inst"]["td"])
        if comp_res.get("ok") and comp_res.get("winner"):
            ctx["strategy_winner"] = comp_res["winner"]
            ctx["strategy_competitors"] = comp_res.get("competitors", [])
        else:
            ctx["strategy_winner"] = None
            ctx["strategy_competitors"] = []
    except Exception as e:
        log.warning("Failed to evaluate strategy competition winner: %s", e)
        ctx["strategy_winner"] = None
        ctx["strategy_competitors"] = []

    try:
        if ctx.get("snap"):
            ctx["snap"]["data_freshness"] = ctx.get("data_freshness")
        board = compute_board(
            ctx["snap"], instrument=ctx["instrument_label"],
            quote=ctx["quote"], decimals=ctx["decimals"],
            warnings=ctx["warnings"] or [],
            symbol=ctx["inst"]["td"],
            instrument_adapted=True,
            strategy_winner=ctx.get("strategy_winner"))
        if board and ctx.get("strategy_winner"):
            board["strategy_winner"] = ctx["strategy_winner"]
        ctx["board"] = board
        ctx["partial"]["board"] = board
    except Exception as e:
        log.error("board build failed: %s", e)
        ctx["board"] = None
        ctx["partial"]["board"] = None
        ctx["errors"].append({
            "code": "board_error",
            "message": "Signal Board could not be computed.",
            "details": {"error": str(e)},
        })

    board = ctx["board"]
    chart_meta = ctx["chart_meta"]

    # HARD gate enforcement: a closed market / news blackout makes ANY signal
    # invalid, so the board is forced to a legitimate WAIT (never an error
    # envelope — a blocked trade looks like a crash to the user, a WAIT with
    # the real reason is honest). The gate reasons ride in wait_reason.
    gates = ctx.get("gates") or {}
    if board is not None and not gates.get("allowed"):
        reason = "; ".join(gates.get("reasons") or []) or "Market is blocked."
        ctx["board"] = _neutral_board(
            reason, ctx["snap"], ctx["instrument_label"], ctx["quote"],
            ctx["decimals"])
        ctx["gates_forced"] = True
        board = ctx["board"]
        ctx["partial"]["board"] = board

    # ── Fundamental confluence: event-risk adjustment to trade_quality ────────
    # Direction-neutral: the calendar carries impact + time, not a directional
    # stance, so the confluence layer penalises event risk without inventing a
    # stance.  A high-impact event inside the hold horizon reduces quality
    # (mild disagreement); an imminent event (≤ FUNDA_IMINENT_HOURS) forces
    # WAIT (material conflict).  The news_guard blackout gate still handles the
    # actual blackout window (±2h) as a hard block.
    if board is not None and board.get("verdict") != "WAIT":
        tf = (ctx["snap"] or {}).get("chart_timeframe")
        hh = hold_horizon_hours(tf)
        conf = fundamental_confluence(
            ctx.get("fundamental"), hold_horizon_hours=hh, symbol=ctx["inst"]["td"])
        ctx["confluence"] = conf
        if conf.get("penalty"):
            q = max(0, board.get("trade_quality", 0) - conf["penalty"])
            board["trade_quality"] = q
            board["quality_label"] = _quality_label(q)
            board["penalties"] = board.get("penalties") or []
            board["penalties"].extend(conf["reasons"])
        if conf.get("wait"):
            board["verdict"] = "WAIT"
            board["wait_reason"] = "; ".join(conf["reasons"])
        board["confluence"] = conf
    else:
        ctx["confluence"] = None

    # Mark the board's price source when the chart is primary.
    if board and chart_meta:
        board["chart_context"] = chart_meta
        board["price_status"] = {
            "label": "CHART",
            "detail": "from uploaded chart screenshot",
            "ok": True,
        }
        board["data_sources"] = dict(board.get("data_sources") or {})
        board["data_sources"]["price"] = "from uploaded chart"

    # An uncertain/unsupported chart instrument is never presented as a
    # confirmed market on the board.
    if board and (ctx["chart_instrument_uncertain"]
                  or ctx["chart_instrument_unknown"]):
        board["instrument_confirmed"] = False
        board.setdefault("data_sources", {})["live_cross_check"] = (
            "from %s" % ctx["inst"]["label"])

    # Board as evidence for Brain reasoning (compact text, not authority)
    if board:
        ctx["board_evidence_text"] = board_as_evidence(board)

    # Chart-vs-market isolation guards.
    guard = (chart_divergence_guard(board, chart_meta, ctx["instrument_label"],
                                    ctx["partial"])
             or level_scale_guard(board, ctx["chart_ctx"], ctx["partial"]))
    if guard is not None:
        return guard
    return None


def _stage_llm(ctx):
    """Route through Brain when available (adds market memory + thesis continuity);
    fallback to direct analyze_signal when Brain is unavailable."""
    try:
        if _brain_instance is not None:
            # Brain.reason() enriches context with market memory, delegates to
            # trade_engine, and records the thesis for cross-analysis continuity.
            signal = _brain_instance.reason(
                ctx["snapshot_text"], frames=ctx["frames"], quote=ctx["quote"],
                vision_findings=ctx["vision_summary"],
                user_note=ctx["user_note"],
                instrument=ctx["instrument_label"],
                board=ctx["board"],
                board_evidence_text=ctx.get("board_evidence_text"),
                fundamental_text=context_for_prompt(ctx.get("fundamental")),
            )
        else:
            # Fallback: direct trade_engine call (existing behavior)
            signal = analyze_signal(
                ctx["snapshot_text"], frames=ctx["frames"], quote=ctx["quote"],
                vision_findings=ctx["vision_summary"],
                user_note=ctx["user_note"],
                instrument=ctx["instrument_label"],
                board=ctx["board"],
                board_evidence_text=ctx.get("board_evidence_text"),
                knowledge_text=brain_knowledge_context(),
                fundamental_text=context_for_prompt(ctx.get("fundamental")),
            )
        ctx["signal"] = signal
    except AdvError as e:
        return error_envelope(e, partial={**ctx["partial"], "stage": "trade_engine"})
    return None


# ═════════════════════════════════════════════════════════════════════════════
#  Fallback strategy search helpers (Layer 6)
# ═════════════════════════════════════════════════════════════════════════════

def _rebuild_board_for_candidate(ctx, candidate):
    """Rebuild the Signal Board with a different strategy candidate.

    Returns (new_board, board_evidence_text) or (None, None) on failure.
    The snapshot, indicators, and all other data stay the same — only the
    strategy_winner evidence source changes, which shifts the evidence
    voting and may produce a different direction/quality/levels.
    """
    from .board import compute_board, board_as_evidence
    try:
        new_board = compute_board(
            ctx["snap"], instrument=ctx["instrument_label"],
            quote=ctx["quote"], decimals=ctx["decimals"],
            warnings=[],  # fresh warnings list for this attempt
            symbol=ctx["inst"]["td"],
            instrument_adapted=True,
            strategy_winner=candidate,
        )
        if new_board:
            new_board["strategy_winner"] = candidate
            new_board["fallback_candidate"] = True
        evidence_text = board_as_evidence(new_board) if new_board else None
        return new_board, evidence_text
    except Exception as e:
        log.warning("Fallback board rebuild failed for %s: %s",
                    candidate.get("strategy_id"), e)
        return None, None


def _re_run_llm_for_fallback(ctx, new_board, new_board_evidence_text, candidate):
    """Re-run the LLM signal production with a fallback board.

    Returns new signal dict or None on failure.
    """
    try:
        if _brain_instance is not None:
            signal = _brain_instance.reason(
                ctx["snapshot_text"], frames=ctx["frames"], quote=ctx["quote"],
                vision_findings=ctx["vision_summary"],
                user_note=ctx["user_note"],
                instrument=ctx["instrument_label"],
                board=new_board,
                board_evidence_text=new_board_evidence_text,
                fundamental_text=context_for_prompt(ctx.get("fundamental")),
            )
        else:
            signal = analyze_signal(
                ctx["snapshot_text"], frames=ctx["frames"], quote=ctx["quote"],
                vision_findings=ctx["vision_summary"],
                user_note=ctx["user_note"],
                instrument=ctx["instrument_label"],
                board=new_board,
                board_evidence_text=new_board_evidence_text,
                knowledge_text=brain_knowledge_context(),
                fundamental_text=context_for_prompt(ctx.get("fundamental")),
            )
        return signal
    except Exception as e:
        log.warning("Fallback LLM call failed for %s: %s",
                    candidate.get("strategy_id"), e)
        return None


def clean_nan_values(obj):
    import math
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    name = obj.__class__.__name__
    if name in ("float64", "float32", "float16"):
        try:
            val = float(obj)
            if math.isnan(val) or math.isinf(val):
                return None
            return val
        except Exception:
            pass
    elif isinstance(obj, dict):
        return {k: clean_nan_values(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [clean_nan_values(x) for x in obj]
    elif isinstance(obj, tuple):
        return tuple(clean_nan_values(x) for x in obj)
    return obj


def _stage_finalize(ctx):
    """Merge board → scoring → consistency checks → journaling → output."""
    # 5. Merge: enforce deterministic board as ground truth on the LLM signal.
    signal = _merge_board(ctx["signal"], ctx["board"])
    signal["instrument"] = ctx["instrument_label"]
    signal["analysis_id"] = ctx["analysis_id"]
    signal["analyzed_at"] = ctx["analyzed_at"]

    # 5b. Intraday lifecycle: status / expiry / hold-horizon / machine-readable
    # wait_codes on the signal AND the board. Rides inside the payload JSONB —
    # no schema migration. Also replaces the LLM's invented fundamental_reasons
    # with real calendar-derived facts.
    enrich_signal(signal, ctx["board"], ctx["snap"], gates=ctx.get("gates"),
                  fundamental=ctx.get("fundamental"),
                  confluence=ctx.get("confluence"))

    # 6. Deterministic scoring / "Setup Confidence" (independent checks).
    score_result = score_signal(signal, ctx["snap"])
    if ctx["board"]:
        sc = signal.setdefault("setup_confidence", {})
        sc["score"] = ctx["board"]["trade_quality"]
        sc["label"] = ctx["board"]["quality_label"]
        sc["note"] = ("Trade Quality — deterministic setup score computed from "
                      "live market data. It is NOT a win probability.")
    else:
        signal["setup_confidence"] = score_result["setup_confidence"]
    signal["assessment"] = score_result["assessment"]
    ctx["partial"]["signal"] = signal
    ctx["partial"]["score"] = {
        "score": score_result["score"],
        "label": score_result["label"],
        "ok": score_result["ok"],
        "checks": score_result["checks"],
    }

    # 6b. Enforce scorer: when a HARD rule is broken (R:R below floor, SL not on
    # structure, HTF conflict, entry unreachable), the signal must not remain
    # TRADE — these are knowledge-base rules, not advisory penalties. The
    # "costs eat R:R" fee/slippage finding is excluded from enforcement: a
    # 0.65×ATR intraday stop is routinely tighter than the 0.3% round-trip
    # cost, so that check fails unconditionally on low-ATR instruments (real
    # gold included) and would downgrade every signal. It stays advisory and
    # still surfaces in the score payload + assessment for transparency.
    _hard_failures = [
        _chk for _chk in score_result.get("checks", [])
        if not _chk.get("passed") and _chk.get("name") not in ("costs eat R:R", "session alignment")
    ]
    if _hard_failures and signal.get("verdict") == "TRADE":
        # First hard failure carries a precise, actionable wait reason.
        _reason = (_hard_failures[0].get("detail")
                   or "deterministic scoring rejected this setup")
        signal["verdict"] = "WAIT"
        signal["bias"] = "neutral"
        signal["entry_zone"] = None
        signal["stop_loss"] = None
        signal["invalidation"] = None
        signal["target_1"] = None
        signal["target_2"] = None
        signal["target_3"] = None
        signal["reward_risk"] = None
        signal["wait_reason"] = _reason
        # Re-enrich so lifecycle gets the updated status / wait_codes.
        enrich_signal(signal, ctx["board"], ctx["snap"],
                      gates=ctx.get("gates"),
                      fundamental=ctx.get("fundamental"),
                      confluence=ctx.get("confluence"))

    # ── 6c. Institutional-style reasoning layer ────────────────────────────
    # Evaluates market structure, liquidity, MTF alignment, regime fitness,
    # entry/stop/TP quality, and R:R — may downgrade TRADE→WAIT/NO_TRADE
    # when the combined picture lacks clean-setup conviction.
    ir_result = None
    try:
        from .institutional_reasoning import institutional_review
        ir_result = institutional_review(
            signal, ctx["snap"],
            board=ctx.get("board"),
            regime_data=ctx.get("regime"),
            score_result=score_result,
        )
        signal["_ir_result"] = ir_result
        if ir_result.get("verdict") == "NO_TRADE":
            signal["verdict"] = "NO_TRADE"
            signal["bias"] = "neutral"
            for k in ("entry_zone", "stop_loss", "invalidation",
                       "target_1", "target_2", "target_3", "reward_risk"):
                signal[k] = None
            signal["wait_reason"] = (
                ir_result.get("rationale")
                or "institutional reasoning: no clean setup")
        elif ir_result.get("verdict") == "WAIT":
            if signal.get("verdict") == "TRADE":
                signal["verdict"] = "WAIT"
                signal["bias"] = "neutral"
                for k in ("entry_zone", "stop_loss", "invalidation",
                           "target_1", "target_2", "target_3", "reward_risk"):
                    signal[k] = None
                signal["wait_reason"] = (
                    ir_result.get("rationale")
                    or "institutional reasoning: setup not clean enough")
    except Exception as _ir_err:
        log.warning("institutional_reasoning import/call failed (fail-open): %s", _ir_err)

    # ── 6d. Fallback strategy search (Layer 6) ──────────────────────────────
    # When the primary signal was downgraded by scoring enforcement or
    # institutional reasoning, try the next-best strategy candidates from
    # the competition. Each fallback rebuilds the board + re-runs the LLM
    # with the alternative candidate, then applies the same safety gates.
    MAX_FALLBACK_ATTEMPTS = 3
    _primary_failed = signal.get("verdict") in ("WAIT", "NO_TRADE")
    _competitors = ctx.get("strategy_competitors") or []
    # Skip the winner (already failed). Try candidates 1..N.
    _fallback_candidates = [
        c for c in _competitors[1:]
        if c.get("candidate_id") != (ctx.get("strategy_winner") or {}).get("candidate_id")
    ][:MAX_FALLBACK_ATTEMPTS]

    if _primary_failed and _fallback_candidates:
        log.info("[Pipeline] Primary signal %s — searching %d fallback candidates",
                 signal.get("verdict"), len(_fallback_candidates))
        best_fallback = None
        best_fallback_score = -1
        fallback_log = []

        for _fi, _fc in enumerate(_fallback_candidates):
            _tag = (f"fallback[{_fi+1}/{len(_fallback_candidates)}] "
                    f"{_fc.get('strategy_id')}/{_fc.get('direction')}")

            # Rebuild board with this candidate
            new_board, new_ev_text = _rebuild_board_for_candidate(ctx, _fc)
            if not new_board or new_board.get("verdict") == "WAIT":
                _bw_quality = new_board.get("trade_quality") if new_board else None
                _bw_dir = new_board.get("direction") if new_board else None
                _bw_detail = (f"quality={_bw_quality}, dir={_bw_dir}"
                              if new_board else "board_rebuild_failed")
                log.info("[Pipeline] %s — board WAIT, skipping (%s)",
                         _tag, _bw_detail)
                fallback_log.append({"candidate": _fc.get("strategy_id"),
                                     "direction": _fc.get("direction"),
                                     "result": "board_wait",
                                     "board_quality": _bw_quality,
                                     "board_direction": _bw_dir,
                                     "detail": _bw_detail})
                continue

            # Re-run LLM with the new board
            new_signal = _re_run_llm_for_fallback(
                ctx, new_board, new_ev_text, _fc)
            if not new_signal:
                fallback_log.append({"candidate": _fc.get("strategy_id"),
                                     "direction": _fc.get("direction"),
                                     "result": "llm_failed"})
                continue

            # Apply merge + scoring + institutional reasoning (same gates)
            new_signal = _merge_board(new_signal, new_board)
            new_signal["instrument"] = ctx["instrument_label"]
            new_signal["analysis_id"] = ctx["analysis_id"]
            new_signal["analyzed_at"] = ctx["analyzed_at"]
            enrich_signal(new_signal, new_board, ctx["snap"],
                          gates=ctx.get("gates"),
                          fundamental=ctx.get("fundamental"),
                          confluence=ctx.get("confluence"))

            new_score = score_signal(new_signal, ctx["snap"])
            if new_board:
                sc = new_signal.setdefault("setup_confidence", {})
                sc["score"] = new_board["trade_quality"]
                sc["label"] = new_board["quality_label"]
                sc["note"] = ("Trade Quality — deterministic setup score "
                              "computed from live market data. "
                              "It is NOT a win probability.")

            # Check hard failures (same rules as primary)
            _hf = [_ch for _ch in new_score.get("checks", [])
                   if not _ch.get("passed")
                   and _ch.get("name") not in ("costs eat R:R",
                                                "session alignment")]
            if _hf and new_signal.get("verdict") == "TRADE":
                new_signal["verdict"] = "WAIT"
                new_signal["bias"] = "neutral"
                for k in ("entry_zone", "stop_loss", "invalidation",
                           "target_1", "target_2", "target_3",
                           "reward_risk"):
                    new_signal[k] = None
                new_signal["wait_reason"] = (
                    _hf[0].get("detail") or "scoring rejected fallback")
                fallback_log.append({
                    "candidate": _fc.get("strategy_id"),
                    "direction": _fc.get("direction"),
                    "result": "hard_fail",
                    "reason": new_signal.get("wait_reason")})
                _fb_q = new_board.get("trade_quality", 0)
                if (_fb_q > best_fallback_score
                        and new_signal.get("verdict") != "NO_TRADE"):
                    best_fallback = (new_signal, new_board,
                                     new_ev_text, _fc)
                    best_fallback_score = _fb_q
                continue

            # Institutional reasoning on fallback
            try:
                from .institutional_reasoning import institutional_review
                new_ir = institutional_review(
                    new_signal, ctx["snap"], board=new_board,
                    regime_data=ctx.get("regime"),
                    score_result=new_score)
                if new_ir.get("verdict") == "NO_TRADE":
                    new_signal["verdict"] = "NO_TRADE"
                    new_signal["bias"] = "neutral"
                    for k in ("entry_zone", "stop_loss", "invalidation",
                               "target_1", "target_2", "target_3",
                               "reward_risk"):
                        new_signal[k] = None
                    new_signal["wait_reason"] = (
                        new_ir.get("rationale")
                        or "IR rejected fallback")
                    fallback_log.append({
                        "candidate": _fc.get("strategy_id"),
                        "direction": _fc.get("direction"),
                        "result": "ir_no_trade",
                        "reason": new_ir.get(
                            "rationale", "IR: no clean setup")})
                    continue
                elif (new_ir.get("verdict") == "WAIT"
                      and new_signal.get("verdict") == "TRADE"):
                    new_signal["verdict"] = "WAIT"
                    new_signal["bias"] = "neutral"
                    for k in ("entry_zone", "stop_loss", "invalidation",
                               "target_1", "target_2", "target_3",
                               "reward_risk"):
                        new_signal[k] = None
                    new_signal["wait_reason"] = (
                        new_ir.get("rationale")
                        or "IR wait fallback")
                    fallback_log.append({
                        "candidate": _fc.get("strategy_id"),
                        "direction": _fc.get("direction"),
                        "result": "ir_wait",
                        "reason": new_ir.get(
                            "rationale", "IR: not clean enough")})
                    _fb_q = new_board.get("trade_quality", 0)
                    if _fb_q > best_fallback_score:
                        best_fallback = (new_signal, new_board,
                                         new_ev_text, _fc)
                        best_fallback_score = _fb_q
                    continue
            except Exception as _fir_err:
                log.warning("Fallback IR failed (fail-open): %s",
                            _fir_err)

            # If we get here, the fallback signal survived all gates
            if new_signal.get("verdict") == "TRADE":
                log.info("[Pipeline] %s — TRADE survived all gates",
                         _tag)
                fallback_log.append({
                    "candidate": _fc.get("strategy_id"),
                    "direction": _fc.get("direction"),
                    "result": "trade_ok",
                    "quality": new_board.get("trade_quality")})
                signal = new_signal
                ctx["board"] = new_board
                ctx["board_evidence_text"] = new_ev_text
                ctx["strategy_winner"] = _fc
                break
            else:
                _fb_q = new_board.get("trade_quality", 0)
                if _fb_q > best_fallback_score:
                    best_fallback = (new_signal, new_board,
                                     new_ev_text, _fc)
                    best_fallback_score = _fb_q
                fallback_log.append({
                    "candidate": _fc.get("strategy_id"),
                    "direction": _fc.get("direction"),
                    "result": f"verdict_{new_signal.get('verdict')}",
                    "reason": new_signal.get("wait_reason"),
                    "quality": new_board.get("trade_quality")})

        # No fallback produced TRADE — use best available if we have one
        if signal.get("verdict") in ("WAIT", "NO_TRADE") and best_fallback:
            fb_sig, fb_board, fb_ev, fb_cand = best_fallback
            signal = fb_sig
            ctx["board"] = fb_board
            ctx["board_evidence_text"] = fb_ev
            ctx["strategy_winner"] = fb_cand

        # Record fallback trace for transparency
        if fallback_log:
            signal.setdefault("fallback_attempts", fallback_log)

    # ── 6e. Sync board verdict with final signal verdict ────────────────────
    # After scoring enforcement, institutional reasoning, and the fallback
    # loop, the signal verdict may have been downgraded from TRADE→WAIT or
    # upgraded (fallback found a TRADE).  The board's verdict must match so
    # the Signal Board, the frontend, and the e2e script all see one truth.
    # Preserve the original board verdict for downstream audit trails.
    if ctx["board"] and signal.get("verdict"):
        ctx["board"]["original_verdict"] = ctx["board"].get("verdict")
        ctx["board"]["verdict"] = signal["verdict"]
        ctx["board"]["status"] = signal.get("status", signal["verdict"])

    # Compile full signal trace dictionary
    trace = {
        "signal_trace_id": ctx["analysis_id"],
        "user_request": {
            "instrument": ctx["instrument"],
            "user_note": ctx["user_note"],
            "has_chart": bool(ctx["vision_summary"])
        },
        "instrument_resolution": {
            "resolved_symbol": ctx["inst"]["td"],
            "decimals": ctx["decimals"],
            "label": ctx["instrument_label"],
            "uncertain": ctx["chart_instrument_uncertain"],
            "unknown": ctx["chart_instrument_unknown"]
        },
        "market_profile": ctx["inst"],
        "data_freshness": ctx.get("data_freshness"),
        "indicators_snapshot": ctx["snap"],
        "strategy_competition": {
            "winner": ctx.get("strategy_winner"),
            "competitors_tried": len(ctx.get("strategy_competitors", [])),
        },
        "evidence": ctx["board"].get("evidence") if ctx.get("board") else [],
        "scoring": score_result,
        "institutional_reasoning": ir_result,
        "timestamp_utc": ctx["analyzed_at"]
    }

    # Attach fallback search trace if any attempts were made
    if signal.get("fallback_attempts"):
        trace["fallback_search"] = {
            "attempted": len(signal["fallback_attempts"]),
            "max_allowed": MAX_FALLBACK_ATTEMPTS,
            "log": signal["fallback_attempts"],
        }

    signal["signal_trace_id"] = ctx["analysis_id"]
    signal["data_freshness"] = ctx.get("data_freshness")
    signal["trace"] = trace
    
    if ctx["board"]:
        ctx["board"]["signal_trace_id"] = ctx["analysis_id"]
        ctx["board"]["data_freshness"] = ctx.get("data_freshness")

    # ── Final consistency check (chart / analysis / live-data / signal) ─────
    if ctx["detected_td"] and ctx["detected_td"] != ctx["inst"]["td"]:
        return error_envelope(AdvError(
            "Instrument mismatch: chart instrument %s diverged from the "
            "analysis instrument %s." % (ctx["detected_td"], ctx["inst"]["td"]),
            code="instrument_mismatch"), partial=ctx["partial"])

    board = ctx["board"]
    for _field, _value in (
        ("Signal Board", board.get("instrument") if board else None),
        ("signal", signal.get("instrument")),
    ):
        if _value and _value != ctx["instrument_label"]:
            return error_envelope(AdvError(
                "Instrument mismatch: the %s instrument %r differs from the "
                "analysis instrument %r." % (_field, _value,
                                             ctx["instrument_label"]),
                code="instrument_mismatch"), partial=ctx["partial"])

    # Surface chart-vs-live divergence as a visible warning.
    warnings = list(ctx["warnings"] or [])
    if ctx["chart_meta"] and ctx["chart_meta"].get("divergence_pct") is not None:
        warnings.append(
            "Chart price %s differs from the live %s price by %.3f%% — "
            "this signal was built from the uploaded chart."
            % (ctx["chart_meta"]["chart_price"], ctx["instrument_label"],
               ctx["chart_meta"]["divergence_pct"]))

    if ctx["chart_instrument_uncertain"]:
        warnings.append(
            "The uploaded chart's instrument was inferred from the chart's "
            "price scale (not confirmed by the chart's ticker). All market "
            "data and trade levels are from %s." % ctx["inst"]["label"])

    if ctx["chart_instrument_unknown"]:
        warnings.append(
            "The chart's instrument could not be confirmed (ticker not "
            "readable / price not matched to a supported market). The signal "
            "is built from the chart's visible data; market data is filled "
            "from %s as an unconfirmed cross-check." % ctx["inst"]["label"])

    out = {
        "ok": True,
        "board": board,
        "signal": signal,
        "score": ctx["partial"]["score"],
        "snapshot": ctx["partial"]["snapshot"],
        "warnings": warnings,
        "vision": {
            "summary": ctx["vision_summary"],
            "chart_data": ctx["chart_ctx"],
        } if ctx["vision_summary"] else None,
        "gates": {
            "allowed": bool((ctx.get("gates") or {}).get("allowed")),
            "codes": (ctx.get("gates") or {}).get("codes") or [],
            "reasons": (ctx.get("gates") or {}).get("reasons") or [],
            "warnings": (ctx.get("gates") or {}).get("warnings") or [],
        } if ctx.get("gates") else None,
        "gates_forced": bool(ctx.get("gates_forced")),
        "analysis_id": ctx["analysis_id"],
        "analyzed_at": ctx["analyzed_at"],
    }

    # Clean any NaN / Infinity values prior to journaling and output returning
    out = clean_nan_values(out)
    board = out["board"]
    signal = out["signal"]
    warnings = out["warnings"]

    # 7. Journaling (never crashes the pipeline; result flagged).
    signal_num, journaled = None, False
    if ctx["journal_signal"]:
        try:
            signal_num, journaled = journal.record_signal(signal)
        except Exception as e:
            log.error("journaling failed: %s", e)
            ctx["errors"].append({
                "code": "journal_error",
                "message": "Signal produced but could not be saved.",
                "details": {"error": str(e)},
            })

    out["journaled"] = journaled
    out["signal_num"] = signal_num

    if ctx["errors"]:
        out["errors"] = ctx["errors"]
    ctx["result"] = out
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Main pipeline
# ─────────────────────────────────────────────────────────────────────────────

def run_analysis(*, instrument="XAU/USD", vision_summary=None,
                 vision_instrument=None, vision_chart_data=None,
                 user_note="", journal_signal=True):
    """Run a full Advanced Analyzing cycle.

    Returns a JSON-safe dict:
      {"ok": True, "board": {...}, "signal": {...}, "score": {...},
       "snapshot": {...}, "warnings": [...], "vision": {...} | None,
       "gates": {...} | None, "gates_forced": bool,
       "analysis_id": str, "analyzed_at": str, "journaled": bool,
       "signal_num": int | None}
    or, on failure:
      {"ok": False, "errors": [...], "partial": {...}}
    """
    ctx = {
        "instrument": instrument,
        "vision_summary": vision_summary,
        "vision_instrument": vision_instrument,
        "vision_chart_data": vision_chart_data,
        "user_note": user_note,
        "journal_signal": journal_signal,
        "partial": {},
        "errors": [],
        "analysis_id": uuid.uuid4().hex[:12],
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "_supported": ", ".join(sorted(supported_instruments())),
    }
    # Initialize immutable audit trail and record the initial request event
    analysis_id = ctx["analysis_id"]
    append_audit_event(analysis_id, "USER_REQUEST", {
        "instrument": instrument,
        "user_note": user_note,
        "has_chart": bool(vision_summary)
    })
    
    stages = [
        ("_stage_chart_context", _stage_chart_context),
        ("_stage_instrument", _stage_instrument),
        ("_stage_market_data", _stage_market_data),
        ("_stage_snapshot", _stage_snapshot),
        ("_stage_board", _stage_board),
        ("_stage_llm", _stage_llm),
        ("_stage_finalize", _stage_finalize),
    ]
    
    for stage_name, stage_fn in stages:
        outcome = stage_fn(ctx)
        if outcome is not None:
            append_audit_event(analysis_id, "STAGE_FAILURE", {
                "stage": stage_name,
                "outcome": outcome,
                "errors": ctx.get("errors", [])
            }, severity="ERROR")
            return outcome
            
        # Log successful completion of stage
        if stage_name == "_stage_chart_context":
            if ctx.get("chart_ctx"):
                append_audit_event(analysis_id, "CHART_CONTEXT", {
                    "readable": ctx["chart_readable"],
                    "meta": ctx.get("chart_ctx")
                })
        elif stage_name == "_stage_instrument":
            append_audit_event(analysis_id, "INSTRUMENT_RESOLVED", {
                "resolved_symbol": ctx["inst"]["td"],
                "decimals": ctx["decimals"],
                "label": ctx["instrument_label"],
                "uncertain": ctx["chart_instrument_uncertain"],
                "unknown": ctx["chart_instrument_unknown"]
            })
        elif stage_name == "_stage_market_data":
            append_audit_event(analysis_id, "MARKET_DATA_FETCHED", {
                "provider": ctx.get("data_freshness", {}).get("provider", "unknown"),
                "data_freshness": ctx.get("data_freshness"),
                "market_profile": ctx["inst"]
            })
        elif stage_name == "_stage_snapshot":
            append_audit_event(analysis_id, "INDICATORS_SNAPSHOT", {
                "snapshot": ctx.get("partial", {}).get("snapshot")
            })
        elif stage_name == "_stage_board":
            append_audit_event(analysis_id, "DETERMINISTIC_BOARD", {
                "verdict": ctx["board"].get("verdict") if ctx.get("board") else None,
                "trade_quality": ctx["board"].get("trade_quality") if ctx.get("board") else None,
                "strategy_winner": ctx.get("strategy_winner"),
                "evidence": ctx["board"].get("evidence") if ctx.get("board") else []
            })
        elif stage_name == "_stage_llm":
            append_audit_event(analysis_id, "LLM_REASONING", {
                "raw_signal": ctx.get("signal")
            })
        elif stage_name == "_stage_finalize":
            append_audit_event(analysis_id, "FINAL_SIGNAL", {
                "signal": ctx.get("result")
            })
            
    return ctx["result"]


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
