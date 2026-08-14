"""
TRADE analysis engine for the advanced package.

This is the "reasoning over everything" stage of the Advanced Analyzing
pipeline. It reads a deterministic indicator snapshot (computed in
snapshot.py), the PDF-derived knowledge context (knowledge.py), and optional
Gemini chart-analysis findings (vision.py), then asks an LLM for ONE
structured, professional XAU/USD signal in the exact format the spec mandates:

  bias, market condition, entry zone, invalidation, SL, TP1-3, R:R,
  technical/fundamental reasons, offering analysis, liquidity risk,
  psychology risk, invalidation conditions, assessment, and a scoring field
  LABELED "Setup Confidence" (never "probability"), with strategy conflicts
  surfaced, WAIT as a legitimate outcome, and never-silent errors.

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
_MAX_OUTPUT_TOKENS = 4000  # explicit ceiling so tool-call JSON can't truncate

# Numeric signal fields that get lenient coercion before validation.
NUMERIC_FIELDS = ("entry_low", "entry_high", "stop_loss", "invalidation",
                  "target_1", "target_2", "target_3", "confidence")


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
                        "instrument under review. When verdict is WAIT, leave "
                        "entry_zone/stop_loss/targets null and fill wait_reason."),
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["TRADE", "WAIT"]},
                "bias": {"type": "string", "enum": ["long", "short", "neutral"]},
                "market_condition": {"type": "string",
                                     "description": "Trend/ranging/choppy, which TF drives it."},
                "entry_zone": {"type": "object",
                               "properties": {"low": {"type": "number"},
                                              "high": {"type": "number"}}},
                "invalidation": {"type": "number", "description": "Level that voids the setup."},
                "stop_loss": {"type": "number"},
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
                "wait_reason": {"type": "string",
                                "description": "Required when verdict=WAIT — the honest reason."},
            },
            "required": ["verdict", "bias", "market_condition", "technical_reasons",
                         "fundamental_reasons", "offering_analysis", "liquidity_risk",
                         "psychology_risk", "invalidation_conditions", "assessment",
                         "setup_confidence", "strategy_conflicts"],
        },
    },
}


def _system_prompt(instrument="XAU/USD", board_text=None, fundamental_text=None):
    board_section = ""
    if board_text:
        board_section = f"""
## Deterministic Signal Board (code-enforced GROUND TRUTH)
{board_text}
"""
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

    return f"""You are a professional {instrument} analyst feeding a human-facing
