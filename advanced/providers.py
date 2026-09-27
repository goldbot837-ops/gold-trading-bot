"""
LLM provider router for the advanced package — ordered rotation:
Grok/OpenRouter (primary) → Grok/xAI → Gemini → NVIDIA → Groq.

  * Grok via OpenRouter (OPENROUTER_API_KEY) is the FIRST/primary provider.
    All councils and analysis use Grok models (x-ai/grok-4, x-ai/grok-3, etc.)
    routed through OpenRouter.
  * Grok/xAI (XAI_API_KEY) is the second tier — direct xAI endpoint.
  * Gemini (GEMINI_API_KEY) is the third tier — same OpenAI-compatible shape.
  * NVIDIA (NVIDIA_API_KEY) is the fourth tier.
  * Groq (GROQ_API_KEY) is the final optional tier; skipped when unconfigured.

Order is authoritative in PROVIDER_CHAIN below; keep this doc in sync with it.

Rotation semantics:
  * Transient failures (HTTP 402/408/429/5xx, connection error/timeout) rotate
    to the next configured provider, each with its own bounded retry.
  * Permanent failures (HTTP 400/401/403/404 — bad key or bad request) raise
    immediately: rotating would only mask a real config problem.
  * Every provider that failed is listed in the raised error so the UI shows
    the full story — never a silent fallback.

Reliability budget (all of it configurable in advanced/config.py):
  * Per-provider request timeout (default 20s) bounds a single POST.
  * One retry per provider; rate-limit retries wait a capped, bounded backoff.
  * A hard 60 s wall-clock budget bounds the ENTIRE chain — a "more reliable"
    backend must never become one that waits indefinitely.

Observability:
  * Each call is timed; elapsed ms is attached to every failure attempt and to
    the success log line.
  * Token usage (prompt / completion / total) is logged and accumulated per
    provider in the health state.
  * ``provider_health()`` exposes per-provider call / error counts, last status
    and timestamps for the ``/pro/health`` endpoint — never key material.

Keys are read from the environment AT CALL TIME (not import time) so that
rotating a key in Railway → redeploy takes effect with zero code changes, and
no key is ever embedded, logged, or committed.
"""
import logging
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

import requests

from .config import (
    CIRCUIT_BREAKER_COOLDOWN_SECONDS,
    CIRCUIT_BREAKER_THRESHOLD,
    PER_PROVIDER_TIMEOUT_SECONDS,
    RATE_LIMIT_WAIT_CAP_SECONDS,
    TOTAL_TIMEOUT_SECONDS,
)
from .errors import ConfigError, ProviderError, RateLimitError

log = logging.getLogger("advanced.providers")

# Ordered provider chain — first is primary. Each entry:
#   name        stable slug used in logs/errors/UI
#   endpoint    OpenAI-compatible chat/completions URL
#   key_env     Railway env var holding the API key (never a literal key)
#   model_env   optional env var to override the model
#   default_model
PROVIDER_CHAIN = [
    {
        "name": "openrouter_grok",
        "label": "OpenAI GPT-OSS-120B (OpenRouter)",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_MODEL",
        "default_model": "openai/gpt-oss-120b",
    },
    {
        "name": "grok",
        "label": "Grok/xAI",
        "endpoint": "https://api.x.ai/v1/chat/completions",
        "key_env": "XAI_API_KEY",
        "model_env": "XAI_MODEL",
        "default_model": "grok-4",
    },
    {
        "name": "gemini",
        "label": "Gemini",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key_env": "GEMINI_API_KEY",
        "model_env": "GEMINI_MODEL",
        "default_model": "gemini-2.5-flash",
    },
    {
        "name": "nvidia",
        "label": "NVIDIA NIM",
        "endpoint": "https://integrate.api.nvidia.com/v1/chat/completions",
        "key_env": "NVIDIA_API_KEY",
        "model_env": "NVIDIA_MODEL",
        "default_model": "meta/llama-3.3-70b-instruct",
    },
    {
        "name": "groq",
        "label": "Groq",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "default_model": "openai/gpt-oss-120b",
    },
]

# Transient codes: rotate. Everything else 4xx is permanent config/request.
# 402 (insufficient credits) and 410 (model deprecated/gone) are treated as recoverable:
# a drained balance or retired model falls through to the next provider instead of crashing.
_RECOVERABLE_CODES = frozenset({402, 408, 410, 413, 429, 500, 502, 503, 504})
_RATE_LIMIT_WAIT_RE = re.compile(r"please try again in (\d+(?:\.\d+)?)s", re.I)

