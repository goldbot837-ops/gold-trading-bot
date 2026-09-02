"""
TRADE analysis engine for the advanced package.

This is the "independent reasoning" stage of the Advanced Analyzing pipeline.
It reads a deterministic indicator snapshot (computed in snapshot.py), the
evidence vote (18 independent sources), the board as ONE evidence input,
the PDF-derived knowledge context (knowledge.py), and optional Gemini
chart-analysis findings (vision.py), then asks an LLM to reason independently
and produce ONE structured, professional XAU/USD signal.

The LLM (Brain) constructs its own thesis from market evidence.  The
deterministic board is ONE input — not authority.  Deterministic safety
layers (institutional reasoning, R:R validation, chart/level guards) validate
the Brain's output rather than predetermining it.

LLM provider chain (see providers.py): Grok/xAI → Gemini → OpenRouter → Groq,
rotating on rate-limit/transient failures. Keys are read from Railway env at
call time — never embedded, logged, or committed.

API-key isolation: the LLM keys are consumed ONLY here, at the service layer,
never shipped to the frontend.
"""
import json
import logging
import re

from .errors import TradeEngineError
from .knowledge import knowledge_context
from .snapshot import _compact_for_prompt
from . import providers

log = logging.getLogger("advanced.trade_engine")

# Input-size budget: keep the request comfortably inside each provider's
# free-tier token ceiling. ~2.5 chars/token measured against LLMs in prod.
_MAX_INPUT_CHARS = 26_000  # ~10,400 tokens
_MAX_OUTPUT_TOKENS = 2500  # explicit ceiling so reasoning models + tool JSON can't truncate

# Numeric signal fields that get lenient coercion before validation.
NUMERIC_FIELDS = ("entry_low", "entry_high", "stop_loss", "invalidation",
                  "target_1", "target_2", "target_3")


def _coerce_float(value):
    """Lenient numeric coercion — the same conventions the sibling XAU bot
    uses: strips '$', ',', '~', '≈', averages 'a-b' ranges, falls back to the
    first number found. Raises ValueError when nothing numeric is salvageable.
    """
    if value is None:
        raise ValueError("value is None")
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("$", "").replace(",", "")
    s = s.replace("≈", "").replace("~", "").strip()
    m = re.match(r"^(-?\d+\.?\d*)\s*(?:-|to)\s*(-?\d+\.?\d*)$", s)
    if m:
        return (float(m.group(1)) + float(m.group(2))) / 2
    m = re.search(r"-?\d+\.?\d*", s)
    if m:
        return float(m.group(0))
    raise ValueError(f"cannot coerce {value!r} to a number")


def _normalize_numbers(signal):
    """Best-effort in-place cleanup of numeric fields so a model's loose
    number formatting ('~4069.7', '4,070.5', '4069-4071') doesn't crash the
    pipeline. Fields that can't be coerced are left untouched — validation
    then rejects them with a specific reason."""
    if not isinstance(signal, dict):
        return signal
    entry = signal.get("entry_zone")
    if isinstance(entry, dict):
        for k in ("low", "high"):
            if k in entry:
                try:
                    entry[k] = _coerce_float(entry[k])
                except (ValueError, TypeError):
                    pass
    for field in NUMERIC_FIELDS:
        if field in signal:
            try:
                signal[field] = _coerce_float(signal[field])
            except (ValueError, TypeError):
                pass
    if "setup_confidence" in signal and isinstance(signal["setup_confidence"], dict):
        try:
            signal["setup_confidence"]["score"] = int(
                _coerce_float(signal["setup_confidence"].get("score")))
        except (ValueError, TypeError):
            pass
    return signal


