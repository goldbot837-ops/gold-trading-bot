"""
LLM provider router for the advanced package — four-provider rotation:
Grok/xAI → Gemini → OpenRouter → Groq.

  * Grok/xAI (XAI_API_KEY) is the PRIMARY reasoning provider.
  * Gemini (GEMINI_API_KEY) is the second tier — same OpenAI-compatible
    shape — and becomes the de-facto primary when Grok is unconfigured.
  * OpenRouter (OPENROUTER_API_KEY) is the third tier.
  * Groq (GROQ_API_KEY) is the final optional tier; skipped when unconfigured.

Rotation semantics:
  * Transient failures (HTTP 429, 408, 5xx, connection error/timeout) rotate
    to the next configured provider, each with its own retry.
  * Permanent failures (HTTP 400/401/403/404 — bad key or bad request) raise
    immediately: rotating would only mask a real config problem.
  * Every provider that failed is listed in the raised error so the UI shows
    the full story — never a silent fallback.

Keys are read from the environment AT CALL TIME (not import time) so that
rotating a key in Railway → redeploy takes effect with zero code changes, and
no key is ever embedded, logged, or committed.
"""
import logging
import os
import re
import time

import requests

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
        "default_model": "gemini-3-flash-preview",
    },
    {
        "name": "openrouter",
        "label": "OpenRouter",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_MODEL",
        "default_model": "x-ai/grok-4.5",
    },
    {
        "name": "groq",
        "label": "Groq",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "default_model": "llama-3.3-70b-versatile",
    },
]

# Transient codes: rotate. Everything else 4xx is permanent config/request.
# 402 (insufficient credits) is treated as recoverable too: a drained credit
# balance should fall through to the next provider, not hard-fail the pipeline
# (the user can top up and the chain returns to primary automatically).
_RECOVERABLE_CODES = frozenset({402, 408, 429, 500, 502, 503, 504})
_RATE_LIMIT_WAIT_RE = re.compile(r"please try again in (\d+(?:\.\d+)?)s", re.I)

# Hard ceiling on the ENTIRE provider chain. A single healthy call is 5-15s, so
# 60s allows one provider a full attempt plus one retry of a second, but bounds
# worst-case cascading failure (4 providers x 90s each) to a meaningful error.
_TOTAL_TIMEOUT_SECONDS = 60


def _provider_model(p):
    return (os.environ.get(p["model_env"]) or "").strip() or p["default_model"]


def configured_providers():
    """Yield provider dicts that have a key configured, in priority order."""
    for p in PROVIDER_CHAIN:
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


def _post(provider, body):
    """One POST to one provider with a single rate-limit-aware retry. Raises
    RateLimitError (recoverable) or ProviderError (recoverable for transient,
    permanent otherwise)."""
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {provider['key']}"}
    resp = None
    for attempt in (1, 2):
        try:
            resp = requests.post(provider["endpoint"], headers=headers,
                                 json=body, timeout=90)
        except requests.RequestException as e:
            if attempt == 1:
                time.sleep(1.0)
                continue
            raise ProviderError(f"{provider['label']} request failed: {e}",
                                provider=provider["name"], recoverable=True)
        if resp.status_code == 429 and attempt == 1:
            m = _RATE_LIMIT_WAIT_RE.search(resp.text)
            wait_s = min(float(m.group(1)), 45.0) + 1.0 if m else 30.0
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
    if resp.status_code in (400, 401, 403, 404):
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


def chat_completion(system, user, *, tools=None, tool_choice=None,
                    max_tokens=4000):
    """Call the LLM through the provider chain. Returns
    (data, provider_name, model).

    Raises ConfigError when no provider is configured at all, or the
    last/first permanent error otherwise (with every provider attempt in
    `details`). Never silently degrades.
    """
    providers = list(configured_providers())
    if not providers:
        raise ConfigError(
            "No LLM provider configured. Set XAI_API_KEY (primary, Grok/xAI), "
            "GEMINI_API_KEY (Gemini), or OPENROUTER_API_KEY / GROQ_API_KEY "
            "in Railway, then redeploy.")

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
        try:
            data = _post(p, {**body, "model": p["model"]})
            return data, p["name"], p["model"]
        except (RateLimitError, ProviderError) as e:
            attempts.append({"provider": p["name"], "code": e.code,
                             "recoverable": getattr(e, "recoverable", False),
                             "message": e.message})
            if not getattr(e, "recoverable", False):
                # Permanent (bad key/request) — rotating would mask the problem.
                raise
            log.warning("rotating off %s (%s): %s",
                        p["label"], e.code, e.message)
            continue

    if timed_out:
        raise ProviderError(
            "LLM timeout: all providers exceeded the 60s total budget. "
            "Each provider was given a chance but none completed in time — "
            "try again in a minute.",
            provider="all", recoverable=True,
            details={"attempts": attempts})

    # Every provider failed with a recoverable error.
    raise ProviderError(
        "All LLM providers are currently unavailable — Grok/xAI, Gemini, "
        "OpenRouter and Groq all failed transiently. The most recent attempt "
        "is reported below; the underlying failures are in details.",
        provider="all", recoverable=True,
        details={"attempts": attempts})