# ── Reliability budget ────────────────────────────────────────────────────────
# Per-provider POST timeout (bounds a single HTTP attempt).
_PER_PROVIDER_TIMEOUT = PER_PROVIDER_TIMEOUT_SECONDS
# Total wall-clock budget for the ENTIRE provider chain.
_TOTAL_TIMEOUT_SECONDS = TOTAL_TIMEOUT_SECONDS
# Cap on the rate-limit wait before a retry within a single provider.
_RATE_LIMIT_WAIT_CAP = RATE_LIMIT_WAIT_CAP_SECONDS
# Sleep between the two attempts per provider (connection-error retry).
_RETRY_SLEEP_SECONDS = 1.0
# Each provider gets exactly this many attempts before rotating.
_PER_PROVIDER_ATTEMPTS = 2

# ── Circuit breaker ───────────────────────────────────────────────────────────
# A provider with this many consecutive recoverable failures is tripped OPEN
# (skipped in rotation) until the cooldown elapses, then allowed one trial
# attempt. Stops a degraded provider being hammered on every analysis. A
# permanent failure (bad key / bad request) never trips the breaker — it
# raises immediately so the real config problem stays visible.
_CIRCUIT_THRESHOLD = CIRCUIT_BREAKER_THRESHOLD
_CIRCUIT_COOLDOWN  = CIRCUIT_BREAKER_COOLDOWN_SECONDS


# ── Provider health state ─────────────────────────────────────────────────────
# Thread-safe snapshot of per-provider health, surfaced by provider_health().
_health_lock = threading.Lock()
_PROVIDER_HEALTH = {}


def _ensure_health(name):
    """Create a blank health entry if one doesn't exist. Caller must hold
    ``_health_lock``."""
    if name not in _PROVIDER_HEALTH:
        _PROVIDER_HEALTH[name] = {
            "total_calls": 0,
            "errors": 0,
            "consecutive_failures": 0,
            "last_status": "idle",
            "last_error_code": None,
            "last_error": None,
            "last_elapsed_ms": None,
            "last_success_at": None,
            "last_error_at": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "circuit_state": "closed",
            "circuit_opened_at": None,
            "circuit_skipped": 0,
        }
    return _PROVIDER_HEALTH[name]


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _note_success(name, elapsed_ms, usage=None):
    with _health_lock:
        h = _ensure_health(name)
        h["total_calls"] += 1
        h["consecutive_failures"] = 0
        h["last_status"] = "ok"
        h["last_elapsed_ms"] = elapsed_ms
        h["last_success_at"] = _now_iso()
        h["circuit_state"] = "closed"
        h["circuit_opened_at"] = None
        if usage:
            h["prompt_tokens"] += usage.get("prompt_tokens") or 0
            h["completion_tokens"] += usage.get("completion_tokens") or 0
            h["total_tokens"] += usage.get("total_tokens") or 0


def _note_failure(name, code, message, elapsed_ms, recoverable=True):
    with _health_lock:
        h = _ensure_health(name)
        h["total_calls"] += 1
        h["errors"] += 1
        h["consecutive_failures"] += 1
        h["last_status"] = "error"
        h["last_error_code"] = code
        h["last_error"] = (message or "")[:200]
        h["last_elapsed_ms"] = elapsed_ms
        h["last_error_at"] = _now_iso()
        # Trip the breaker only on recoverable failures — a permanent config
        # error (bad key / bad request) must stay loud, never silently skipped.
        if recoverable and h["consecutive_failures"] >= _CIRCUIT_THRESHOLD:
            if h["circuit_state"] != "open":
                h["circuit_state"] = "open"
                h["circuit_opened_at"] = _now_iso()
                log.warning("%s circuit OPEN — skipping in rotation", name)


def _note_skipped(name):
    """Record that a tripped provider was skipped this round."""
    with _health_lock:
        h = _ensure_health(name)
        h["circuit_skipped"] += 1
        h["last_status"] = "circuit-open"
        h["last_error"] = "circuit open — skipped in rotation"
        h["last_error_at"] = _now_iso()


def _circuit_open(name):
    """True if provider's circuit is OPEN and the cooldown hasn't elapsed.

    When the cooldown HAS elapsed the breaker transitions to HALF-OPEN: the
    provider is allowed one trial attempt. A success closes it (see
    _note_success); a failure re-opens it from the trial's timestamp.
    """
    with _health_lock:
        h = _ensure_health(name)
        if h.get("circuit_state") != "open":
            return False
        opened = h.get("circuit_opened_at")
        if not opened:
            h["circuit_state"] = "closed"
            return False
        try:
            opened_dt = datetime.fromisoformat(opened)
        except Exception:
            opened_dt = None
        if opened_dt is None:
            h["circuit_state"] = "closed"
            return False
        if (datetime.now(timezone.utc) - opened_dt).total_seconds() < _CIRCUIT_COOLDOWN:
            return True
        h["circuit_state"] = "half-open"
        return False