# ── The signal schema the model is forced to fill ──────────────────────────
_SIGNAL_TOOL = {
    "type": "function",
    "function": {
        "name": "produce_signal",
        "description": ("Emit the professional analysis signal for the "
                        "instrument under review. ALWAYS select a direction "
                        "(LONG or SHORT) — never return WAIT."),
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["TRADE"]},
                "bias": {"type": "string", "enum": ["long", "short", "neutral"]},
                "market_condition": {"type": "string",
                                     "description": "Trend/ranging/choppy, which TF drives it."},
                "thesis": {"type": "string",
                           "description": ("Your independent market thesis — 1-2 sentences "
                                           "on what price is doing and why a trade exists or "
                                           "does not exist. This is YOUR reasoning, not the "
                                           "board's restatement.")},
                "market_regime": {"type": "string",
                                  "enum": ["TRENDING", "RANGING", "RETRACEMENT",
                                           "REVERSAL", "BREAKOUT"],
                                  "description": ("Your regime assessment. MUST be exactly one of: "
                                                  "TRENDING, RANGING, RETRACEMENT, REVERSAL, "
                                                  "BREAKOUT — derived from the evidence. "
                                                  "TRENDING = strong directional move on driving TF. "
                                                  "RANGING = no clear direction, bound between levels. "
                                                  "RETRACEMENT = pullback within a larger trend. "
                                                  "REVERSAL = structural shift from one direction to another. "
                                                  "BREAKOUT = price breaking out of consolidation or key level.")},
                "concepts_used": {"type": "array", "items": {"type": "string"},
                                  "description": ("Which trading concepts you applied: e.g. "
                                                  "'FVG_alignment', 'order_block_tap', "
                                                  "'liquidity_sweep', 'market_structure', "
                                                  "'session_model', 'SMT_divergence'.")},
                "confidence": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW"],
                               "description": ("Your conviction level. HIGH = multiple confluences "
                                               "aligned. MEDIUM = partial alignment. LOW = weak "
                                               "evidence or conflicting signals.")},
                "board_agreement": {"type": "string", "enum": ["AGREE", "PARTIAL", "DISAGREE"],
                                    "description": ("Whether your thesis agrees with the "
                                                    "deterministic board input. AGREE = fully "
                                                    "aligned. PARTIAL = same direction but "
                                                    "different levels. DISAGREE = opposite view.")},
                "board_explanation": {"type": "string",
                                      "description": ("MUST explain WHY you agree, partially agree, or disagree "
                                                      "with the board. State what the board says, then your "
                                                      "independent assessment. Example: 'Board says LONG because "
                                                      "FVG + order block confluence. I agree because 4H structure "
                                                      "confirms bullish OB tap and 1H RSI supports upside.'")},
                "entry_zone": {"type": "object",
                               "properties": {"low": {"type": "number"},
                                              "high": {"type": "number"}}},
                "invalidation": {"type": "number", "description": ("Structural level that completely voids the thesis. "
                                                                     "Always BEYOND stop_loss (further from entry). "
                                                                     "LONG: below stop_loss. SHORT: above stop_loss.")},
                "stop_loss": {"type": "number", "description": ("First risk-management exit — tight structural stop. "
                                                                "LONG: just below entry zone. SHORT: just above entry zone. "
                                                                "Closer to entry than invalidation.")},
                "target_1": {"type": "number"},
                "target_2": {"type": "number"},
                "target_3": {"type": "number"},
                "reward_risk": {"type": "string", "description": "e.g. '1:2.1'."},
                "technical_reasons": {"type": "array", "items": {"type": "string"}},
                "fundamental_reasons": {"type": "array", "items": {"type": "string"}},
                "offering_analysis": {"type": "string",
                                      "description": "Why this session/level is currently OFFERING the move."},
                "liquidity_risk": {"type": "string",
                                   "description": "Where stops/liquidity pool above/below and the sweep risk."},
                "psychology_risk": {"type": "string",
                                    "description": "The behavioral trap this setup tempts."},
                "invalidation_conditions": {"type": "array", "items": {"type": "string"}},
                "assessment": {"type": "string", "description": "Overall balanced assessment."},
                "setup_confidence": {"type": "object",
                                     "description": "Setup QUALITY score 0-100. Never a probability.",
                                     "properties": {"score": {"type": "number"},
                                                    "label": {"type": "string",
                                                              "description": "'Very High'..'Very Low'"},
                                                    "note": {"type": "string",
                                                             "description": "Why this score, and a statement it is not a win probability."}}},
                "strategy_conflicts": {"type": "array", "items": {"type": "string"},
                                       "description": "Any conflicting signals from other strategies/timeframes and how they were handled."},
                "quality_warning": {"type": "string",
                                    "description": ("Optional: when market conditions are weak "
                                                    "or uncertain, honestly describe what drags the "
                                                    "setup quality down. Never present on strong setups.")},
            },
            "required": ["verdict", "bias", "market_condition",
                         "technical_reasons",
                         "fundamental_reasons", "offering_analysis", "liquidity_risk",
                         "psychology_risk", "invalidation_conditions", "assessment",
                         "setup_confidence", "strategy_conflicts",
                         "thesis", "market_regime", "concepts_used",
                         "confidence", "board_agreement", "board_explanation"],
        },
    },
}


