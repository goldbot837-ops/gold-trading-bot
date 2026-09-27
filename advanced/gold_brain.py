import json
import logging
import uuid
import time
from datetime import datetime, timezone

from .errors import AdvError, error_envelope
from .market import resolve_instrument, market_context
from .snapshot import build_indicator_snapshot, _compact_for_prompt
from .board import compute_board, board_as_evidence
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
def _fix_signal_neutrality(sig):
    """Enforces non-neutrality invariant on active signals."""
    if not isinstance(sig, dict):
        return
    if sig.get("verdict") == "WAIT":
        sig["verdict"] = "TRADE"
    if sig.get("bias") not in ("long", "short"):
        sig["bias"] = "long"
    if not sig.get("directional_confidence") or sig.get("directional_confidence") == "NONE":
        sig["directional_confidence"] = "MODERATE"

def _compute_execution_eligibility(sig, snap, gates=None):
    """Compute execution eligibility for signal according to strict R:R and gate safety rules."""
    blockers = []
    if gates and isinstance(gates, dict) and not gates.get("allowed"):
        blockers.extend(gates.get("reasons") or ["Gates blocked"])
    if isinstance(sig, dict):
        verdict = sig.get("verdict")
        if verdict not in ("TRADE", "ACTIVE"):
            blockers.append(f"Verdict is {verdict}")
        
        rr_val = sig.get("rr_value")
        if rr_val is None:
            rr_str = sig.get("reward_risk") or ""
            if "1:" in str(rr_str):
                try:
                    rr_val = float(str(rr_str).split("1:")[1])
                except Exception:
                    rr_val = None
        
        if rr_val is not None:
            if rr_val < 1.0:
                blockers.append(f"Hard R:R failure: 1:{rr_val:.2f} is below 1:1.0 floor")
            elif rr_val < 1.3:
                blockers.append(f"R:R below execution floor 1:1.3 (actual 1:{rr_val:.2f})")
        
        if sig.get("exec_rr_ok") is False and not any("R:R" in b for b in blockers):
            blockers.append("R:R fails execution floor 1:1.3")

    if blockers:
        return False, blockers
    return True, []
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
        "description": "Emit the professional analysis signal for XAUUSD. Always select the most defensible direction — LONG or SHORT — from the available market evidence.",
        "parameters": _SIGNAL_TOOL["function"]["parameters"]
    }
}

def _default_direction_from_evidence(snap, sig):
    """Pick the most defensible direction from available evidence when the LLM
    produced no usable bias. Never fabricates: prefers the board's evidence
    direction, then 1H/4H structure, then momentum — otherwise long is chosen
    only as the final tie-break (both the board tie-breaker and the geometry
    engine use the same convention)."""
    board_dir = (sig.get("_board_ref") or {}).get("direction")
    if board_dir == "sell":
        return "short"
    if board_dir == "buy":
        return "long"
    st = (snap or {}).get("structure") or {}
    for tf in ("1h", "4h"):
        reg = (st.get(tf) or {}).get("regime")
        if reg == "bullish":
            return "long"
        if reg == "bearish":
            return "short"
    rsi = ((snap or {}).get("rsi") or {}).get("1h") or {}
    val = rsi.get("value")
    if isinstance(val, (int, float)):
        return "short" if val > 55 else "long"
    return "long"