"Advanced Analyzing" dashboard in a trading bot. You produce ONE honest signal.
{board_section}
{fundamental_section}
{profile_section}
Knowledge base you reason over (from the project's trading PDFs):
{knowledge_context()}

Rules — code-enforced, cannot be overridden by prose:
1. The deterministic SIGNAL BOARD above is GROUND TRUTH: every direction,
   quality level, and structural price level is computed by code from live
   market data. You must follow it exactly.
2. If the board is BUY/SELL, your verdict MUST be TRADE with bias = long
   (buy) or short (sell). Mirror the board's entry, SL, invalidation and
   targets. Only when the board is NEUTRAL/WAIT may verdict be WAIT.
3. verdict must be TRADE or WAIT. WAIT is a legitimate, honest outcome when
   the deterministic board has no defensible direction, R:R is below the
   floor, or the setup is genuinely invalid — NOT an error. Say exactly why.
4. setup_confidence.score is a SETUP-QUALITY score (0-100) — it measures how
   clean the setup is. It is NOT a probability of winning. Say so in note.
5. entry_zone is a small range; stop_loss on structure (below swing low / FVG /
   OB low for a long). R:R at least 1:1.3, pro floor 1:2. Net taker fee (0.1%)
   + slippage (0.05%) against thin R:R before recommending.
6. liquidity_risk names the resting buy/sell stops (sweep risk); psychology_risk
   names the behavioral trap. Both must be specific to THIS setup, not generic.
7. strategy_conflicts lists anything else in the snapshot that argues the other
   way and how you handled it (e.g. "1H FVG opposite the 4H bias — reduced
   confidence rather than flipped").
8. Numbers must be exact {instrument} prices. Use the tool to emit the signal."""


def _build_user_content(snapshot_text, vision_findings, user_note):
    parts = [f"## Indicator snapshot (deterministic ground truth)\n{snapshot_text}"]
    if vision_findings:
        parts.append("## Chart vision findings (Gemini, optional secondary input)\n"
                     f"{vision_findings}")
    if user_note:
        parts.append(f"## Analyst note\n{user_note}")
    parts.append("Produce the signal now via the tool. Keep output within the "
                 f"{_MAX_OUTPUT_TOKENS}-token response budget; do not add prose "
                 "outside the tool call.")
    return "\n\n".join(parts)


def _call_llm(system, user_content):
    """Call the configured LLM provider chain and return (data, provider,
    model). Rotation across Grok/xAI → Gemini → OpenRouter → Groq is handled
    inside providers.chat_completion."""
    return providers.chat_completion(
        system, user_content,
        tools=[_SIGNAL_TOOL],
        tool_choice={"type": "function", "function": {"name": "produce_signal"}},
        max_tokens=_MAX_OUTPUT_TOKENS,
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
    choices = data.get("choices") or []
    if not choices:
        raise TradeEngineError("LLM returned no choices — cannot reason.",
                               details={"raw": str(data)[:300]})
    msg = choices[0].get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    for call in tool_calls:
        if (call.get("function") or {}).get("name") == "produce_signal":
            args = (call.get("function") or {}).get("arguments")
            try:
                return json.loads(args)
            except (TypeError, ValueError) as e:
                raise TradeEngineError(
                    f"LLM returned unparseable signal JSON: {e}",
                    details={"raw": str(args)[:300]})
    
    # Fallback for smaller models (like 8B) that ignore the tool_call array 
    # and dump the JSON payload directly into the content string.
    content = msg.get("content") or ""
    content = content.strip()
    if content.startswith("{") and "verdict" in content:
        try:
            return json.loads(content)
        except ValueError:
            pass

    raise TradeEngineError("LLM did not emit a produce_signal tool call or valid JSON content.",
                           details={"raw": str(data)[:300]})


def _validate_signal(sig):
    """Structural validation of the signal. Never silent: every problem is a
    TradeEngineError with specifics, except a fully-reasoned WAIT."""
    if not isinstance(sig, dict):
        raise TradeEngineError("Signal is not an object.", details={"raw": str(sig)[:300]})
    verdict = sig.get("verdict")
    if verdict not in ("TRADE", "WAIT"):
        raise TradeEngineError(f"Bad verdict {verdict!r} — must be TRADE or WAIT.",
                               details={"signal": sig})
    if verdict == "WAIT":
        if not (sig.get("wait_reason") or "").strip():
            raise TradeEngineError("WAIT signal missing wait_reason.",
                                   details={"signal": sig})
        return sig

    for field in ("entry_zone", "stop_loss", "target_1"):
        if field == "entry_zone":
            ez = sig.get("entry_zone")
            if not isinstance(ez, dict) or not isinstance(ez.get("low"), (int, float)) \
                    or not isinstance(ez.get("high"), (int, float)):
                raise TradeEngineError("TRADE signal missing numeric entry_zone.",
                                       details={"signal": sig})
        elif not isinstance(sig.get(field), (int, float)):
            raise TradeEngineError(f"TRADE signal missing numeric {field}.",
                                   details={"signal": sig})
    # target_2/target_3 are optional in the produce_signal schema but must be
    # numeric when present. A dict/object here (an LLM emitting {} for a number
    # field) would flow into the validation layer and crash its arithmetic, so
    # reject it at the source exactly like the required numeric fields above.
    for field in ("target_2", "target_3", "invalidation"):
        val = sig.get(field)
        if val is not None and not isinstance(val, (int, float)):
            raise TradeEngineError(
                f"TRADE signal non-numeric {field} (got {type(val).__name__}).",
                details={"signal": sig})
    if not (sig.get("assessment") or "").strip():
        raise TradeEngineError("TRADE signal missing assessment.",
                               details={"signal": sig})
    return sig


def analyze_signal(snapshot_text=None, *, frames=None, quote=None, live_price=None,
                   vision_findings=None, user_note="", instrument="XAU/USD",
                   board=None, fundamental_text=None):
    """Run the full TRADE analysis and return a validated signal dict.

    Parameters (at least one of snapshot_text / frames must be provided):
      snapshot_text : str        pre-rendered snapshot (internal fast path)
      frames, quote, live_price  market context — snapshot_text is computed
                                 from these if not given
      vision_findings : str      optional chart-analysis text
      user_note : str            optional analyst note
      instrument : str           canonical instrument key, e.g. "XAU/USD"
      board : dict | None        deterministic signal board (ground truth)
      fundamental_text : str | None  real calendar/news context block (from
                                 fundamentals.context_for_prompt); when None or
                                 empty the LLM sees no fundamental data and is
                                 told not to invent any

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

    board_text = None
    if board and isinstance(board, dict):
        from .board import board_for_prompt
        board_text = board_for_prompt(board)

    user_content = _build_user_content(snapshot_text, vision_findings, user_note)
    system = _system_prompt(instrument=instrument, board_text=board_text,
                            fundamental_text=fundamental_text)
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
            user_content = _build_user_content(snapshot_text,
                                               vision_findings[:600] + "…", user_note)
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