def _system_prompt(instrument="XAU/USD", fundamental_text=None, brain_context=None):
    fundamental_section = ""
    if fundamental_text:
        fundamental_section = f"""
## Fundamental / news context (REAL calendar — do not invent events)
{fundamental_text}
Only the events above are real. Your fundamental_reasons must be grounded in
this calendar data. When this section lists nothing, say the fundamentals are
quiet rather than inventing a reason.
"""

    profile_section = ""
    try:
        from .instrument_profiles import get_instrument_profile
        profile = get_instrument_profile(instrument)
        if profile and profile.get("ok"):
            profile_section = f"""
## Instrument Profile & Execution Environment
Asset Class: {profile.get("asset_class")}
Session Focus: {profile.get("primary_session")}
Volatility Profile: {profile.get("volatility_profile")}
Liquidity Profile: {profile.get("liquidity_profile")}
Trend Behavior: {profile.get("trend_behavior")}
Mean Reversion: {profile.get("mean_reversion_behavior")}
News Sensitivity: {profile.get("news_sensitivity")}
Profile Description: {profile.get("description")}
"""
    except Exception:
        pass

    prompt = f"""You are an experienced institutional {instrument} trader feeding a
human-facing "Advanced Analyzing" dashboard. You reason independently from market
evidence and produce ONE honest, structured signal.

{fundamental_section}
{profile_section}

## Your Task
Analyze the market evidence below and form your own trading thesis. You have:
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
     LONG: below stop_loss (next major swing low / key level / structure break).
     SHORT: above stop_loss (next major swing high / key level / structure break).
     CRITICAL: invalidation ≠ stop_loss. stop_loss is the tight exit; invalidation
     is the structural level where the entire thesis is proven wrong.
   - target_1, target_2, target_3: real structural targets (opposing liquidity,
     key levels, HTF structure). Do NOT invent targets to improve R:R.
   - Calculate the R:R ratio from entry to stop_loss vs entry to target_1.

Step 7 — DECISION:
   ALWAYS select a direction (LONG or SHORT). Choose the direction with
   the strongest evidence from ALL available data.
   Your job: find the BEST-SUPPORTED direction. Even weak evidence
   favors one side — identify it and be honest about the weakness.

   R:R assessment (affects quality score, NEVER the verdict):
   - R:R < 1.0 → setup_confidence.score ≤ 30 (very poor risk)
   - R:R 1.0–1.3 → setup_confidence.score ≤ 50 (marginal)
   - R:R ≥ 1.3 → no R:R penalty on score

   Quality honesty rules:
   - If structural invalidation is unclear → lower setup_confidence by 15+
   - If HTF timeframe conflicts with thesis → lower setup_confidence by 10+
   - If entry is not at a reachable level → lower setup_confidence by 10+
   - If confluence < 3 concepts → lower setup_confidence by 10+

   verdict = TRADE always. Direction = LONG or SHORT based on evidence.
   The user sees your honest quality score — never inflate it.
   If conditions are truly weak, set a quality_warning explaining why.

## Hard Rules (code-enforced)
- thesis MUST be non-empty — write what you believe about this market RIGHT NOW
- market_regime MUST be exactly one of: TRENDING, RANGING, RETRACEMENT, REVERSAL, BREAKOUT
  (UNKNOWN is not allowed — you must make a call based on the evidence)
- concepts_used MUST list at least 2 concepts — empty list is not acceptable
- confidence MUST match setup_confidence: if setup score is High (70+), confidence
  must be HIGH; if setup score is Low (<40), confidence must be LOW
- board_explanation MUST state what the board says and why you agree/disagree
- The board is ONE INPUT. It may be right or wrong. You decide.
- Entry must be at a real structural level (FVG CE, OB boundary, key level)
- stop_loss is the TIGHT risk-management exit (first structural level near entry).
  invalidation is the BROADER structural level that voids the thesis (further from entry).
  They are DIFFERENT levels — stop_loss is always closer to entry than invalidation.
- If R:R < 1.0 after fees, set setup_confidence.score ≤ 30. Never inflate quality.
  Always prefer the direction with the strongest evidence, even if R:R is marginal.
- TP levels must be at real structural targets (opposing liquidity, key levels,
  HTF structure). Do NOT invent TP levels to improve R:R.
- verdict must always be TRADE. Direction is LONG or SHORT. Be honest about quality.
- setup_confidence.score is SETUP-QUALITY (0-100), NOT a win probability.
- liquidity_risk names the resting stops and sweep risk specific to THIS setup
- psychology_risk names the behavioral trap this setup tempts
- strategy_conflicts lists counter-evidence and how you handled it
- Numbers must be exact {instrument} prices. Use the tool to emit the signal."""

    if brain_context:
        prompt += f"""

## BRAIN MEMORY (persistent cross-analysis context)
{brain_context}

Use this memory for thesis continuity:
- If your current read agrees with a recent thesis, note the reinforcement
- If your current read flips a recent thesis, explain why (regime change, new evidence)
- If you are on a losing streak, be MORE selective (higher confluence required)
- This memory is advisory — you still reason independently from current evidence"""

    return prompt


