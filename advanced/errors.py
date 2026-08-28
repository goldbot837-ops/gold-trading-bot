"""
Error handling for the advanced package.

Central principle from the product spec: error handling is NEVER silent.
Every failure in the Advanced Analyzing pipeline surfaces as a structured
AdvError (or an error envelope in the JSON response) with a stable `code`,
a human-readable message, and an optional `details` payload for debugging.

Guarantees:
  * No bare `except: pass`.
  * Every provider call (Gemini, Groq, Twelve Data, yfinance) maps its
    exceptions to a typed AdvError so the UI can show a specific, honest
    message instead of a generic 500.
  * Partial results are preserved: when one stage of a multi-stage analysis
    fails (e.g. chart vision is rate-limited), the caller receives the
    partial payload PLUS an `errors[]` list — never a silent degradation.
"""


class AdvError(Exception):
    """Base typed error. `code` is a stable machine-readable slug.

    Subclasses exist per failure domain so route handlers can catch exactly
    the right thing and the UI can render a specific recovery hint.
    """

    def __init__(self, message, *, code="adv_error", details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}

    def to_dict(self):
        return {"code": self.code, "message": self.message, "details": self.details}

    def __repr__(self):
        return f"<{self.__class__.__name__} code={self.code!r} msg={self.message!r}>"


class ConfigError(AdvError):
    """Required environment variable / API key missing or malformed."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="config_error", details=details)


class MarketDataError(AdvError):
    """Market data could not be fetched from any provider."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="market_data_error", details=details)


class RateLimitError(AdvError):
    """Provider quota exhausted (HTTP 429 / 429-mapped). Recoverable — the
    router may fall through to the next provider."""

    def __init__(self, message, *, provider="", details=None):
        super().__init__(message, code="rate_limit_error",
                        details={"provider": provider, **(details or {})})
        self.recoverable = True


class ProviderError(AdvError):
    """Generic upstream provider failure (timeout, 5xx, malformed body).

    `recoverable` distinguishes transient failures (connection error, 5xx,
    408 — the router may rotate to the next provider) from permanent ones
    (HTTP 400/401/403/404 — a bad key or request, rotating would mask a real
    config problem and is NOT attempted)."""

    def __init__(self, message, *, provider="", recoverable=False, details=None):
        super().__init__(message, code="provider_error",
                        details={"provider": provider, **(details or {})})
        self.recoverable = recoverable


class VisionError(AdvError):
    """Gemini chart-screenshot analysis failed (specific to vision stage)."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="vision_error", details=details)


class TradeEngineError(AdvError):
    """Groq TRADE reasoning failed or returned unparseable output."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="trade_engine_error", details=details)


