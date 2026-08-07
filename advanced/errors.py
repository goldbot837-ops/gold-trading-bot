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


# JSON-serializable error envelope used in every API response that fails.
def error_envelope(exc, *, partial=None):
    """Build the standard failure body: `errors[]` always present, plus any
    `partial` result the caller managed to produce before the failure."""
    if isinstance(exc, AdvError):
        err = exc.to_dict()
    else:
        err = {"code": "unknown_error", "message": str(exc) or repr(exc), "details": {}}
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