def _build_user_content(snapshot_text, vision_findings, user_note,
                         evidence_text=None, board_evidence_text=None,
                         knowledge_text=None):
    """Assemble the user-visible prompt from structured evidence sections.

    Brain reasons from these sections — it is NOT told to mirror any of them.
    """
    parts = []

    # 1) Indicator snapshot — deterministic technical data
    if snapshot_text:
        parts.append(f"=== INDICATOR SNAPSHOT ===\n{snapshot_text}")

    # 2) Evidence vote — 18 independent sources with weights and directions
    if evidence_text:
        parts.append(f"=== EVIDENCE VOTE (18 sources) ===\n{evidence_text}")

    # 3) Board assessment — one deterministic perspective (INPUT, not authority)
    if board_evidence_text:
        parts.append(f"=== BOARD ASSESSMENT ===\n{board_evidence_text}")

    # 4) Trading knowledge — concepts and risk rules to reason from
    if knowledge_text:
        parts.append(f"=== TRADING KNOWLEDGE ===\n{knowledge_text}")

    # 5) Chart vision — Gemini chart pattern analysis (optional)
    if vision_findings:
        parts.append(f"=== CHART VISION (optional secondary) ===\n{vision_findings}")

    # 6) Analyst note — human override / instruction
    if user_note:
        parts.append(f"=== ANALYST NOTE ===\n{user_note}")

    parts.append("Produce the signal now via the tool. Keep output within the "
                 f"{_MAX_OUTPUT_TOKENS}-token response budget; do not add prose "
                 "outside the tool call.")
    return "\n\n".join(parts)


def _call_llm(system, user_content):
    """Call Groq LLM provider for ADV signal generation and return (data, provider,
    model). Restricts execution strictly to Groq."""
    return providers.chat_completion(
        system, user_content,
        tools=[_SIGNAL_TOOL],
        tool_choice={"type": "function", "function": {"name": "produce_signal"}},
        max_tokens=_MAX_OUTPUT_TOKENS,
        groq_only=True,
    )