def provider_health():
    """Per-provider health snapshot for the ``/pro/health`` endpoint.

    Includes call counts, error rates, last timestamps and accumulated token
    usage — never API key material. Providers without a configured key are
    listed as ``configured: false``; providers never yet called show
    ``last_status: "idle"``.
    """
    snapshot = {}
    with _health_lock:
        for p in PROVIDER_CHAIN:
            name = p["name"]
            h = _PROVIDER_HEALTH.get(name)
            row = dict(h) if h is not None else {"state": "idle"}
            row["configured"] = bool((os.environ.get(p["key_env"]) or "").strip())
            row["model"] = _provider_model(p)
            snapshot[name] = row
    return snapshot


# ── Provider resolution ───────────────────────────────────────────────────────

def _provider_model(p):
    return (os.environ.get(p["model_env"]) or "").strip() or p["default_model"]


def configured_providers(groq_only=False):
    """Yield provider dicts that have a key configured, in priority order."""
    for p in PROVIDER_CHAIN:
        if groq_only and p["name"] != "groq":
            continue
        key = (os.environ.get(p["key_env"]) or "").strip()
        if key:
            yield {**p, "key": key, "model": _provider_model(p)}


def has_any_provider():
    return any(p["key"] for p in configured_providers())


def provider_summary():
    """For the UI/health endpoint: which providers are configured (bool only —
    never the keys)."""
    return {p["name"]: (bool((os.environ.get(p["key_env"]) or "").strip()),
                        _provider_model(p)) for p in PROVIDER_CHAIN}


# ── Single-provider POST ──────────────────────────────────────────────────────

def _post(provider, body):
    """One POST to one provider with a single rate-limit-aware retry. Raises
    RateLimitError (recoverable) or ProviderError (recoverable for transient,
    permanent otherwise).

    The per-provider timeout (``_PER_PROVIDER_TIMEOUT``) bounds every attempt;
    a call that exceeds it is treated as a connection error and retried once.
    """
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {provider['key']}"}
    if provider["name"] in ("openrouter_grok", "openrouter"):
        headers["HTTP-Referer"] = "https://goldbot.terminal"
        headers["X-Title"] = "GoldBot"
    resp = None
    for attempt in range(_PER_PROVIDER_ATTEMPTS):
        try:
            resp = requests.post(provider["endpoint"], headers=headers,
                                 json=body, timeout=_PER_PROVIDER_TIMEOUT)
        except requests.RequestException as e:
            if attempt == 0:
                time.sleep(_RETRY_SLEEP_SECONDS)
                continue
            raise ProviderError(f"{provider['label']} request failed: {e}",
                                provider=provider["name"], recoverable=True)
        if resp.status_code == 429 and attempt == 0:
            m = _RATE_LIMIT_WAIT_RE.search(resp.text)
            wait_s = (min(float(m.group(1)), _RATE_LIMIT_WAIT_CAP) + 1.0
                      if m else _RATE_LIMIT_WAIT_CAP + 1.0)
            log.warning("%s rate-limited — waiting %.1fs then retrying once",
                        provider["label"], wait_s)
            time.sleep(wait_s)
            continue
        break
    if resp is None:
        raise ProviderError(f"{provider['label']} request failed (no response)",
                            provider=provider["name"], recoverable=True)
    if resp.status_code == 429:
        raise RateLimitError(
            f"{provider['label']} rate limit hit — try again in a minute. "
            f"({resp.text[:160]})", provider=provider["name"])
    if resp.status_code == 400:
        log.error("Provider HTTP 400 Raw Response: %s", resp.text)
        try:
            err_json = resp.json()
            err_msg = err_json.get("error", {}).get("message", "")
            err_code = err_json.get("error", {}).get("code", "")
            if err_code == "tool_use_failed" or "tool" in err_msg.lower():
                raise ProviderError(
                    f"{provider['label']} tool call failed: {err_msg}",
                    provider=provider["name"], recoverable=True, code="tool_use_failed")
        except ProviderError:
            raise
        except Exception:
            pass
        raise ProviderError(
            f"{provider['label']} rejected the payload (HTTP 400: Bad Request). "
            f"The input might exceed context limits or violate content policies. "
            f"Please shorten your user note or clear your chart.",
            provider=provider["name"], recoverable=False)
    if resp.status_code in (401, 403, 404):
        raise ProviderError(
            f"{provider['label']} rejected the request/key (HTTP "
            f"{resp.status_code}). Check the {provider['key_env']} env var in "
            f"Railway — this is a config problem, not a transient outage.",
            provider=provider["name"], recoverable=False)
    if not resp.ok:
        log.warning("%s returned %s: %s", provider["label"],
                    resp.status_code, resp.text[:300])
        raise ProviderError(
            f"{provider['label']} returned HTTP {resp.status_code}: "
            f"{resp.text[:200]}", provider=provider["name"],
            recoverable=resp.status_code in _RECOVERABLE_CODES)
    return resp.json()


