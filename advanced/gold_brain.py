import json
import logging
import uuid
import time
from datetime import datetime, timezone

from .errors import AdvError, error_envelope
from .market import resolve_instrument, market_context
from .snapshot import build_indicator_snapshot, _compact_for_prompt
from .board import compute_board, board_as_evidence, _neutral_board
from .board_levels import display_decimals
from .confluence import fundamental_confluence
from .intraday import hold_horizon_hours
from .gates import evaluate_gates
from .providers import chat_completion
from .trade_engine import (
    _validate_llm_response,
    _normalize_numbers,
    _validate_signal,
    _SIGNAL_TOOL
)
from .pipeline import (
    _fix_signal_neutrality,
    _compute_execution_eligibility
)
from .scoring import score_signal
from .lifecycle import enrich_signal
from .merge import merge_board
from .board import _quality_label
from .replay import append_audit_event

from .gold_brain_db import save_gold_brain_signal, get_relevant_gold_brain_lessons
from .request_guard import SlidingWindowRateLimiter, RequestDedupe

log = logging.getLogger("advanced.gold_brain")

# Dedicated rate limiter and request deduplicator for Advanced Gold Brain
gold_brain_rate_limiter = SlidingWindowRateLimiter(max_requests=10, window_seconds=60)
gold_brain_dedupe = RequestDedupe(cache_seconds=30, wait_seconds=45)

_GOLD_BRAIN_SIGNAL_TOOL = {
    "type": "function",
    "function": {
        "name": "produce_gold_brain_signal",
        "description": "Emit the professional analysis signal for XAUUSD. ALWAYS select a direction (LONG or SHORT) — never return WAIT.",
        "parameters": _SIGNAL_TOOL["function"]["parameters"]
    }
}

def _extract_gold_brain_signal(data):
    """Extract tool arguments from produce_gold_brain_signal call."""
    choices = data.get("choices") or []
    if not choices:
        raise AdvError("LLM returned no choices — cannot reason.")
    msg = choices[0].get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    for call in tool_calls:
        if (call.get("function") or {}).get("name") == "produce_gold_brain_signal":
            args = (call.get("function") or {}).get("arguments")
            try:
                return json.loads(args)
            except (TypeError, ValueError) as e:
                raise AdvError(f"LLM returned unparseable signal JSON: {e}")
    content = msg.get("content") or ""
    content = content.strip()
    if content.startswith("{") and "verdict" in content:
        try:
            return json.loads(content)
        except ValueError:
            pass
    raise AdvError("LLM did not emit a produce_gold_brain_signal tool call.")