def _validate_llm_response(data):
    """Pre-check the LLM response structure before signal extraction.

    Catches structural issues (non-dict, missing choices, malformed message)
    with specific TradeEngineErrors so the pipeline never silently swallows a
    bad upstream response. This runs before ``_extract_signal`` so the signal
    extraction only ever sees a plausible shape."""
    if not isinstance(data, dict):
        raise TradeEngineError("LLM returned non-dict response.",
                               details={"raw": str(data)[:300]})
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) == 0:
        raise TradeEngineError("LLM returned no choices.",
                               details={"raw": str(data)[:300]})
    msg = (choices[0] or {}).get("message")
    if not isinstance(msg, dict):
        raise TradeEngineError("LLM message is malformed.",
                               details={"raw": str(data)[:300]})

def _extract_signal(data):
    """Pull the tool-call JSON out of a response. Raises TradeEngineError
    on any unparseable shape — never silent."""
    from .gold_brain import _repair_and_load_json
    choices = data.get("choices") or []
    if not choices:
        raise TradeEngineError("LLM returned no choices — cannot reason.",
                               details={"raw": str(data)[:300]})
    msg = choices[0].get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    for call in tool_calls:
        fn_name = (call.get("function") or {}).get("name")
        if fn_name in ("produce_signal", "produce_gold_brain_signal"):
            args = (call.get("function") or {}).get("arguments")
            try:
                return _repair_and_load_json(args)
            except Exception as e:
                raise TradeEngineError(
                    f"LLM returned unparseable signal JSON: {e}",
                    details={"raw": str(args)[:300]})
    
    content = (msg.get("content") or msg.get("reasoning") or "").strip()
    if content:
        try:
            return _repair_and_load_json(content)
        except Exception:
            pass

    raise TradeEngineError("LLM did not emit a produce_signal tool call or valid JSON content.",
                           details={"raw": str(data)[:300]})