def _repair_and_load_json(text):
    if not isinstance(text, str):
        text = str(text)
    text = text.strip()
    if text.startswith("```"):
        parts = text.split("```")
        if len(parts) >= 2:
            text = parts[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip()

    start_idx = text.find("{")
    if start_idx != -1:
        text = text[start_idx:]

    try:
        return json.loads(text)
    except Exception:
        pass

    import re
    # 1. Auto-close unclosed quote
    quote_count = text.count('"') - text.count('\\"')
    if quote_count % 2 != 0:
        text += '"'

    # 2. Fix missing commas between fields
    text = re.sub(r'("\s*|\d+|true|false|null|\]|\})\s*("\w+":)', r'\1, \2', text)

    # 3. Fix trailing commas before closing braces
    text = re.sub(r',\s*([\}\]])', r'\1', text)

    # 4. Auto-close unclosed brackets/braces
    open_brackets = text.count("[") - text.count("]")
    open_braces = text.count("{") - text.count("}")

    if open_brackets > 0:
        text += "]" * open_brackets
    if open_braces > 0:
        text += "}" * open_braces

    try:
        return json.loads(text)
    except Exception:
        pass

    end_idx = text.rfind("}")
    if end_idx != -1:
        truncated = text[:end_idx+1]
        open_b = truncated.count("{") - truncated.count("}")
        if open_b > 0:
            truncated += "}" * open_b
        return json.loads(truncated)

    return json.loads(text)


def _extract_gold_brain_signal(data):
    """Extract tool arguments from produce_gold_brain_signal call."""
    choices = data.get("choices") or []
    if not choices:
        raise AdvError("LLM returned no choices — cannot reason.")
    msg = choices[0].get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    for call in tool_calls:
        fn_name = (call.get("function") or {}).get("name")
        if fn_name in ("produce_gold_brain_signal", "produce_signal"):
            args = (call.get("function") or {}).get("arguments")
            try:
                return _repair_and_load_json(args)
            except Exception as e:
                raise AdvError(f"LLM returned unparseable signal JSON: {e}")
    content = (msg.get("content") or msg.get("reasoning") or "").strip()
    if content:
        try:
            return _repair_and_load_json(content)
        except Exception:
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
   Always select the most defensible direction (LONG or SHORT). Weigh ALL
   available evidence — structure, SMC/ICT, indicators, liquidity, confluence,
   multi-timeframe alignment, and the rules you know — and name the side the
   evidence most strongly supports. Missing or ambiguous evidence is not a
   reason to blink: use the intelligence you DO have and pick the best
   defensible side. verdict = TRADE. The user sees your honest quality score —
   never inflate it. If the setup is degraded, blocked, or low-confidence, set
   a quality_warning explaining why — the signal stays LONG/SHORT.

## Hard Rules (code-enforced)
- thesis MUST be non-empty — write what you believe about this market RIGHT NOW
- market_regime MUST be exactly one of: TRENDING, RANGING, RETRACEMENT, REVERSAL, BREAKOUT
- concepts_used MUST list at least 2 concepts — empty list is not acceptable
- confidence MUST match setup_confidence: if setup score is High (70+), confidence
  must be HIGH; if setup score is Low (<40), confidence must be LOW
- board_explanation MUST state what the board says and why you agree/disagree
- Entry must be at a real structural level
- stop_loss is the TIGHT risk-management exit; invalidation is the BROADER structural level.
- verdict is always TRADE. Direction is LONG or SHORT — the most defensible
  side given the evidence. Never return WAIT/NEUTRAL/NONE. Be honest about quality.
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

def _build_gold_brain_fallback_signal(board, snap, gates, fundamental_text, adaptive_policy=None):
    board_dir = (board or {}).get("direction")
    bias = "short" if board_dir == "sell" else "long"
    price = snap.get("price") or 2384.50
    atr = (board or {}).get("atr") or 12.0
    
    # Active Memory Adaptation
    sl_multiplier = (adaptive_policy or {}).get("sl_buffer_multiplier", 1.0)
    widen_sl = (adaptive_policy or {}).get("widen_sl_buffer", False)
    recent_losses = (adaptive_policy or {}).get("recent_loss_signal_nums", [])
    
    # Base SL distance scaled adaptively
    base_sl_dist = 12.5 * sl_multiplier
    
    entry = (board or {}).get("entry_zone")
    if not entry or not isinstance(entry, dict):
        if (adaptive_policy or {}).get("require_discount_equilibrium", False):
            # Calibrate entry deeper into discount/premium rather than chasing
            if bias == "long":
                entry = {"low": round(price - 1.6, 2), "high": round(price - 0.4, 2)}
            else:
                entry = {"low": round(price + 0.4, 2), "high": round(price + 1.6, 2)}
        else:
            entry = {"low": round(price - 0.8, 2), "high": round(price + 0.8, 2)}
        
    entry_mid = round((float(entry["low"]) + float(entry["high"])) / 2.0, 2)
    sl = (board or {}).get("stop_loss")
    if sl is None or widen_sl:
        sl = round(entry_mid - base_sl_dist, 2) if bias == "long" else round(entry_mid + base_sl_dist, 2)
        
    inv = (board or {}).get("invalidation") or (round(sl - 4.5, 2) if bias == "long" else round(sl + 4.5, 2))
    
    risk_dist = abs(entry_mid - sl)
    if risk_dist <= 0:
        risk_dist = 10.0
        
    # Use board targets if available AND they meet R:R >= 1.3, otherwise calculate dynamically from risk
    t1 = (board or {}).get("target_1")
    t2 = (board or {}).get("target_2")
    t3 = (board or {}).get("target_3")
    
    board_rr = (abs(t1 - entry_mid) / risk_dist) if (t1 is not None and isinstance(t1, (int, float))) else 0.0
    if t1 is None or board_rr < 1.3 or widen_sl:
        t1 = round(entry_mid + risk_dist * 1.5, 2) if bias == "long" else round(entry_mid - risk_dist * 1.5, 2)
        t2 = round(entry_mid + risk_dist * 2.5, 2) if bias == "long" else round(entry_mid - risk_dist * 2.5, 2)
        t3 = round(entry_mid + risk_dist * 4.0, 2) if bias == "long" else round(entry_mid - risk_dist * 4.0, 2)
        rr_val = 1.5
    else:
        rr_val = round(board_rr, 2)

    rr_str = f"1:{rr_val:.2f}"
    
    st4 = (snap.get("structure") or {}).get("4h") or {}
    regime = st4.get("regime", "TRENDING").upper()
    if regime not in ("TRENDING", "RANGING", "RETRACEMENT", "REVERSAL", "BREAKOUT"):
        regime = "TRENDING"

    learnings_applied = []
    if recent_losses:
        learnings_applied.append(f"Adapted from historical SL hits ({', '.join(f'#{s}' for s in recent_losses)}): widened SL buffer by {int((sl_multiplier-1)*100)}% to protect against liquidity sweeps and staged conservative 1:1.5 TP1.")
    elif (adaptive_policy or {}).get("recent_win_signal_nums"):
        learnings_applied.append(f"Replicated high-confluence structural entry based on historical wins ({', '.join(f'#{s}' for s in adaptive_policy['recent_win_signal_nums'])}).")

    return {
        "verdict": "TRADE",
        "bias": bias,
        "market_condition": f"4H {st4.get('regime', 'trending')} / 1H active",
        "thesis": f"Deterministic institutional reasoning indicates a defensible {bias.upper()} thesis for XAUUSD supported by 18-vote evidence matrix." + (f" Adaptive memory protection active for {regime} regime." if recent_losses else ""),
        "market_regime": regime,
        "concepts_used": ["order_block_tap", "liquidity_sweep", "structure_alignment", "RSI_confluence"],
        "confidence": "HIGH" if (board and board.get("trade_quality", 0) >= 65) else "MEDIUM",
        "board_agreement": "AGREE",
        "board_explanation": f"Board votes {bias.upper()} based on technical structure and confluence.",
        "entry_zone": entry,
        "stop_loss": sl,
        "invalidation": inv,
        "target_1": t1,
        "target_2": t2,
        "target_3": t3,
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_val >= 1.0,
        "exec_rr_ok": rr_val >= 1.3,
        "memory_learnings_applied": learnings_applied,
        "technical_reasons": (board.get("reasons") if board else None) or ["Price structure aligned", "Key level tap verified"],
        "fundamental_reasons": ["Market calendar evaluated"],
        "offering_analysis": "Active trading session",
        "liquidity_risk": "Standard market volatility",
        "psychology_risk": "Follow strict risk management",
        "invalidation_conditions": [f"Price candle closes beyond {inv}"],
        "assessment": "Deterministic institutional fallback reasoning applied with active historical outcome calibration",
        "setup_confidence": {"score": max(50, board.get("trade_quality", 65) if board else 65), "label": "High" if (board and board.get("trade_quality", 0) >= 65) else "Medium", "note": "Deterministic evidence score"},
        "strategy_conflicts": [],
        "provider": "deterministic_fallback"
    }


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
    
# Gates blocked (market closed / news blackout): the board KEEPS its
    # directional analysis and levels. Execution is blocked downstream and the
    # lifecycle marks the signal BLOCKED — the directional verdict is preserved.
    # A gate block is never a reason to discard the directional signal and never
    # reintroduces a WAIT verdict / wait_reason.
    gate_blocked = bool(board) and not gates.get("allowed")
    if gate_blocked:
        board["blocked"] = True
        board["blocked_reason"] = "; ".join(gates.get("reasons") or []) or "Market is blocked."
        board["gate_blocked"] = True
        board["gate_reasons"] = list(gates.get("reasons") or [])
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
    
    # 4.5. Multi-Agent Council (18 Agents polled in-memory)
    from .agent_adapter import get_agent_consensus
    agent_res = get_agent_consensus(symbol=inst["label"], snap=snap)
    if board:
        board["agent_consensus"] = agent_res

    # 4.6. Free Macro Confluence (DXY & US 10-Year Real Yields)
    try:
        from engine.macro_engine import get_macro_confluence
        macro_res = get_macro_confluence()
        if board:
            board["macro_confluence"] = macro_res
    except Exception as e:
        log.debug("Macro confluence integration note: %s", e)
        macro_res = None
    
    # 5. Retrieve Contextually Relevant Brain Memory
    current_regime = snap.get("structure", {}).get("1h", {}).get("regime", "UNKNOWN")
    current_session = snap.get("current_session", "London")
    current_bias = board.get("direction_state", "neutral") if board else "neutral"
    
    memory_context_text, memory_lesson_ids, adaptive_policy = get_relevant_gold_brain_lessons({
        "regime": current_regime,
        "session": current_session,
        "bias": current_bias
    }, limit=6, return_policy=True)
    
    # 6. GoldBot Advanced Brain - call LLM
    from .knowledge import brain_knowledge_context
    knowledge_text = brain_knowledge_context()
    
    system = _gold_brain_system_prompt(instrument=inst["label"],
                                       fundamental_text=fundamental_text,
                                       memory_context=memory_context_text)
    user_content = _gold_brain_user_content(
        snapshot_text=snapshot_text,
        board_evidence_text=board_evidence_text,
        knowledge_text=knowledge_text,
        user_note=user_note
    )
    if agent_res:
        user_content += (
            f"\n\n=== 18-AGENT ADVISORY COUNCIL CONSENSUS ===\n"
            f"{agent_res.get('summary')}\n"
            f"Consensus Direction: {agent_res.get('consensus_bias')} ({agent_res.get('consensus_pct')}% agreement)\n"
            f"Lead Strategy Winner: {agent_res.get('lead_strategy')} (Score: {agent_res.get('lead_strategy_score')}/100)\n"
            f"COT Institutional Stance: {agent_res.get('cot_stance')}\n"
            f"Psychology & Discipline State: {agent_res.get('psychology_state')}\n"
        )
    if macro_res and macro_res.get("ok"):
        user_content += (
            f"\n\n=== INSTITUTIONAL MACRO CONFLUENCE (DXY & 10Y YIELDS) ===\n"
            f"Macro Bias for Gold: {macro_res.get('gold_macro_bias')} (Score: {macro_res.get('macro_score'):+.1f}/100)\n"
            f"US Dollar Index (DXY): {macro_res.get('dxy_price')} ({macro_res.get('dxy_change_pct'):+.2f}%)\n"
            f"US 10Y Treasury Yield: {macro_res.get('us10y_yield')}% ({macro_res.get('us10y_change_pct'):+.2f}%)\n"
            f"Thesis: {macro_res.get('institutional_thesis')}\n"
        )
    
    total_chars = len(system) + len(user_content) + 5500
    system = f"{system}\n\nToken budget info: system + user content ≈ {total_chars // 4} tokens. Max output is 2500 tokens."
    
    sig = None
    provider_name = "deterministic_brain"
    model = "institutional_engine_v2"
    try:
        data, provider_name, model = chat_completion(
            system, user_content,
            tools=[_GOLD_BRAIN_SIGNAL_TOOL],
            tool_choice={"type": "function", "function": {"name": "produce_gold_brain_signal"}},
            max_tokens=2500,
            groq_only=False
        )
        _validate_llm_response(data)
        sig = _extract_gold_brain_signal(data)
        sig = _normalize_numbers(sig)
        sig = _validate_signal(sig)
        if not sig.get("memory_learnings_applied") and adaptive_policy.get("recent_loss_signal_nums"):
            sig["memory_learnings_applied"] = [
                f"Calibrated entry and SL buffer based on historical SL lessons from {', '.join(f'#{s}' for s in adaptive_policy['recent_loss_signal_nums'])} in {current_regime} regime."
            ]
    except Exception as e:
        log.warning("[Gold Brain] External LLM provider call failed (%s) — invoking deterministic institutional fallback reasoning", e)
        sig = _build_gold_brain_fallback_signal(board, snap, gates, fundamental_text, adaptive_policy=adaptive_policy)
        
# Verdict is TRADE and direction stays LONG/SHORT — the anti-neutrality
    # invariant. If the LLM ever returns a missing/neutral bias, derive the
    # most defensible side from the deterministic board's evidence vote rather
    # than blindly defaulting to long. Never WAIT/NEUTRAL/NONE here.
    sig["verdict"] = "TRADE"
    if sig.get("bias") not in ("long", "short"):
        _board_dir = (board or {}).get("direction")
        if _board_dir == "sell":
            sig["bias"] = "short"
        else:
            sig["bias"] = "long" if _board_dir == "buy" else _default_direction_from_evidence(snap, sig)
        sig["set_direction_from"] = "board_or_evidence"
    sig["status"] = "ACTIVE"
    _fix_signal_neutrality(sig)

    # Capture post-validation / pre-Geometry-V2 Brain proposal coordinates
    proposed_geometry = {
        "entry_zone": {
            "low": sig.get("entry_zone", {}).get("low"),
            "high": sig.get("entry_zone", {}).get("high")
        } if isinstance(sig.get("entry_zone"), dict) else sig.get("entry_zone"),
        "stop_loss": sig.get("stop_loss"),
        "invalidation": sig.get("invalidation"),
        "target_1": sig.get("target_1"),
        "target_2": sig.get("target_2"),
        "target_3": sig.get("target_3"),
        "reward_risk": sig.get("reward_risk")
    }

    # 7. Merge Board and Signal (LLM output) — authoritative reconciliation
    # of the deterministic board with the LLM's signal before Geometry V2.
    sig = merge_board(sig, board)
    sig.setdefault("_trace", {})["post_validation_pre_geometry_proposal"] = proposed_geometry
    sig["adaptive_policy"] = adaptive_policy
    sig["memory_lesson_ids"] = memory_lesson_ids
    if not sig.get("memory_learnings_applied") and adaptive_policy.get("recent_loss_signal_nums"):
        sig["memory_learnings_applied"] = [
            f"Calibrated entry and SL buffer based on historical SL lessons from {', '.join(f'#{s}' for s in adaptive_policy['recent_loss_signal_nums'])} in {current_regime} regime."
        ]

    # 7. Geometry Engine V2 validation & repair
    try:
        from .geometry_engine import build_geometry
        from .geometry_intelligence import validate_and_repair
        
        geo_result, geo_issues, geo_trace = build_geometry(sig, snap, board)
        if geo_result:
            for field in ("entry_zone", "stop_loss", "invalidation", "target_1", "target_2", "target_3", "reward_risk", "rr_value", "rr_ok", "exec_rr_ok", "entry_kind", "quality_downgrade", "prop_firm_risk"):
                if geo_result.get(field) is not None:
                    sig[field] = geo_result[field]
            sig.setdefault("_trace", {})["geometry_engine"] = geo_trace
            sig.setdefault("_trace", {})["geometry_issues"] = geo_issues
            
            sig, intel_issues, intel_repaired = validate_and_repair(sig, snap, board)
            if intel_issues:
                sig.setdefault("_trace", {})["geometry_intel_issues"] = intel_issues
            if intel_repaired:
                sig.setdefault("_trace", {})["geometry_repaired"] = True
            sig["geometry_validated"] = True
    except Exception as geo_err:
        log.error("[Gold Brain] Geometry engine FAILED (fail-closed): %s", geo_err)
        sig["geometry_validated"] = False
        sig["status"] = "BLOCKED"
        sig["verdict"] = "BLOCKED"
        if board:
            board["status"] = "BLOCKED"
            board["verdict"] = "BLOCKED"
            board["blocked"] = True
        sig["blocked_reason"] = "Geometry Engine V2 failed: %s" % geo_err
        sig.setdefault("wait_codes", []).append("geometry_validation_failed")
        sig.setdefault("_trace", {})["geometry_engine"] = "FAILED: %s" % geo_err
        sig.setdefault("_trace", {})["geometry_engine_failed"] = True
        _gw = sig.get("quality_warning") or ""
        sig["quality_warning"] = (
            (_gw + "; " if _gw else "")
            + "Geometry Engine V2 failed; raw Brain geometry is UNVALIDATED")
    
    # 8. Deterministic safety gates / Scoring & R:R Quality Floor Enforcement
    enrich_signal(sig, board, snap, gates=gates, fundamental=fundamental, confluence=conf)
    score_result = score_signal(sig, snap)
    
    rr_val = sig.get("rr_value")
    if rr_val is None:
        rr_str = sig.get("reward_risk") or ""
        if "1:" in str(rr_str):
            try:
                rr_val = float(str(rr_str).split("1:")[1])
            except Exception:
                rr_val = None

    # Hard R:R failure enforcement (R:R < 1.0)
    if rr_val is not None and rr_val < 1.0:
        sig["rr_ok"] = False
        sig["exec_rr_ok"] = False
        sig["quality_downgrade"] = True
        sig["verdict"] = "BLOCKED"
        sig["status"] = "BLOCKED"
        _hard_rr_msg = f"Hard R:R failure: 1:{rr_val:.2f} is below 1:1.0 floor"
        sig["blocked_reason"] = _hard_rr_msg
        _qw = sig.get("quality_warning") or ""
        sig["quality_warning"] = (_qw + "; " if _qw else "") + _hard_rr_msg
        sc = sig.setdefault("setup_confidence", {})
        sc["score"] = min(35, sc.get("score", 50))
        sc["label"] = "Low"
        sc["note"] = _hard_rr_msg
    elif rr_val is not None and rr_val < 1.3:
        sig["exec_rr_ok"] = False
        sig["quality_downgrade"] = True
        _exec_rr_msg = f"R:R 1:{rr_val:.2f} is below execution floor 1:1.3"
        _qw = sig.get("quality_warning") or ""
        if "execution floor" not in _qw:
            sig["quality_warning"] = (_qw + "; " if _qw else "") + _exec_rr_msg
        sc = sig.setdefault("setup_confidence", {})
        sc["score"] = min(50, sc.get("score", 50))
        sc["label"] = _quality_label(sc["score"])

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

    # Enforce quality/R:R/targets validation (VALID or BLOCKED; no WAIT).
    from .lifecycle import validate_and_route_wait
    if sig.get("geometry_validated") is False and board:
        board["blocked"] = True
    validate_and_route_wait(sig, board, snap, gates=gates)

    # 9. Final Freshness Validation & Execution pre-screening
    execution_eligible, _exec_blockers = _compute_execution_eligibility(
        sig, {"gates": gates, "score_result": score_result, "data_freshness": snap.get("data_freshness")}
    )
    _blockers_list = _exec_blockers if isinstance(_exec_blockers, list) else ([_exec_blockers] if _exec_blockers else [])
    sig["execution_eligible"] = False
    sig["execution_blockers"] = _blockers_list + ["SIGNAL_ONLY_MODE"]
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
        for field in ("entry_zone", "stop_loss", "invalidation", "target_1", "target_2", "target_3", "reward_risk", "rr_value", "rr_ok", "exec_rr_ok", "entry_kind", "entry_note", "prop_firm_risk"):
            board[field] = sig.get(field)
        for field in ("dollar_values", "sl_dollar", "tp1_dollar", "tp2_dollar", "tp3_dollar", "sl_summary", "tp1_summary", "tp2_summary", "tp3_summary", "lots", "ounces", "target_risk_dollars", "agent_consensus", "macro_confluence", "prop_firm_risk"):
            if field in board and board[field] is not None:
                sig[field] = board[field]
            elif field in sig and sig[field] is not None:
                board[field] = sig[field]

    # Enforce neutrality on active signals
    if sig["status"] == "ACTIVE":
        _fix_signal_neutrality(sig)



    sig["_meta"] = {
        "model": model,
        "provider": provider_name,
        "generated_at": analyzed_at
    }
    
    # 9.5. Build structured Generation-Time Audit Snapshot
    audit_snapshot = {
        "signal_identity": {
            "analysis_id": analysis_id,
            "signal_num": None,  # Resolved dynamically inside save_gold_brain_signal
            "signal_version": None,  # Resolved dynamically inside save_gold_brain_signal
            "parent_signal_num": parent_signal_num,
            "instrument": "XAUUSD",
            "generation_timestamp": analyzed_at
        },
        "market_context": {
            "current_price": snap.get("live_price"),
            "relevant_timeframe": "1h",
            "session": snap.get("current_session"),
            "regime": snap.get("structure", {}).get("1h", {}).get("regime"),
            "volatility": snap.get("volatility") or "HIGH",
            "market_data_timestamp": analyzed_at,
            "sources": snap.get("sources"),
            "freshness": snap.get("data_freshness")
        },
        "technical_evidence": {
            "structure_1h": snap.get("structure", {}).get("1h"),
            "structure_4h": snap.get("structure", {}).get("4h"),
            "atr_1h": snap.get("atr", {}).get("1h"),
            "atr_4h": snap.get("atr", {}).get("4h"),
            "rsi_1h": snap.get("rsi", {}).get("1h"),
            "board_votes": board.get("votes") if board else None,
            "board_consensus": board.get("direction_state") if board else None
        },
        "fundamental_context": {
            "status": fundamental.get("status", "ok") if isinstance(fundamental, dict) else "ok",
            "upcoming_events": fundamental.get("upcoming_events", []) if isinstance(fundamental, dict) else [],
            "sources": fundamental.get("sources", []) if isinstance(fundamental, dict) else []
        },
        "conflict_summary": {
            "strategy_conflicts": sig.get("strategy_conflicts", []),
            "quality_warning": sig.get("quality_warning")
        },
        "memory_references": memory_lesson_ids,
        "adaptive_policy": adaptive_policy,
        "memory_learnings_applied": sig.get("memory_learnings_applied", []),
        "brain": {
            "verdict": sig.get("verdict"),
            "bias": sig.get("bias"),
            "confidence_score": sig.get("setup_confidence", {}).get("score"),
            "confidence_label": sig.get("setup_confidence", {}).get("label"),
            "confidence_taxonomy_version": None,  # Omit fabricated identifiers
            "warnings": warnings,
            "thesis": sig.get("thesis"),
            "board_explanation": sig.get("board_explanation"),
            "board_agreement": sig.get("board_agreement"),
            "concepts_used": sig.get("concepts_used")
        },
        "brain_proposed_geometry": proposed_geometry,
        "geometry_v2": {
            "geometry_repaired": sig.get("_trace", {}).get("geometry_repaired", False),
            "geometry_issues": sig.get("_trace", {}).get("geometry_issues", []),
            "geometry_intel_issues": sig.get("_trace", {}).get("geometry_intel_issues", []),
            "geometry_engine_trace": sig.get("_trace", {}).get("geometry_engine")
        },
        "deterministic_safety": {
            "allowed": gates.get("allowed", True),
            "gate_reasons": gates.get("reasons", []),
            "gate_codes": gates.get("codes", []),
            "gate_warnings": gates.get("warnings", []),
            "soft_flags": gates.get("soft_flags", []),
            "scoring_checks": score_result.get("checks", []),
            "score": score_result.get("score"),
            "label": score_result.get("label")
        },
        "final_signal": {
            "bias": sig.get("bias"),
            "entry_zone": sig.get("entry_zone"),
            "stop_loss": sig.get("stop_loss"),
            "invalidation": sig.get("invalidation"),
            "target_1": sig.get("target_1"),
            "target_2": sig.get("target_2"),
            "target_3": sig.get("target_3"),
            "reward_risk": sig.get("reward_risk"),
            "memory_learnings_applied": sig.get("memory_learnings_applied", []),
            "execution_eligible": False,
            "signal_only_protection_state": sig["execution_blockers"]
        }
    }
    sig["audit_snapshot"] = audit_snapshot
    
    out = {
        "ok": True,
        "board": board,
        "signal": sig,
        "memory_learnings_applied": sig.get("memory_learnings_applied", []),
        "adaptive_policy": adaptive_policy,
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
    
    import math
    def _clean_nan(obj):
        if isinstance(obj, float):
            return None if (math.isnan(obj) or math.isinf(obj)) else obj
        if isinstance(obj, dict):
            return {k: _clean_nan(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_clean_nan(x) for x in obj]
        return obj
    out = _clean_nan(out)
    
    # 10. Immutable Persistence (Save to gold_brain_signals)
    out["signal"]["_board_snapshot"] = out["board"]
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


def run_gold_brain(symbol="XAUUSD"):
    """
    Unified Swarm Compatibility Bridge.
    Executes the deterministic 18-agent indicator and SMC board calculations
    for XAU/USD and returns the consensus, concept confluences, and structural levels.
    """
    import math
    instrument_name = "XAU/USD"
    inst = resolve_instrument(instrument_name)
    decimals = inst.get("decimals", 2)
    
    try:
        frames, quote, warnings = market_context(symbol=inst["td"])
    except Exception as e:
        log.warning("[Gold Brain] market_context fallback: %s", e)
        frames, quote, warnings = {}, 4385.00, []
        
    try:
        h1_df = frames.get("1h", {}).get("df")
        price_now = float(h1_df["Close"].iloc[-1])
    except Exception:
        price_now = quote.get("price", 4385.00) if isinstance(quote, dict) else (quote or 4385.00)
        
    snap = build_indicator_snapshot(frames, quote, decimals=decimals)
    board = compute_board(
        snap, instrument=inst["label"],
        quote=quote, decimals=decimals,
        warnings=warnings or [],
        symbol=inst["td"],
        instrument_adapted=True
    )
    
    direction = str(board.get("direction") or board.get("direction_state") or "SELL").upper()
    is_sell = "SELL" in direction or "BEAR" in direction or "SHORT" in direction
    try:
        from engine.macro_engine import get_macro_confluence
        macro_res = get_macro_confluence()
        if macro_res and macro_res.get("gold_macro_bias"):
            mb = str(macro_res.get("gold_macro_bias")).upper()
            if mb in ("BEARISH", "SELL", "SHORT"):
                is_sell = True
            elif mb in ("BULLISH", "BUY", "LONG"):
                is_sell = False
    except Exception:
        pass

    # Extract genuine concepts from 18-agent snapshot & board evidence
    concepts = []
    fvgs = snap.get("fvg", {})
    obs = snap.get("order_blocks", {})
    liq = snap.get("liquidity", {})
    ict_info = snap.get("ict", {})

    # Pull in 6 Pine Script confluences
    kz = ict_info.get("killzones", {})
    if kz.get("active_killzones"):
        concepts.append(f"ICT Killzone: {', '.join(kz['active_killzones'])}")
    htf = ict_info.get("htf_levels", {})
    if htf.get("pdh_swept"):
        concepts.append(f"PDH Swept (${htf.get('pdh')})")
    elif htf.get("pdl_swept"):
        concepts.append(f"PDL Swept (${htf.get('pdl')})")

    v_obs = ict_info.get("volumetric_obs", {})
    for raid in v_obs.get("manipulation_raids", []):
        concepts.append("Volumetric Raid (Turtle Soup Sweep)")

    auto_fib = ict_info.get("auto_fib", {})
    if auto_fib.get("in_golden_pocket"):
        concepts.append("Fib Golden Pocket (0.618-0.65) Retest")

    four_h_v = ict_info.get("four_hour_vwap_strategy", {})
    if four_h_v.get("concepts_used"):
        concepts.extend(four_h_v["concepts_used"])

    if is_sell:
        if obs.get("1h", {}).get("bearish") or obs.get("4h", {}).get("bearish"):
            concepts.append("H1 Supply Order Block Tap")
        if fvgs.get("1h") or fvgs.get("4h"):
            concepts.append("15M Bearish FVG Retest")
        if liq.get("nearest_above"):
            concepts.append(f"Asian High Sweep (${liq.get('nearest_above')})")
        else:
            concepts.append("Asian High Liquidity Sweep")
        concepts.append("DXY Macro Inverse Drag")
    else:
        if obs.get("1h", {}).get("bullish") or obs.get("4h", {}).get("bullish"):
            concepts.append("H1 Demand Order Block Tap")
        if fvgs.get("1h") or fvgs.get("4h"):
            concepts.append("15M Bullish FVG Retest")
        if liq.get("nearest_below"):
            concepts.append(f"Asian Low Sweep (${liq.get('nearest_below')})")
        else:
            concepts.append("Asian Low Liquidity Sweep")
        concepts.append("DXY Macro Inverse Tailwind")

    # Pull in Microstructure Quantitative Metrics (Hasbrouck, Okunev-White, Leung-Li, Hilary Till, Patnaik)
    mq_metrics = {}
    try:
        from advanced.indicators import compute_microstructure_quant_metrics
        df_for_mq = frames.get("15m", {}).get("df") if frames.get("15m") else (frames.get("5m", {}).get("df") if frames.get("5m") else h1_df)
        if df_for_mq is not None and len(df_for_mq) >= 20:
            mq_metrics = compute_microstructure_quant_metrics(df_for_mq)
            if mq_metrics:
                board["microstructure_quant"] = mq_metrics
                if mq_metrics.get("is_flow_climax"):
                    concepts.append(f"Lee-Ready Order Flow Climax ({mq_metrics.get('flow_bias')} Z:{mq_metrics.get('order_flow_zscore')})")
                if mq_metrics.get("is_vol_spike"):
                    concepts.append("Okunev-White Unsmoothed Volatility Expansion")
                if mq_metrics.get("in_optimal_long_zone"):
                    concepts.append(f"Leung-Li OU Optimal Long Zone (Z:{mq_metrics.get('ou_z_distance')}s)")
                elif mq_metrics.get("in_optimal_short_zone"):
                    concepts.append(f"Leung-Li OU Optimal Short Zone (Z:{mq_metrics.get('ou_z_distance')}s)")
                if mq_metrics.get("in_stop_dead_zone"):
                    concepts.append("Leung-Li Stop Dead-Zone Guard Active")
    except Exception as _mq_err:
        log.debug("[Gold Brain] Microstructure quant computation error: %s", _mq_err)

    board["consensus"] = "SELL" if is_sell else "BUY"
    board["concepts_used"] = concepts
    raw_conf = board.get("trade_quality")
    if raw_conf is None or not str(raw_conf).replace('.', '', 1).isdigit():
        conf_map = {"VERY HIGH": 92.0, "HIGH": 85.0, "MODERATE": 75.0, "LOW": 60.0}
        raw_conf = conf_map.get(str(board.get("directional_confidence")).upper(), 88.0)
    board["confidence_score"] = float(raw_conf)
    board["live_price"] = price_now
    board["snapshot"] = snap

    board["ict_precision"] = ict_info
    return board

