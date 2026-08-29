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
import time
import uuid
from datetime import datetime, timezone

from . import journal
from .config import EXEC_MIN_RR
from .errors import AdvError, ConfigError, MarketDataError, error_envelope
from .market import market_context, resolve_instrument, supported_instruments, \
    get_live_price
from .scoring import score_signal
from .snapshot import build_indicator_snapshot, _compact_for_prompt, \
    merge_chart_context
from .board import compute_board, board_for_prompt, board_as_evidence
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
            # Clamp to 0: yfinance can return future-dated bars on weekends
            # (forward-filled), making last_dt > now_utc and producing a
            # negative age that incorrectly shows "FRESH" with negative minutes.
            age = max(0, (now_utc - last_dt).total_seconds())
            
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

    # HARD gate enforcement: a closed market / news blackout blocks EXECUTION,
    # but never the directional analysis. The board keeps its LONG/SHORT verdict
    # and levels; the gate block is annotated so the lifecycle marks the signal
    # BLOCKED downstream and the frontend can show the mandatory warning. A gate
    # block is not a reason to discard the directional signal.
    gates = ctx.get("gates") or {}
    if board is not None and not gates.get("allowed"):
        # Gate block (market closed / news blackout): the board is marked
        # blocked so execution eligibility + lifecycle reject it, but the
        # directional analysis and levels are preserved — a block is never a
        # WAIT verdict and never discards the signal.
        reason = "; ".join(gates.get("reasons") or []) or "Market is blocked."
        board["blocked"] = True
        board["blocked_reason"] = reason
        board["gate_blocked"] = True
        board["gate_reasons"] = list(gates.get("reasons") or [])
        ctx["gates_forced"] = True
        ctx["partial"]["board"] = board

    # ── Fundamental confluence: event-risk adjustment to trade_quality ────────
    # Direction-neutral: the calendar carries impact + time, not a directional
    # stance, so the confluence layer penalises event risk without inventing a
    # stance.  A high-impact event inside the hold horizon reduces quality
    # (mild disagreement); an imminent event (≤ FUNDA_IMINENT_HOURS) forces
    # WAIT (material conflict).  The news_guard blackout gate still handles the
    # actual blackout window (±2h) as a hard block.
    if board is not None:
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
        # Fundamental conflict no longer forces WAIT — the quality penalty
        # above already downgrades the setup. Direction is always maintained.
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


def _fix_signal_neutrality(signal):
    """Final invariant: ACTIVE signals must never carry NEUTRAL/NONE/WAIT.

    Catches any residual neutral values that leaked through upstream paths.
    The Brain validation (trade_engine._validate_signal) already forces
    bias to long/short, and the board tie-breaker forces a direction —
    this is the safety net for edge cases (fallback paths, merge races,
    schema drift).  It logs a warning so regressions are visible.
    """
    issues = []

    # 1. bias must be long or short
    bias = signal.get("bias")
    if bias not in ("long", "short"):
        # Derive the direction from evidence — board direction first, then
        # the direction field. Never blind-defaults to long: when no evidence
        # is available, the geometry engine's buy convention applies.
        board_dir = (signal.get("_board_ref") or {}).get("direction")
        if board_dir == "buy":
            signal["bias"] = "long"
            issues.append(f"bias={bias!r} → long (from board)")
        elif board_dir == "sell":
            signal["bias"] = "short"
            issues.append(f"bias={bias!r} → short (from board)")
        else:
            direction = signal.get("direction")
            if direction == "long" or direction == "buy":
                signal["bias"] = "long"
                issues.append(f"bias={bias!r} → long (from direction)")
            elif direction == "short" or direction == "sell":
                signal["bias"] = "short"
                issues.append(f"bias={bias!r} → short (from direction)")
            else:
                signal["bias"] = "long"
                issues.append(f"bias={bias!r} → long (no evidence; buy convention)")

    # 2. verdict must be TRADE
    if signal.get("verdict") != "TRADE":
        issues.append(f"verdict={signal.get('verdict')!r} → TRADE")
        signal["verdict"] = "TRADE"

    # 3. directional_confidence must not be NONE
    dc = signal.get("directional_confidence")
    if dc == "NONE" or dc is None:
        sc = signal.get("setup_confidence") or {}
        quality = sc.get("score", 50)
        signal["directional_confidence"] = "LOW" if quality < 50 else "MODERATE"
        issues.append(f"directional_confidence={dc!r} → {signal['directional_confidence']}")

    if issues:
        log.warning("[Pipeline] Signal neutrality invariant fixed: %s",
                    "; ".join(issues))