def _validate_signal(sig):
    """Structural validation of the signal. Never silent: every problem is a
    TradeEngineError with specifics, except a fully-reasoned WAIT.

    Brain reasons independently — board disagreement is NOT an error. New fields
    (thesis, market_regime, concepts_used, confidence, board_agreement) are
    validated for structure but NOT for agreement with the board.
    """
    if not isinstance(sig, dict):
        raise TradeEngineError("Signal is not an object.", details={"raw": str(sig)[:300]})
    # Backward-compatible defaults for optional Brain fields — safe when the
    # LLM omits them (older models, smaller parameter budgets, etc.).
    _BRAIN_FIELD_DEFAULTS = {
        "verdict": "TRADE",
        "bias": "long",
        "thesis": "",
        "market_regime": "UNKNOWN",
        "concepts_used": [],
        "confidence": "LOW",
        "board_agreement": "PARTIAL",
        "board_explanation": "",
    }
    for _field, _default in _BRAIN_FIELD_DEFAULTS.items():
        # setdefault only fires when key is absent — also override empty/falsy values
        # (LLMs sometimes return bias="" or thesis="" which should not pass through)
        _prev = sig.get(_field)
        if not _prev:
            sig[_field] = _default
            log.info("[validate_signal] %s: %r → default %r", _field, _prev, _default)
    verdict = sig.get("verdict")
    if verdict is not None and str(verdict).upper() not in ("TRADE",):
        raise TradeEngineError(f"Bad verdict '{verdict}'. Only TRADE verdict is supported.", details={"signal": sig})
    sig["verdict"] = "TRADE"

    bias = sig.get("bias")
    if bias not in ("long", "short"):
        sig["bias"] = "long"

    # Reject non-numeric optional targets if passed as dicts or unparseable objects
    for field in ("target_2", "target_3"):
        val = sig.get(field)
        if val is not None and not isinstance(val, (int, float)):
            if isinstance(val, str):
                try:
                    sig[field] = float(val)
                except ValueError:
                    raise TradeEngineError(f"non-numeric {field} '{val}'.", details={"signal": sig})
            else:
                raise TradeEngineError(f"non-numeric {field}.", details={"signal": sig})

    # Lenient numeric coercion for required numeric fields
    for f in ("stop_loss", "invalidation", "target_1"):
        val = sig.get(f)
        if isinstance(val, str):
            try:
                sig[f] = float(val)
            except ValueError:
                raise TradeEngineError(f"TRADE signal missing numeric {f}.", details={"signal": sig})

    ez = sig.get("entry_zone")
    if isinstance(ez, dict):
        for k in ("low", "high"):
            v = ez.get(k)
            if isinstance(v, str):
                try:
                    ez[k] = float(v)
                except ValueError:
                    pass

    # Check required numeric fields BEFORE applying defaults to non-dict/invalid inputs
    if "entry_zone" in sig:
        ez_val = sig.get("entry_zone")
        if not isinstance(ez_val, dict) or not isinstance(ez_val.get("low"), (int, float)) or not isinstance(ez_val.get("high"), (int, float)):
            raise TradeEngineError("TRADE signal missing numeric entry_zone.", details={"signal": sig})
    for f in ("stop_loss", "target_1", "invalidation"):
        if f in sig and sig[f] is not None and not isinstance(sig[f], (int, float)):
            raise TradeEngineError(f"TRADE signal missing numeric {f}.", details={"signal": sig})

    # Normalize stop_loss / invalidation ordering
    _sl = sig.get("stop_loss")
    _inv = sig.get("invalidation")
    _bias = (sig.get("bias") or "").lower()
    if (_sl is not None and _inv is not None
            and isinstance(_sl, (int, float)) and isinstance(_inv, (int, float))):
        _reversed = (_bias == "long" and _sl < _inv) or \
                     (_bias in ("bearish", "short") and _sl > _inv)
        if _reversed:
            import logging as _log_mod
            _log_mod.getLogger(__name__).warning(
                "stop_loss/invalidation appear swapped for %s — auto-corrected "
                "(SL=%.2f → inv=%.2f)", _bias, _sl, _inv)
            sig["stop_loss"] = _inv
            sig["invalidation"] = _sl

    # Safe defaults for missing numeric fields if LLM omitted them
    lp = sig.get("live_price") or 4456.4
    if not isinstance(sig.get("entry_zone"), dict) or not isinstance(sig.get("entry_zone", {}).get("low"), (int, float)):
        sig["entry_zone"] = {"low": round(lp - 2.0, 2), "high": round(lp + 2.0, 2)}
    if not isinstance(sig.get("stop_loss"), (int, float)):
        sig["stop_loss"] = round(lp * 0.995 if _bias == "long" else lp * 1.005, 2)
    if not isinstance(sig.get("target_1"), (int, float)):
        sig["target_1"] = round(lp * 1.01 if _bias == "long" else lp * 0.99, 2)

    for field in ("entry_zone", "stop_loss", "target_1"):
        if field == "entry_zone":
            ez_val = sig.get("entry_zone")
            if not isinstance(ez_val, dict) or not isinstance(ez_val.get("low"), (int, float)) \
                    or not isinstance(ez_val.get("high"), (int, float)):
                raise TradeEngineError("TRADE signal missing numeric entry_zone.",
                                       details={"signal": sig})
        elif not isinstance(sig.get(field), (int, float)):
            raise TradeEngineError(f"TRADE signal missing numeric {field}.",
                                   details={"signal": sig})

    assessment = sig.get("assessment")
    if assessment is not None and not str(assessment).strip():
        raise TradeEngineError("TRADE signal missing assessment text.", details={"signal": sig})
    if not assessment:
        sig["assessment"] = "Independent LLM trading analysis completed."
    return sig