def _gold_brain_system_prompt(instrument="XAU/USD", fundamental_text=None, memory_context=None):
    fundamental_section = ""
    if fundamental_text:
        fundamental_section = f"""
## Fundamental / news context (REAL calendar — do not invent events)
{fundamental_text}
Only the events above are real. Your fundamental_reasons must be grounded in
this calendar data. When this section lists nothing, say the fundamentals are
quiet rather than inventing a reason.
"""

    prompt = f"""You are an experienced institutional Gold (XAUUSD) trader feeding a
human-facing "Advanced Gold Brain" dashboard. You reason independently from market
evidence and produce ONE honest, structured signal.

{fundamental_section}

## Your Task
Analyze the market evidence below and form your own trading thesis for XAUUSD. You have:
1. INDICATOR SNAPSHOT — deterministic technical data (structure, EMAs, RSI,
   ATR, FVGs, order blocks, liquidity, key levels)
2. EVIDENCE VOTE — 18 independent evidence sources with weights and directions
3. BOARD ASSESSMENT — one deterministic perspective (treat as INPUT, not
   authority — it may be right or wrong)
4. TRADING KNOWLEDGE — concepts and risk rules to reason from

## Mandatory Reasoning Steps (complete ALL before emitting the tool call)

Step 1 — MARKET REGIME: You MUST fill market_regime with exactly ONE of:
  TRENDING | RANGING | RETRACEMENT | REVERSAL | BREAKOUT
  Explain what the regime is and which timeframe drives it.

Step 2 — CONCEPTS: List ALL relevant trading concepts you see (FVG, order block,
   liquidity sweep, session model, SMT divergence, EMA structure, etc.) in
   concepts_used. An empty list means you did not look — fill it.

Step 3 — CONFLUENCE: Count how many concepts point the same direction.
   Strong setups need 3+ concepts aligned. Low confluence = honest but lower quality score.

Step 4 — BOARD EVALUATION: Read the Board Assessment carefully. Then state:
   "Board says [DIRECTION] because [REASONS]. I [AGREE/PARTIALLY AGREE/DISAGREE]
   because [YOUR INDEPENDENT REASONING]." This goes in board_explanation.
   board_agreement must match your explanation.

Step 5 — THESIS: Write a 1-3 sentence thesis in the thesis field. State your
   directional bias, the key levels, and your conviction. An empty thesis
   means you did not reason — it is not acceptable.

Step 6 — TRADE GEOMETRY (only if bias is bullish or bearish):
   - entry_zone: the exact price level for entry (FVG CE, OB boundary, key level)
   - stop_loss: the FIRST risk-management exit — a tight structural stop.
     LONG: the closest key level or swing low BELOW entry (typically within
     0.5-1.5 ATR). SHORT: the closest key level or swing high ABOVE entry.
     This is your "if wrong, exit here" level.
   - invalidation: the level that COMPLETELY VOIDs the trade thesis. This is
     ALWAYS further from entry than stop_loss.
     LONG: below stop_loss. SHORT: above stop_loss.
     CRITICAL: invalidation ≠ stop_loss.
   - target_1, target_2, target_3: real structural targets (opposing liquidity,
     key levels, HTF structure). Do NOT invent targets to improve R:R.
   - Calculate the R:R ratio from entry to stop_loss vs entry to target_1.

Step 7 — DECISION:
   ALWAYS select a direction (LONG or SHORT). Choose the direction with
   the strongest evidence from ALL available data.
   verdict = TRADE always. Direction = LONG or SHORT based on evidence.
   The user sees your honest quality score — never inflate it.
   If conditions are truly weak, set a quality_warning explaining why.

## Hard Rules (code-enforced)
- thesis MUST be non-empty — write what you believe about this market RIGHT NOW
- market_regime MUST be exactly one of: TRENDING, RANGING, RETRACEMENT, REVERSAL, BREAKOUT
- concepts_used MUST list at least 2 concepts — empty list is not acceptable
- confidence MUST match setup_confidence: if setup score is High (70+), confidence
  must be HIGH; if setup score is Low (<40), confidence must be LOW
- board_explanation MUST state what the board says and why you agree/disagree
- Entry must be at a real structural level
- stop_loss is the TIGHT risk-management exit; invalidation is the BROADER structural level.
- verdict must always be TRADE. Direction is LONG or SHORT. Be honest about quality.
"""
    if memory_context:
        prompt += f"""

## ADVANCED GOLD BRAIN MEMORY (contextual learning history)
{memory_context}

Use these past lessons to inform your current decision. Learn from historical failures and successes under similar regimes and sessions."""

    return prompt

def _gold_brain_user_content(snapshot_text, board_evidence_text, knowledge_text, user_note):
    parts = []
    if snapshot_text:
        parts.append(f"=== INDICATOR SNAPSHOT (XAUUSD) ===\n{snapshot_text}")
    if board_evidence_text:
        parts.append(f"=== BOARD ASSESSMENT ===\n{board_evidence_text}")
    if knowledge_text:
        parts.append(f"=== TRADING KNOWLEDGE ===\n{knowledge_text}")
    if user_note:
        parts.append(f"=== ANALYST NOTE ===\n{user_note}")
    parts.append("Produce the Gold Brain signal now via the tool call.")
    return "\n\n".join(parts)