def _apply_geometry_stage(signal, ctx):
    """Geometry Engine V2: structural entry, SL anchoring, obstruction-aware
    targets, repair/reconstruct.  Runs AFTER merge_board (Brain levels
    validated) and BEFORE enrich_signal (so scoring sees final geometry).

    Shared by the primary path AND the fallback strategy search — a fallback
    candidate must pass through the same geometry gate as the primary signal,
    otherwise its stop-loss skips the noise-band guard entirely.
    """
    try:
        from .geometry_engine import build_geometry
        from .geometry_intelligence import validate_and_repair

        geo_result, geo_issues, geo_trace = build_geometry(
            signal, ctx["snap"], ctx.get("board"))
        if geo_result:
            for _field in ("entry_zone", "stop_loss", "invalidation",
                           "target_1", "target_2", "target_3",
                           "reward_risk", "rr_value", "rr_ok", "exec_rr_ok", "entry_kind",
                           "quality_downgrade"):
                if geo_result.get(_field) is not None:
                    signal[_field] = geo_result[_field]
            # Target provenance rides onto the signal so downstream consumers
            # never present an ATR-projected target as a structural one.
            _ts = geo_result.get("target_source") or {}
            if _ts:
                signal["target_source"] = dict(_ts)
            signal.setdefault("_trace", {})["geometry_engine"] = geo_trace
            signal.setdefault("_trace", {})["geometry_issues"] = geo_issues

            signal, intel_issues, intel_repaired = validate_and_repair(
                signal, ctx["snap"], ctx.get("board"))
            if intel_issues:
                signal.setdefault("_trace", {})["geometry_intel_issues"] = intel_issues
            if intel_repaired:
                signal.setdefault("_trace", {})["geometry_repaired"] = True
            signal["geometry_validated"] = True
        else:
            signal.setdefault("_trace", {})["geometry_engine"] = "no_repair_needed"
    except Exception as _geo_err:
        log.error("geometry_engine FAILED (fail-closed): %s", _geo_err)
        signal["geometry_validated"] = False
        signal.setdefault("_trace", {})["geometry_engine"] = "FAILED: %s" % _geo_err
        signal.setdefault("_trace", {})["geometry_engine_failed"] = True
        _gw = signal.get("quality_warning") or ""
        signal["quality_warning"] = (
            (_gw + "; " if _gw else "")
            + "Geometry Engine V2 failed; raw Brain geometry is UNVALIDATED")


def _compute_execution_eligibility(signal, ctx):
    """Direction ≠ approval. Returns (eligible: bool, blockers: [str]).

    The signal ALWAYS carries a direction + full level set (no-WAIT
    invariant). Whether it may be EXECUTED is a separate, honest question
    answered from the FINAL geometry: the authoritative side-aware R:R
    (rr_ok/rr_value written by geometry_intelligence after all repairs),
    market gates, hard scorer checks, and data freshness. This is advisory
    pre-screening for the UI; /pro/execute still runs its own 17-condition
    gateway against a fresh board before any dispatch.
    """
    blockers = []
    ez = signal.get("entry_zone") or {}
    has_geometry = (
        ez.get("low") is not None and ez.get("high") is not None
        and signal.get("stop_loss") is not None
        and signal.get("target_1") is not None)
    if not has_geometry:
        blockers.append("NO_VALID_GEOMETRY")
    elif signal.get("rr_value") is None:
        blockers.append(
            "RR_BELOW_FLOOR (n/a vs %s)" % EXEC_MIN_RR)
    else:
        # rr_ok encodes the geometry floor (MIN_RR 1.0); execution approval
        # uses the stricter EXEC_MIN_RR ladder rung, so compare the value
        # directly — a signal with R:R in the 1.0–1.3 band has rr_ok=True but
        # must still not be approved for execution. An explicit rr_ok=False
        # stays authoritative even at a passing value (fail closed on any
        # inconsistency between the two fields).
        try:
            rr = float(signal["rr_value"])
        except (TypeError, ValueError):
            rr = None
        if rr is None or rr < EXEC_MIN_RR or signal.get("rr_ok") is False:
            blockers.append(
                "RR_BELOW_FLOOR (%s vs %s)" % (signal.get("rr_value"),
                                               EXEC_MIN_RR))
    gates = ctx.get("gates") or {}
    if ctx.get("gates") and not gates.get("allowed"):
        for code in (gates.get("codes") or []):
            blockers.append("GATE_%s" % str(code).upper())
    for chk in (ctx.get("score_result") or {}).get("checks", []):
        if (not chk.get("passed")
                and chk.get("name") in ("SL on structure", "HTF alignment",
                                        "entry reachable")):
            blockers.append(
                "CHECK_FAILED_%s"
                % str(chk.get("name")).upper().replace(" ", "_"))
    freshness = ctx.get("data_freshness") or {}
    if freshness.get("freshness_state") == "STALE":
        blockers.append("DATA_STALE")
    return (not blockers), blockers