# ── Provider chain ────────────────────────────────────────────────────────────

def chat_completion(system, user, *, tools=None, tool_choice=None,
                    max_tokens=4000, groq_only=False):
    """Call the LLM through the provider chain. Returns
    ``(data, provider_name, model)``.

    Reliability:
      * Each provider gets exactly one retry (bounded by its per-provider
        timeout) before rotating.
      * A hard total-chain timeout (``_TOTAL_TIMEOUT_SECONDS``) bounds wall-
        clock latency even when all providers are slow.
      * Permanent failures (bad key / bad request) raise immediately — no
        rotation to mask the real config problem.
      * When groq_only is True, restricts execution strictly to Groq without rotating.

    Raises ConfigError when no provider is configured at all, or the
    last / first permanent error otherwise (with every provider attempt in
    ``details``). Never silently degrades.
    """
    providers = list(configured_providers(groq_only=groq_only))
    if not providers:
        if groq_only:
            raise ConfigError(
                "Groq LLM provider is not configured. Set GROQ_API_KEY in Railway, then redeploy.")
        raise ConfigError(
            "No LLM provider configured. Set GROQ_API_KEY (primary, Groq), "
            "NVIDIA_API_KEY, XAI_API_KEY, GEMINI_API_KEY, or OPENROUTER_API_KEY in Railway, then redeploy.")

    body = {
        "model": None,  # filled per provider
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools
    if tool_choice:
        body["tool_choice"] = tool_choice

    attempts = []
    timed_out = False
    started = time.monotonic()
    for p in providers:
        if time.monotonic() - started > _TOTAL_TIMEOUT_SECONDS:
            timed_out = True
            break
        # Skip providers whose circuit breaker is OPEN (consecutive failures
        # tripped it) — try the next configured provider instead.
        if _circuit_open(p["name"]):
            _note_skipped(p["name"])
            attempts.append({
                "provider": p["name"],
                "code": "circuit_open",
                "recoverable": True,
                "elapsed_ms": 0,
                "message": "circuit open — skipped in rotation (too many failures)",
            })
            log.warning("%s circuit OPEN — skipping this round", p["label"])
            continue
        attempt_start = time.monotonic()
        try:
            active_body = dict(body)
            is_json_mode = "8b" in p["model"].lower() or "gpt-oss" in p["model"].lower() or p["name"] in ("groq", "openrouter_grok")
            if is_json_mode and tools:
                active_body.pop("tools", None)
                active_body.pop("tool_choice", None)
                example_json = '''{
  "verdict": "TRADE",
  "bias": "long",
  "market_condition": "4H bullish / 1H ranging",
  "thesis": "Price swept structure into key zone with RSI divergence. Bullish block tap at entry supports long setup with structural SL below stop_loss.",
  "market_regime": "RETRACEMENT",
  "concepts_used": ["FVG_alignment", "order_block_tap", "liquidity_sweep", "RSI_divergence"],
  "confidence": "HIGH",
  "board_agreement": "AGREE",
  "board_explanation": "Board says LONG because FVG + order block confluence. I agree because structure confirms bullish OB tap and RSI supports upside.",
  "entry_zone": {"low": 100.10, "high": 102.50},
  "invalidation": 95.00,
  "stop_loss": 96.50,
  "target_1": 110.00,
  "target_2": 120.00,
  "target_3": 130.00,
  "reward_risk": "1:2.5",
  "technical_reasons": ["Price swept Asian low", "4H FVG filled"],
  "fundamental_reasons": ["DXY is dropping"],
  "offering_analysis": "London open volatility",
  "liquidity_risk": "Sell stops below 98",
  "psychology_risk": "Fear of missing out on the initial spike",
  "invalidation_conditions": ["1H candle closes below 95"],
  "assessment": "High probability mean reversion with multiple confluences aligned",
  "setup_confidence": {"score": 85, "label": "High", "note": "Clean structure — setup quality, not a win probability"},
  "strategy_conflicts": ["Daily is slightly bearish"]
}'''
                json_instructions = (
                    "\n\nCRITICAL INSTRUCTION: You are an AI trading analyst. You MUST output your final trading signal "
                    "as a raw JSON object. DO NOT wrap it in markdown block quotes. "
                    "You must POPULATE the JSON with your actual analysis values! "
                    f"Your output MUST exactly match the keys and structure of this example:\n\n{example_json}"
                    "\n\nMANDATORY: You MUST fill these reasoning fields — they are REQUIRED, not optional:"
                    "\n- thesis: 1-2 sentences of YOUR independent reasoning (not the board's)"
                    "\n- market_regime: exactly one of TRENDING, RANGING, RETRACEMENT, REVERSAL, BREAKOUT"
                    "\n- concepts_used: list the trading concepts you applied (FVG, order block, liquidity sweep, etc.)"
                    "\n- confidence: HIGH, MEDIUM, or LOW — must match your setup_confidence score"
                    "\n- board_agreement: AGREE, PARTIAL, or DISAGREE"
                    "\n- board_explanation: state what the board says and WHY you agree/disagree"
                    "\nAn empty thesis, UNKNOWN regime, or empty concepts_used means you did not reason — that is NOT acceptable."
                )
                active_body["messages"] = [
                    {"role": "system", "content": system + json_instructions},
                    {"role": "user", "content": user},
                ]

            data = _post(p, {**active_body, "model": p["model"]})

            if is_json_mode and tools:
                msg_obj = data.get("choices", [{}])[0].get("message", {})
                raw_json = (msg_obj.get("content") or msg_obj.get("reasoning") or "").strip()
                if raw_json.startswith("```"):
                    parts = raw_json.split("```")
                    if len(parts) >= 2:
                        raw_json = parts[1]
                        if raw_json.startswith("json"):
                            raw_json = raw_json[4:]
                        raw_json = raw_json.strip()
                start_idx = raw_json.find("{")
                end_idx = raw_json.rfind("}")
                if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                    raw_json = raw_json[start_idx:end_idx+1]
                tool_name = tools[0].get("function", {}).get("name") if (isinstance(tools, list) and len(tools) > 0 and isinstance(tools[0], dict) and "function" in tools[0]) else "produce_signal"
                data["choices"][0]["message"]["tool_calls"] = [{
                    "function": {
                        "name": tool_name,
                        "arguments": raw_json
                    }
                }]
            elapsed_ms = round((time.monotonic() - attempt_start) * 1000)
            usage = data.get("usage") or {}
            _note_success(p["name"], elapsed_ms, usage)
            log.info("%s (%s) OK in %.0fms — prompt %s / completion %s tokens",
                     p["label"], p["model"], elapsed_ms,
                     usage.get("prompt_tokens", "—"),
                     usage.get("completion_tokens", "—"))
            return data, p["name"], p["model"]
        except (RateLimitError, ProviderError) as e:
            elapsed_ms = round((time.monotonic() - attempt_start) * 1000)
            _note_failure(p["name"], e.code, e.message, elapsed_ms,
                          recoverable=getattr(e, "recoverable", False))
            attempts.append({
                "provider": p["name"],
                "code": e.code,
                "recoverable": getattr(e, "recoverable", False),
                "elapsed_ms": elapsed_ms,
                "message": e.message,
            })
            if groq_only:
                log.error("Groq provider failed in Groq-only mode: %s", e.message)
                raise ProviderError(
                    f"Groq LLM provider failed: {e.message}",
                    provider="groq", recoverable=False,
                    details={"attempts": attempts})
            if not getattr(e, "recoverable", False):
                # Permanent (bad key/request) — rotating would mask the problem.
                raise
            log.warning("rotating off %s (%s): %s",
                        p["label"], e.code, e.message)
            continue

    if timed_out:
        raise ProviderError(
            f"LLM timeout: all providers exceeded the {_TOTAL_TIMEOUT_SECONDS}s "
            "total budget. Each provider was given a chance but none completed "
            "in time — try again in a minute.",
            provider="all", recoverable=True,
            details={"attempts": attempts})

    # Every provider failed with a recoverable error.
    raise ProviderError(
        "All LLM providers are currently unavailable — Grok/xAI, Groq and "
        "OpenRouter failed transiently. The most recent attempt "
        "is reported below; the underlying failures are in details.",
        provider="all", recoverable=True,
        details={"attempts": attempts})