def run_gold_brain_analysis(*, user_note="", parent_signal_num=None):
    """Run a full Advanced Gold Brain analysis cycle for XAUUSD ONLY."""
    t0 = time.monotonic()
    analysis_id = uuid.uuid4().hex[:12]
    analyzed_at = datetime.now(timezone.utc).isoformat()
    
    log.info("[Gold Brain] Starting analysis %s (parent_signal=%s)", analysis_id, parent_signal_num)
    
    # Force lock to XAUUSD
    instrument_name = "XAU/USD"
    inst = resolve_instrument(instrument_name)
    decimals = inst["decimals"]
    
    append_audit_event(analysis_id, "USER_REQUEST", {
        "instrument": instrument_name,
        "user_note": user_note,
        "parent_signal_num": parent_signal_num
    })
    
    # 2. Fetch XAUUSD market data
    try:
        frames, quote, warnings = market_context(symbol=inst["td"])
    except Exception as e:
        log.error("[Gold Brain] market_data fetch failed: %s", e)
        return {"ok": False, "errors": [{"code": "market_data_error", "message": f"Failed to retrieve market data for XAUUSD: {e}"}]}
        
    try:
        h1_df = frames.get("1h", {}).get("df")
        price_now = float(h1_df["Close"].iloc[-1])
    except Exception:
        price_now = quote.get("price", 0.0) if isinstance(quote, dict) else (quote or 0.0)
    decimals = display_decimals(price_now, decimals)
    
    # 3. Indicator snapshot & Safety Gates
    snap = build_indicator_snapshot(frames, quote, decimals=decimals)
    snapshot_text = _compact_for_prompt(snap)
    
    gates = evaluate_gates(snap, inst)
    
    # Fetch fundamental context
    from .fundamentals import fundamental_context, context_for_prompt
    fundamental = fundamental_context()
    fundamental_text = context_for_prompt(fundamental)
    
    # 4. Compute deterministic Signal Board
    board = compute_board(
        snap, instrument=inst["label"],
        quote=quote, decimals=decimals,
        warnings=warnings or [],
        symbol=inst["td"],
        instrument_adapted=True,
        strategy_winner=None
    )
    
    # Check gates allowed: if blocked, force neutral board
    if board and not gates.get("allowed"):
        reason = "; ".join(gates.get("reasons") or []) or "Market is blocked."
        board["blocked"] = True
        board["blocked_reason"] = reason
        board["wait_reason"] = reason
        
    # Fundamental confluence
    tf = snap.get("chart_timeframe")
    hh = hold_horizon_hours(tf)
    conf = fundamental_confluence(fundamental, hold_horizon_hours=hh, symbol=inst["td"])
    if board and conf.get("penalty"):
        q = max(0, board.get("trade_quality", 0) - conf["penalty"])
        board["trade_quality"] = q
        board["quality_label"] = _quality_label(q)
        board["penalties"] = board.get("penalties") or []
        board["penalties"].extend(conf["reasons"])
    if board:
        board["confluence"] = conf
        
    board_evidence_text = board_as_evidence(board) if board else ""
    
    # 5. Retrieve Contextually Relevant Brain Memory
    current_regime = snap.get("structure", {}).get("1h", {}).get("regime", "UNKNOWN")
    current_session = snap.get("current_session", "London")
    current_bias = board.get("direction_state", "neutral") if board else "neutral"
    
    memory_context = get_relevant_gold_brain_lessons({
        "regime": current_regime,
        "session": current_session,
        "bias": current_bias
    }, limit=6)
    
    # 6. GoldBot Advanced Brain - call LLM
    from .knowledge import brain_knowledge_context
    knowledge_text = brain_knowledge_context()
    
    system = _gold_brain_system_prompt(instrument=inst["label"],
                                       fundamental_text=fundamental_text,
                                       memory_context=memory_context)
    user_content = _gold_brain_user_content(
        snapshot_text=snapshot_text,
        board_evidence_text=board_evidence_text,
        knowledge_text=knowledge_text,
        user_note=user_note
    )
    
    # Surface the token budget in system prompt
    total_chars = len(system) + len(user_content) + 5500
    system = f"{system}\n\nToken budget info: system + user content ≈ {total_chars // 4} tokens. Max output is 4000 tokens."
    
    try:
        data, provider_name, model = chat_completion(
            system, user_content,
            tools=[_GOLD_BRAIN_SIGNAL_TOOL],
            tool_choice={"type": "function", "function": {"name": "produce_gold_brain_signal"}},
            max_tokens=4000
        )
    except Exception as e:
        log.error("[Gold Brain] LLM chat_completion failed: %s", e)
        return {"ok": False, "errors": [{"code": "llm_error", "message": f"LLM reasoning failed: {e}"}]}
        
    # Extract & Validate LLM output
    try:
        _validate_llm_response(data)
        sig = _extract_gold_brain_signal(data)
        sig = _normalize_numbers(sig)
        sig = _validate_signal(sig)
    except Exception as e:
        log.error("[Gold Brain] Signal extraction/validation failed: %s", e)
        return {"ok": False, "errors": [{"code": "signal_validation_error", "message": f"LLM output validation failed: {e}"}]}
        
    # Initialize default verdict/bias/status
    sig["verdict"] = "TRADE"
    if sig.get("bias") not in ("long", "short"):
        sig["bias"] = "long"
    sig["status"] = "ACTIVE"



    # Capture provenance boundary coordinates (post-validation/pre-geometry)
    sig.setdefault("_trace", {})["post_validation_pre_geometry_proposal"] = {
        "entry_zone": sig.get("entry_zone"),
        "stop_loss": sig.get("stop_loss"),
        "invalidation": sig.get("invalidation"),
        "target_1": sig.get("target_1"),
        "target_2": sig.get("target_2"),
        "target_3": sig.get("target_3"),
        "reward_risk": sig.get("reward_risk")
    }

    # 7. Merge Board and Signal (LLM output)
    sig = merge_board(sig, board)

    # 7. Geometry Engine V2 validation & repair
    try:
        from .geometry_engine import build_geometry
        from .geometry_intelligence import validate_and_repair
        
        geo_result, geo_issues, geo_trace = build_geometry(sig, snap, board)
        if geo_result:
            for field in ("entry_zone", "stop_loss", "invalidation", "target_1", "target_2", "target_3", "reward_risk", "rr_value", "rr_ok", "exec_rr_ok", "entry_kind", "quality_downgrade"):
                if geo_result.get(field) is not None:
                    sig[field] = geo_result[field]
            sig.setdefault("_trace", {})["geometry_engine"] = geo_trace
            sig.setdefault("_trace", {})["geometry_issues"] = geo_issues
            
            sig, intel_issues, intel_repaired = validate_and_repair(sig, snap, board)
            if intel_issues:
                sig.setdefault("_trace", {})["geometry_intel_issues"] = intel_issues
            if intel_repaired:
                sig.setdefault("_trace", {})["geometry_repaired"] = True
    except Exception as geo_err:
        log.warning("[Gold Brain] Geometry engine failed (fail-open): %s", geo_err)
        
    # 8. Deterministic safety gates / Scoring
    enrich_signal(sig, board, snap, gates=gates, fundamental=fundamental, confluence=conf)
    score_result = score_signal(sig, snap)
    
    # Adjust score if there are hard failures
    _hard_failures = [
        chk for chk in score_result.get("checks", [])
        if not chk.get("passed") and chk.get("name") not in ("costs eat R:R", "session alignment", "R:R below floor")
    ]
    if _hard_failures:
        _hf_penalty = 15 * len(_hard_failures)
        sc = sig.setdefault("setup_confidence", {})
        _prev_score = sc.get("score", 50)
        sc["score"] = max(0, _prev_score - _hf_penalty)
        sc["label"] = _quality_label(sc["score"])
        _reasons = [chk.get("detail") or chk.get("name", "hard failure") for chk in _hard_failures]
        _warn = sig.get("quality_warning") or ""
        sig["quality_warning"] = (_warn + "; " if _warn else "") + "Scoring penalties: " + "; ".join(_reasons)

    # Enforce quality/R:R/targets validation and route to WAIT if needed
    from .lifecycle import validate_and_route_wait
    validate_and_route_wait(sig, board, snap, gates=gates)

    # 9. Final Freshness Validation & Execution pre-screening
    execution_eligible, _exec_blockers = _compute_execution_eligibility(
        sig, {"gates": gates, "score_result": score_result, "data_freshness": snap.get("data_freshness")}
    )
    # Strict Signal-Only mode enforcement
    sig["execution_eligible"] = False
    sig["execution_blockers"] = _exec_blockers + ["SIGNAL_ONLY_MODE"]
    # Sync board to signal verdict and canonical coordinates
    if board:
        board["verdict"] = sig["verdict"]
        board["status"] = sig["status"]
        board["execution_eligible"] = False
        board["execution_blockers"] = sig["execution_blockers"]
        if "direction_state" in sig:
            board["direction_state"] = sig["direction_state"]
        if "direction" in sig:
            board["direction"] = sig["direction"]
        for field in ("entry_zone", "stop_loss", "invalidation", "target_1", "target_2", "target_3", "reward_risk", "rr_value", "rr_ok", "exec_rr_ok", "entry_kind", "entry_note"):
            board[field] = sig.get(field)

    # Enforce neutrality on active signals
    if sig["status"] == "ACTIVE":
        _fix_signal_neutrality(sig)



    sig["_meta"] = {
        "model": model,
        "provider": provider_name,
        "generated_at": analyzed_at
    }
    
    out = {
        "ok": True,
        "board": board,
        "signal": sig,
        "execution_eligible": False,
        "execution_blockers": sig["execution_blockers"],
        "score": {
            "score": score_result["score"],
            "label": score_result["label"],
            "ok": score_result["ok"],
            "checks": score_result["checks"]
        },
        "snapshot": {
            "live_price": snap.get("live_price"),
            "sources": snap.get("sources"),
            "structure_1h": (snap.get("structure", {}).get("1h") or {}).get("regime"),
            "structure_4h": (snap.get("structure", {}).get("4h") or {}).get("regime"),
            "session": snap.get("current_session")
        },
        "warnings": warnings,
        "gates": gates,
        "analysis_id": analysis_id,
        "analyzed_at": analyzed_at
    }
    
    # Clean NaN / Infinities
    from .pipeline import clean_nan_values
    out = clean_nan_values(out)
    
    # 10. Immutable Persistence (Save to gold_brain_signals)
    signal_num = save_gold_brain_signal(out["signal"], parent_signal_num=parent_signal_num)
    out["signal_num"] = signal_num
    out["journaled"] = signal_num is not None
    # 11. Append audit snapshot event containing final coordinates
    append_audit_event(analysis_id, "FINAL_SIGNAL", {
        "final_signal": {
            "bias": sig.get("bias"),
            "entry_zone": sig.get("entry_zone"),
            "stop_loss": sig.get("stop_loss"),
            "invalidation": sig.get("invalidation"),
            "target_1": sig.get("target_1"),
            "target_2": sig.get("target_2"),
            "target_3": sig.get("target_3"),
            "reward_risk": sig.get("reward_risk")
        }
    })

    return out