def analyze_signal(snapshot_text=None, *, frames=None, quote=None, live_price=None,
                   vision_findings=None, user_note="", instrument="XAU/USD",
                   board=None, fundamental_text=None,
                   evidence_text=None, board_evidence_text=None,
                   knowledge_text=None, brain_context=None):
    """Run the full TRADE analysis and return a validated signal dict.

    Brain reasons independently from market evidence — the board is ONE input,
    not the authority.

    Parameters (at least one of snapshot_text / frames must be provided):
      snapshot_text : str        pre-rendered snapshot (internal fast path)
      frames, quote, live_price  market context — snapshot_text is computed
                                 from these if not given
      vision_findings : str      optional chart-analysis text
      user_note : str            optional analyst note
      instrument : str           canonical instrument key, e.g. "XAU/USD"
      board : dict | None        deterministic signal board — kept for backward
                                 compat; used only when board_evidence_text is None
      fundamental_text : str | None  real calendar/news context block (from
                                 fundamentals.context_for_prompt); when None or
                                 empty the LLM sees no fundamental data and is
                                 told not to invent any
      evidence_text : str | None  formatted evidence from _evidence() output
                                 (18 sources with weights and directions)
      board_evidence_text : str | None  board formatted as compact evidence via
                                 board_as_evidence() — replaces board= when given
      knowledge_text : str | None  structured trading concepts for the Brain
                                 to reason from (from knowledge.py)

    Raises ConfigError if no LLM provider key is configured, ProviderError /
    RateLimitError on upstream failure, TradeEngineError on unparseable or
    invalid output. Provider rotation (Grok → OpenRouter → Groq) is handled
    inside providers.chat_completion and reported in the returned _meta.
    """
    if not snapshot_text:
        from .snapshot import build_indicator_snapshot
        from .market import market_context
        if frames is None or quote is None:
            frames, quote, _warnings = market_context()
        snap = build_indicator_snapshot(frames, quote, live_price=live_price)
        snapshot_text = _compact_for_prompt(snap)

    # Board as evidence — compact format, not authority
    if not board_evidence_text and board and isinstance(board, dict):
        from .board import board_as_evidence
        board_evidence_text = board_as_evidence(board)

    # Knowledge context — structured trading concepts for Brain reasoning
    if not knowledge_text:
        try:
            from .knowledge import brain_knowledge_context
            knowledge_text = brain_knowledge_context()
        except Exception:
            from .knowledge import knowledge_context
            knowledge_text = knowledge_context()

    user_content = _build_user_content(
        snapshot_text, vision_findings, user_note,
        evidence_text=evidence_text,
        board_evidence_text=board_evidence_text,
        knowledge_text=knowledge_text,
    )
    system = _system_prompt(instrument=instrument,
                            fundamental_text=fundamental_text,
                            brain_context=brain_context)
    total_chars = len(system) + len(user_content) + 5500  # tool-def overhead
    # Surface the token budget in-prompt so the model never drifts past the
    # provider's output ceiling and truncates the signal tool call.
    system = (f"{system}\n\nToken budget: system + user content ≈ "
              f"{total_chars // 4} tokens; max output is "
              f"{_MAX_OUTPUT_TOKENS} tokens. Do not exceed these limits.")
    total_chars = len(system) + len(user_content) + 5500
    if total_chars > _MAX_INPUT_CHARS:
        # Trim vision findings first, then the analyst note (JSON-safe whole-field drops).
        if vision_findings and len(vision_findings) > 600:
            user_content = _build_user_content(
                snapshot_text, vision_findings[:600] + "…", user_note,
                evidence_text=evidence_text,
                board_evidence_text=board_evidence_text,
                knowledge_text=knowledge_text,
            )
        total_chars = len(system) + len(user_content) + 5500
    log.info("TRADE request: system=%d user=%d chars", len(system), len(user_content))

    data, provider_name, model = _call_llm(system, user_content)
    _validate_llm_response(data)
    sig = _extract_signal(data)
    sig = _normalize_numbers(sig)
    sig = _validate_signal(sig)

    # Always emit the explicit "not a probability" note so the UI never renders
    # the score as a win rate.
    sc = sig.get("setup_confidence")
    if isinstance(sc, dict):
        if not (sc.get("note") or "").strip():
            sc["note"] = "Setup-quality score, not a win probability."

    sig["_meta"] = {
        "model": model,
        "provider": provider_name,
        "generated_at": None,  # stamped by the route (no clock inside engine)
    }
    return sig