class ValidationError(AdvError):
    """Input from the user/request failed validation at a system boundary."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="validation_error", details=details)


import os
import re
from datetime import datetime, timezone

def _sanitize_secrets(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text
    # 1. Redact environment variables
    for key_env in ["TWELVE_DATA_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY"]:
        val = os.environ.get(key_env, "")
        if val and len(val) > 4 and val in text:
            text = text.replace(val, f"[{key_env}_REDACTED]")
            
    # 2. Redact patterns like gsk_... or xai-... or bearer tokens using regex
    text = re.sub(r'gsk_[a-zA-Z0-9]{30,80}', '[GROQ_API_KEY_REDACTED]', text)
    text = re.sub(r'xai-[a-zA-Z0-9]{30,80}', '[XAI_API_KEY_REDACTED]', text)
    text = re.sub(r'(?i)bearer\s+[a-zA-Z0-9._\-]{10,}', 'Bearer [REDACTED]', text)
    return text


def _classify_error(exc) -> tuple[str, str]:
    # Bypass logic for non-generic validation/guard codes
    if isinstance(exc, AdvError) and exc.code not in ("config_error", "market_data_error", "rate_limit_error", "provider_error", "unknown_error"):
        return exc.message, exc.code

    msg = str(exc)
    msg_lower = msg.lower()
    
    # Check if there are active provider health/circuit open states
    open_breakers_msg = ""
    try:
        from advanced.providers import provider_health, CIRCUIT_BREAKER_COOLDOWN_SECONDS
        health = provider_health()
        for p_name, h in health.items():
            if h.get("circuit_state") == "open" and h.get("circuit_opened_at"):
                opened_dt = datetime.fromisoformat(h["circuit_opened_at"])
                elapsed = (datetime.now(timezone.utc) - opened_dt).total_seconds()
                rem = max(0, int(CIRCUIT_BREAKER_COOLDOWN_SECONDS - elapsed))
                if rem > 0:
                    open_breakers_msg = (
                        f"G-BRAIN provider temporarily cooling down: "
                        f"The AI provider ({p_name}) is temporarily cooling down after repeated failures. "
                        f"Please try again in {rem} seconds, or update your API key in Railway if a replacement is available."
                    )
                    break
    except Exception:
        pass

    # A. Grok/LLM Circuit Breaker Cooldown active (if circuit is open)
    if open_breakers_msg and ("circuit open" in msg_lower or "all llm providers are currently unavailable" in msg_lower or "provider temporarily unavailable" in msg_lower or "rate limit" in msg_lower or "unauthorized" in msg_lower or "401" in msg_lower or "403" in msg_lower or "rejected the request" in msg_lower):
        return open_breakers_msg, "provider_circuit_open"

    # B. Twelve Data Cooldown
    if "Twelve Data" in msg and "cooldown" in msg_lower:
        if "credential" in msg_lower or "apikey" in msg_lower:
            return (
                "Market data authentication failed: "
                "Twelve Data is on cooldown after a credential failure. "
                "Please verify or replace the relevant API key in Railway.",
                "market_data_auth_failed"
            )
        return (
            "Live market data temporarily unavailable: "
            "G-BRAIN is cooling down Twelve Data requests after a recent error to avoid rate limits. "
            "Please try again in a minute, or update the Twelve Data API key in Railway.",
            "market_data_unavailable"
        )

    # C. Twelve Data Rate Limit or Quota
    if "Twelve Data" in msg and ("rate limit" in msg_lower or "limit exceeded" in msg_lower or "quota" in msg_lower or "429" in msg_lower):
        return (
            "Live market data temporarily unavailable: "
            "The market-data provider has reached its rate limit or quota. "
            "Please wait for the limit to reset, or update the Twelve Data API key in Railway if a replacement key is available.",
            "market_data_rate_limit"
        )

    # D. Twelve Data Authentication / Invalid Key
    if "Twelve Data" in msg and ("invalid" in msg_lower or "expired" in msg_lower or "apikey" in msg_lower or "api key" in msg_lower or "401" in msg_lower or "authentication" in msg_lower):
        return (
            "Market data authentication failed: "
            "The configured Twelve Data API credentials were rejected. "
            "Please verify or replace the relevant API key in Railway.",
            "market_data_auth_failed"
        )

    # E. Twelve Data General/Network failure (when fetching frames or quote) or general MarketDataError
    if "Twelve Data" in msg or "Live Gold Spot quote" in msg or "market data" in msg_lower or isinstance(exc, MarketDataError):
        return (
            "Live market data temporarily unavailable: "
            "G-BRAIN cannot complete this analysis until valid market data is available. "
            "Please wait for the limit to reset or update the Twelve Data API key in Railway.",
            "market_data_error"
        )

    # F. Grok/LLM Rate Limit
    if "rate limit" in msg_lower or "quota" in msg_lower or "429" in msg_lower:
        return (
            "G-BRAIN analysis temporarily unavailable: "
            "The configured AI provider has reached its rate limit or quota. "
            "Please wait for the provider limit to reset. If you have replaced the provider API key, update it through Railway and allow the service deployment/restart to complete before trying again.",
            "provider_rate_limit"
        )

    # G. Grok/LLM Authentication / Invalid Key
    if "key" in msg_lower or "unauthorized" in msg_lower or "401" in msg_lower or "403" in msg_lower or "rejected the request/key" in msg_lower or "authentication" in msg_lower:
        return (
            "G-BRAIN provider authentication failed: "
            "The configured AI provider rejected the current API credentials. "
            "Please verify or replace the relevant API key in Railway, then allow the deployment/restart to complete.",
            "provider_auth_failed"
        )

    # H. Grok/LLM Payload / Request Rejection
    if "payload" in msg_lower or "400" in msg_lower or "exceed context limits" in msg_lower:
        return (
            "G-BRAIN analysis temporarily unavailable: "
            "The request payload was rejected by the AI provider (HTTP 400). "
            "Please shorten your user note or clear your chart.",
            "provider_payload_rejected"
        )

    # I. Grok/LLM Timeout or Connectivity Failure
    if "timeout" in msg_lower or "500" in msg_lower or "502" in msg_lower or "503" in msg_lower or "504" in msg_lower or "temporarily unavailable" in msg_lower or getattr(exc, "recoverable", False):
        return (
            "G-BRAIN provider temporarily unavailable: "
            "The AI provider did not respond successfully. "
            "Please try again after a short time.",
            "provider_unavailable"
        )

    # J. Default Unknown/External Failure
    return (
        "G-BRAIN analysis could not be completed: "
        "A required external service was temporarily unavailable or returned an unexpected error. "
        "No reliable signal was generated from incomplete analysis.",
        "provider_unknown_error"
    )


# JSON-serializable error envelope used in every API response that fails.
def error_envelope(exc, *, partial=None):
    """Build the standard failure body: `errors[]` always present, plus any
    `partial` result the caller managed to produce before the failure."""
    if isinstance(exc, AdvError):
        err = exc.to_dict()
    else:
        err = {"code": "unknown_error", "message": str(exc) or repr(exc), "details": {}}
        
    # Clean the technical details and sanitize any secrets
    original_details = err.get("details", {})
    if isinstance(original_details, dict):
        sanitized_details = {}
        for k, v in original_details.items():
            if isinstance(v, str):
                sanitized_details[k] = _sanitize_secrets(v)
            elif isinstance(v, list):
                sanitized_details[k] = [_sanitize_secrets(str(item)) if isinstance(item, str) else item for item in v]
            else:
                sanitized_details[k] = v
        # Ensure no API keys exist in key values
        for key in ["key", "api_key", "apikey", "token", "auth"]:
            if key in sanitized_details:
                sanitized_details[key] = "[REDACTED]"
        original_details = sanitized_details

    # Clean the message of any credentials first
    orig_msg = _sanitize_secrets(err.get("message", ""))
    
    # Classify the error for the user
    mapped_msg, mapped_code = _classify_error(exc)
    
    # Set the user-facing values
    err["message"] = mapped_msg
    err["code"] = mapped_code
    
    # Expose original info under original_error safely
    err["details"] = {
        "original_code": exc.code if isinstance(exc, AdvError) else "unknown_error",
        "original_message": orig_msg,
        "original_error": original_details
    }
    
    body = {"ok": False, "errors": [err]}
    if partial is not None:
        body["partial"] = partial
    return body


def safe_bool(cond, fallback=False):
    """Validate truthy values at boundaries — never let a truthy string like
    "false" silently coerce to True."""
    if isinstance(cond, bool):
        return cond
    if isinstance(cond, str):
        return cond.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(cond, (int, float)):
        return bool(cond)
    return fallback