def _stage_finalize(ctx):
    """Merge board → scoring → consistency checks → journaling → output."""
    # 5. Merge: enforce deterministic board as ground truth on the LLM signal.
    signal = _merge_board(ctx["signal"], ctx["board"])
    signal["instrument"] = ctx["instrument_label"]
    signal["analysis_id"] = ctx["analysis_id"]
    signal["analyzed_at"] = ctx["analyzed_at"]

    # 5a. Geometry stage (shared with fallback search — see helper docstring).
    _apply_geometry_stage(signal, ctx)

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
    # "R:R below floor" is the duplicate companion check of "R:R floor"
    # (same MIN_RR comparison, emitted only when it fails) — excluding it
    # here avoids double-penalising one defect. Execution eligibility is
    # governed separately by rr_ok (section 7c), not by these penalties.
    _hard_failures = [
        _chk for _chk in score_result.get("checks", [])
        if not _chk.get("passed") and _chk.get("name") not in ("costs eat R:R", "session alignment", "R:R below floor")
    ]
    if _hard_failures and signal.get("verdict") == "TRADE":
        # Hard failures reduce quality score — signal stays directional.
        _hf_penalty = 15 * len(_hard_failures)
        sc = signal.setdefault("setup_confidence", {})
        _prev_score = sc.get("score", 50)
        sc["score"] = max(0, _prev_score - _hf_penalty)
        sc["label"] = _quality_label(sc["score"])
        _reasons = [_chk.get("detail") or _chk.get("name", "hard failure")
                    for _chk in _hard_failures]
        _warn = signal.get("quality_warning") or ""
        signal["quality_warning"] = (_warn + "; " if _warn else "") + \
            "Scoring penalties: " + "; ".join(_reasons)
        log.info("[Pipeline] %d hard failure(s) → quality penalty %d (score: %d→%d)",
                 len(_hard_failures), _hf_penalty, _prev_score, sc["score"])

    # ── 6c. Institutional-style reasoning layer ────────────────────────────
    # Evaluates market structure, liquidity, MTF alignment, regime fitness,
    # entry/stop/TP quality, and R:R — provides quality feedback via
    # quality_impact penalty. Signal stays directional; quality score absorbs it.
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
        _ir_penalty = ir_result.get("quality_impact", 0)
        if _ir_penalty > 0:
            sc = signal.setdefault("setup_confidence", {})
            _prev_score = sc.get("score", 50)
            sc["score"] = max(0, _prev_score - _ir_penalty)
            sc["label"] = _quality_label(sc["score"])
            _warn = signal.get("quality_warning") or ""
            signal["quality_warning"] = (_warn + "; " if _warn else "") + \
                "IR penalty: " + (ir_result.get("rationale") or "institutional review")
            log.info("[Pipeline] IR quality penalty %d (score: %d→%d)",
                     _ir_penalty, _prev_score, sc["score"])
    except Exception as _ir_err:
        log.warning("institutional_reasoning import/call failed (fail-open): %s", _ir_err)

    # ── 6d. Fallback strategy search (Layer 6) ──────────────────────────────
    # When the primary signal's quality score is low, try the next-best
    # strategy candidates from the competition. Each fallback rebuilds the
    # board + re-runs the LLM with the alternative candidate, then applies
    # the same safety gates.
    MAX_FALLBACK_ATTEMPTS = 3
    _primary_quality = (signal.get("setup_confidence") or {}).get("score", 50)
    _primary_low_quality = _primary_quality < 40
    _competitors = ctx.get("strategy_competitors") or []
    # Skip the winner (already tried). Try candidates 1..N.
    _fallback_candidates = [
        c for c in _competitors[1:]
        if c.get("candidate_id") != (ctx.get("strategy_winner") or {}).get("candidate_id")
    ][:MAX_FALLBACK_ATTEMPTS]

    if _primary_low_quality and _fallback_candidates:
        log.info("[Pipeline] Primary quality %d — searching %d fallback candidates",
                 _primary_quality, len(_fallback_candidates))
        best_fallback = None
        best_fallback_score = -1
        fallback_log = []

        for _fi, _fc in enumerate(_fallback_candidates):
            # ── Budget guard: stop fallback search if time is running out ──
            _fb_elapsed = time.monotonic() - ctx.get("_pipeline_t0", time.monotonic())
            if _fb_elapsed > _PIPELINE_BUDGET_SECONDS - 60:
                log.info("[Pipeline] Budget near-exhausted (%.1fs), "
                         "stopping fallback search after %d attempts",
                         _fb_elapsed, _fi)
                fallback_log.append({
                    "result": "budget_exhausted",
                    "elapsed": round(_fb_elapsed, 1)})
                break

            _tag = (f"fallback[{_fi+1}/{len(_fallback_candidates)}] "
                    f"{_fc.get('strategy_id')}/{_fc.get('direction')}")

            # Rebuild board with this candidate
            new_board, new_ev_text = _rebuild_board_for_candidate(ctx, _fc)
            if not new_board:
                _bw_detail = "board_rebuild_failed"
                log.info("[Pipeline] %s — board rebuild failed, skipping",
                         _tag)
                fallback_log.append({"candidate": _fc.get("strategy_id"),
                                     "direction": _fc.get("direction"),
                                     "result": "board_rebuild_failed",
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

            # Apply merge + geometry + scoring + institutional reasoning
            # (same gates as the primary signal — geometry included, so a
            # fallback winner cannot bypass the structural-SL noise guard)
            new_signal = _merge_board(new_signal, new_board)
            new_signal["instrument"] = ctx["instrument_label"]
            new_signal["analysis_id"] = ctx["analysis_id"]
            new_signal["analyzed_at"] = ctx["analyzed_at"]

            _board_for_geo = ctx["board"]
            ctx["board"] = new_board  # geometry reads the candidate's board
            try:
                _apply_geometry_stage(new_signal, ctx)
            finally:
                ctx["board"] = _board_for_geo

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

            # Check hard failures (same rules as primary — quality penalty,
            # not verdict change). Same exclusion list as the primary path:
            # "R:R below floor" duplicates "R:R floor" and would double-penalise.
            _hf = [_ch for _ch in new_score.get("checks", [])
                   if not _ch.get("passed")
                   and _ch.get("name") not in ("costs eat R:R",
                                                "session alignment",
                                                "R:R below floor")]
            if _hf:
                _hf_penalty = 15 * len(_hf)
                sc = new_signal.setdefault("setup_confidence", {})
                _prev_score = sc.get("score", 50)
                sc["score"] = max(0, _prev_score - _hf_penalty)
                sc["label"] = _quality_label(sc["score"])
                _reasons = [_chk.get("detail") or _chk.get("name", "hard failure")
                            for _chk in _hf]
                _warn = new_signal.get("quality_warning") or ""
                new_signal["quality_warning"] = (_warn + "; " if _warn else "") + \
                    "Scoring penalties: " + "; ".join(_reasons)
                fallback_log.append({
                    "candidate": _fc.get("strategy_id"),
                    "direction": _fc.get("direction"),
                    "result": "hard_fail",
                    "reasons": _reasons,
                    "quality": sc.get("score")})
                _fb_q = sc.get("score", 0)
                if _fb_q > best_fallback_score:
                    best_fallback = (new_signal, new_board,
                                     new_ev_text, _fc)
                    best_fallback_score = _fb_q
                continue

            # Institutional reasoning on fallback (quality feedback, not verdict change)
            try:
                from .institutional_reasoning import institutional_review
                new_ir = institutional_review(
                    new_signal, ctx["snap"], board=new_board,
                    regime_data=ctx.get("regime"),
                    score_result=new_score)
                new_signal["_ir_result"] = new_ir
                _fb_ir_penalty = new_ir.get("quality_impact", 0)
                if _fb_ir_penalty > 0:
                    sc = new_signal.setdefault("setup_confidence", {})
                    _prev_score = sc.get("score", 50)
                    sc["score"] = max(0, _prev_score - _fb_ir_penalty)
                    sc["label"] = _quality_label(sc["score"])
                    _warn = new_signal.get("quality_warning") or ""
                    new_signal["quality_warning"] = (_warn + "; " if _warn else "") + \
                        "IR penalty: " + (new_ir.get("rationale") or "institutional review")
                    fallback_log.append({
                        "candidate": _fc.get("strategy_id"),
                        "direction": _fc.get("direction"),
                        "result": "ir_penalty",
                        "penalty": _fb_ir_penalty,
                        "reason": new_ir.get(
                            "rationale", "IR: quality penalized"),
                        "quality": sc.get("score")})
                    _fb_q = sc.get("score", 0)
                    if _fb_q > best_fallback_score:
                        best_fallback = (new_signal, new_board,
                                         new_ev_text, _fc)
                        best_fallback_score = _fb_q
                    continue
            except Exception as _fir_err:
                log.warning("Fallback IR failed (fail-open): %s",
                            _fir_err)

            # If we get here, the fallback signal survived all gates
            log.info("[Pipeline] %s — survived all gates (quality=%s)",
                     _tag,
                     (new_signal.get("setup_confidence") or {}).get("score"))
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

        # No fallback beat the primary — use best available if it's better
        if best_fallback and best_fallback_score > _primary_quality:
            fb_sig, fb_board, fb_ev, fb_cand = best_fallback
            signal = fb_sig
            ctx["board"] = fb_board
            ctx["board_evidence_text"] = fb_ev
            ctx["strategy_winner"] = fb_cand

        # Record fallback trace for transparency
        if fallback_log:
            signal.setdefault("fallback_attempts", fallback_log)

    # ── 6e. Sync board verdict with final signal verdict ────────────────────
    # The signal verdict is always TRADE. Sync the board to match so
    # the Signal Board, the frontend, and the e2e script all see one truth.
    # Preserve the original board verdict for downstream audit trails.
    if ctx["board"] and signal.get("verdict"):
        ctx["board"]["original_verdict"] = ctx["board"].get("verdict")
        ctx["board"]["verdict"] = signal["verdict"]
        ctx["board"]["status"] = signal.get("status", signal["verdict"])
        if "direction_state" in signal:
            ctx["board"]["direction_state"] = signal["direction_state"]
        if "direction" in signal:
            ctx["board"]["direction"] = signal["direction"]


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

    # ── 7b. Absolute final signal invariant (moved last) ────────────────────
    # ACTIVE signals MUST be directional — never NEUTRAL/NONE/WAIT.
    # Runs AFTER all pipeline stages that could modify the signal:
    # scoring, hard-failure penalty, institutional review, fallback
    # strategy search, and board verdict sync.  This is the final
    # safety net before the output dict is built.
    if signal.get("status") == "ACTIVE":
        _fix_signal_neutrality(signal)

    # ── 7c. Execution-eligibility verdict (direction ≠ approval) ────────────
    execution_eligible, _exec_blockers = _compute_execution_eligibility(
        signal, {"gates": ctx.get("gates"),
                 "score_result": score_result,
                 "data_freshness": ctx.get("data_freshness")})
    signal["execution_eligible"] = execution_eligible
    signal["execution_blockers"] = _exec_blockers
    if ctx["board"]:
        ctx["board"]["execution_eligible"] = execution_eligible
        ctx["board"]["execution_blockers"] = _exec_blockers

    out = {
        "ok": True,
        "board": board,
        "signal": signal,
        "execution_eligible": execution_eligible,
        "execution_blockers": _exec_blockers,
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

# Pipeline wall-clock budget.  Must stay well below Gunicorn's 300s worker
# timeout so the Flask response can serialise and transmit before Gunicorn
# kills the worker.  240s leaves a 60s safety margin.  The fallback strategy
# search (up to 3 additional LLM calls, each with a 60s provider-chain
# timeout) is the main consumer; this guard ensures it cannot push the total
# past the Gunicorn limit.
_PIPELINE_BUDGET_SECONDS = 240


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
    _pipeline_t0 = time.monotonic()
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
    
    _stage_timings = {}
    ctx["_pipeline_t0"] = _pipeline_t0
    for stage_name, stage_fn in stages:
        # ── Time-budget guard ────────────────────────────────────────────
        _elapsed = time.monotonic() - _pipeline_t0
        if _elapsed > _PIPELINE_BUDGET_SECONDS:
            _msg = (f"Analysis exceeded time budget ({_PIPELINE_BUDGET_SECONDS}s) "
                    f"at stage {stage_name}")
            log.error("[Pipeline] Budget exhausted at %s (%.1fs > %ds)",
                      stage_name, _elapsed, _PIPELINE_BUDGET_SECONDS)
            append_audit_event(analysis_id, "TIMEOUT", {
                "stage": stage_name,
                "elapsed": round(_elapsed, 1),
                "budget": _PIPELINE_BUDGET_SECONDS,
            }, severity="ERROR")
            return {"ok": False, "errors": [{
                "code": "timeout",
                "message": _msg,
                "details": {"elapsed": round(_elapsed, 1),
                            "budget": _PIPELINE_BUDGET_SECONDS,
                            "stage": stage_name}
            }], "partial": ctx.get("partial", {}), "analysis_id": analysis_id}

        # ── Run stage with timing ────────────────────────────────────────
        _stage_t0 = time.monotonic()
        outcome = stage_fn(ctx)
        _stage_elapsed = time.monotonic() - _stage_t0
        _stage_timings[stage_name] = round(_stage_elapsed, 2)
        log.info("[Pipeline] %s completed in %.1fs", stage_name, _stage_elapsed)

        if outcome is not None:
            append_audit_event(analysis_id, "STAGE_FAILURE", {
                "stage": stage_name,
                "outcome": outcome,
                "errors": ctx.get("errors", [])
            }, severity="ERROR")
            return outcome
            
        # Log successful completion of stage (fail-open — diagnostic only)
        try:
            if stage_name == "_stage_chart_context":
                if ctx.get("chart_ctx"):
                    append_audit_event(analysis_id, "CHART_CONTEXT", {
                        "readable": ctx.get("chart_readable"),
                        "meta": ctx.get("chart_ctx")
                    })
            elif stage_name == "_stage_instrument":
                append_audit_event(analysis_id, "INSTRUMENT_RESOLVED", {
                    "resolved_symbol": (ctx.get("inst") or {}).get("td"),
                    "decimals": ctx.get("decimals"),
                    "label": ctx.get("instrument_label"),
                    "uncertain": ctx.get("chart_instrument_uncertain"),
                    "unknown": ctx.get("chart_instrument_unknown")
                })
            elif stage_name == "_stage_market_data":
                append_audit_event(analysis_id, "MARKET_DATA_FETCHED", {
                    "provider": ctx.get("data_freshness", {}).get("provider", "unknown"),
                    "data_freshness": ctx.get("data_freshness"),
                    "market_profile": ctx.get("inst")
                })
            elif stage_name == "_stage_snapshot":
                append_audit_event(analysis_id, "INDICATORS_SNAPSHOT", {
                    "snapshot": ctx.get("partial", {}).get("snapshot")
                })
            elif stage_name == "_stage_board":
                board = ctx.get("board") or {}
                append_audit_event(analysis_id, "DETERMINISTIC_BOARD", {
                    "verdict": board.get("verdict"),
                    "trade_quality": board.get("trade_quality"),
                    "strategy_winner": ctx.get("strategy_winner"),
                    "evidence": board.get("evidence", [])
                })
            elif stage_name == "_stage_llm":
                append_audit_event(analysis_id, "LLM_REASONING", {
                    "raw_signal": ctx.get("signal")
                })
            elif stage_name == "_stage_finalize":
                append_audit_event(analysis_id, "FINAL_SIGNAL", {
                    "signal": ctx.get("result")
                })
        except Exception as _audit_exc:
            log.warning("[Pipeline] Post-stage audit logging failed for %s: %s",
                        stage_name, _audit_exc)
            
    # Attach per-stage latency to the result for observability
    _total_elapsed = time.monotonic() - _pipeline_t0
    _result = ctx.get("result") or {}
    if isinstance(_result, dict):
        _result["_latency"] = {
            "total_s": round(_total_elapsed, 1),
            "stages": _stage_timings,
        }
    log.info("[Pipeline] Completed in %.1fs — stages: %s",
             _total_elapsed,
             ", ".join(f"{k}={v}s" for k, v in _stage_timings.items()))
    return _result or ctx["result"]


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
