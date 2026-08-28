import os
import pytest
from advanced.errors import (
    AdvError,
    ConfigError,
    MarketDataError,
    RateLimitError,
    ProviderError,
    TradeEngineError,
    error_envelope,
    _classify_error,
    _sanitize_secrets
)

def test_sanitize_secrets():
    # Setup dummy env var
    os.environ["GROQ_API_KEY"] = "gsk_testkey1234567890abcdefghijklmnopqrstuvwxyz"
    os.environ["TWELVE_DATA_API_KEY"] = "tw_secret123"
    
    raw_msg = "Error: Invalid key gsk_testkey1234567890abcdefghijklmnopqrstuvwxyz or tw_secret123 in request."
    sanitized = _sanitize_secrets(raw_msg)
    
    assert "gsk_testkey" not in sanitized
    assert "tw_secret123" not in sanitized
    assert "[GROQ_API_KEY_REDACTED]" in sanitized
    assert "[TWELVE_DATA_API_KEY_REDACTED]" in sanitized

def test_classify_twelve_data_rate_limit():
    exc = RateLimitError("Twelve Data 1h rate limit exceeded: API speed limit hit", provider="twelve_data")
    msg, code = _classify_error(exc)
    assert "market-data provider has reached its rate limit or quota" in msg
    assert code == "market_data_rate_limit"

def test_classify_twelve_data_auth_failed():
    exc = ConfigError("Twelve Data 4h rejected: apikey parameter is incorrect")
    msg, code = _classify_error(exc)
    assert "configured Twelve Data API credentials were rejected" in msg
    assert code == "market_data_auth_failed"

def test_classify_twelve_data_cooldown():
    exc = MarketDataError("Twelve Data 1h is on cooldown after a recent error: rate limit")
    msg, code = _classify_error(exc)
    assert "cooling down Twelve Data requests" in msg
    assert code == "market_data_unavailable"

def test_classify_llm_rate_limit():
    exc = RateLimitError("Grok rate limit hit: 429 too many requests", provider="grok")
    msg, code = _classify_error(exc)
    assert "G-BRAIN analysis temporarily unavailable" in msg
    assert "rate limit or quota" in msg
    assert code == "provider_rate_limit"

def test_classify_llm_auth_failed():
    exc = ProviderError("Grok rejected the request/key (HTTP 401). Check env vars.", provider="grok", recoverable=False)
    msg, code = _classify_error(exc)
    assert "G-BRAIN provider authentication failed" in msg
    assert "rejected the current API credentials" in msg
    assert code == "provider_auth_failed"

def test_classify_llm_payload_rejected():
    exc = ProviderError("Groq rejected the payload (HTTP 400: Bad Request). Context limit exceeded.", provider="groq", recoverable=False)
    msg, code = _classify_error(exc)
    assert "request payload was rejected by the AI provider" in msg
    assert code == "provider_payload_rejected"

def test_classify_llm_unavailable():
    exc = ProviderError("Grok request failed: connection timeout", provider="grok", recoverable=True)
    msg, code = _classify_error(exc)
    assert "G-BRAIN provider temporarily unavailable" in msg
    assert "did not respond successfully" in msg
    assert code == "provider_unavailable"

def test_classify_unknown_error():
    exc = ValueError("Some internal database corruption or parsing issue")
    msg, code = _classify_error(exc)
    assert "G-BRAIN analysis could not be completed" in msg
    assert code == "provider_unknown_error"

def test_error_envelope_sanitizes_and_redacts():
    os.environ["GROQ_API_KEY"] = "gsk_anotherkey99999"
    exc = ProviderError("Groq key gsk_anotherkey99999 rejected (HTTP 401)", provider="groq")
    
    envelope = error_envelope(exc)
    
    assert envelope["ok"] is False
    assert len(envelope["errors"]) == 1
    err = envelope["errors"][0]
    
    # User-facing values must be clean and classified
    assert "G-BRAIN provider authentication failed" in err["message"]
    assert err["code"] == "provider_auth_failed"
    
    # Original technical details must exist under details but sanitized
    details = err["details"]
    assert details["original_code"] == "provider_error"
    assert "gsk_anotherkey99999" not in details["original_message"]
    assert "[GROQ_API_KEY_REDACTED]" in details["original_message"]

def test_environment_loading_behavior():
    # Verify environment values are read from os.environ
    from advanced.providers import configured_providers, PROVIDER_CHAIN
    
    # Force unset key
    grok_env = next(p["key_env"] for p in PROVIDER_CHAIN if p["name"] == "grok")
    old_val = os.environ.get(grok_env)
    
    try:
        if grok_env in os.environ:
            del os.environ[grok_env]
            
        providers = list(configured_providers())
        assert not any(p["name"] == "grok" for p in providers)
        
        # Now simulate setting it in Railway
        os.environ[grok_env] = "xai-test_new_key"
        providers = list(configured_providers())
        assert any(p["name"] == "grok" for p in providers)
        assert next(p for p in providers if p["name"] == "grok")["key"] == "xai-test_new_key"
        
    finally:
        if old_val is not None:
            os.environ[grok_env] = old_val
        elif grok_env in os.environ:
            del os.environ[grok_env]
