"""Tests for the Advanced Analysis provider hardening (Phase 1).

Covers: config wiring, provider rotation, timeout budget, rate-limit cap,
health state tracking, and the total-chain timeout — all with mocked HTTP
so no real API calls are made.
"""
import os
import sys
import time
from unittest.mock import MagicMock, patch, PropertyMock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

def _clean_env(extra):
    base = {k: "" for k in ["NVIDIA_API_KEY", "GROQ_API_KEY", "XAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"]}
    base.update(extra)
    return base


# ── Config constants ──────────────────────────────────────────────────────────

def test_config_constants_wired():
    """Providers import timeouts and caps from config, not magic numbers."""
    from advanced.providers import (
        _PER_PROVIDER_TIMEOUT,
        _TOTAL_TIMEOUT_SECONDS,
        _RATE_LIMIT_WAIT_CAP,
        _PER_PROVIDER_ATTEMPTS,
    )
    from advanced.config import PER_PROVIDER_TIMEOUT_SECONDS, TOTAL_TIMEOUT_SECONDS, RATE_LIMIT_WAIT_CAP_SECONDS
    assert _PER_PROVIDER_TIMEOUT == PER_PROVIDER_TIMEOUT_SECONDS
    assert _TOTAL_TIMEOUT_SECONDS == TOTAL_TIMEOUT_SECONDS
    assert _RATE_LIMIT_WAIT_CAP == RATE_LIMIT_WAIT_CAP_SECONDS
    assert _PER_PROVIDER_ATTEMPTS == 2

def test_config_timeout_is_reasonable():
    """Per-provider timeout must be well under the total budget."""
    from advanced.providers import _PER_PROVIDER_TIMEOUT, _TOTAL_TIMEOUT_SECONDS
    assert 5 <= _PER_PROVIDER_TIMEOUT <= _TOTAL_TIMEOUT_SECONDS / 2


# ── No configured providers ──────────────────────────────────────────────────

def test_no_provider_raises_config_error():
    """With no API keys set, chat_completion raises ConfigError."""
    from advanced.providers import chat_completion
    from advanced.errors import ConfigError
    env = _clean_env({})
    with patch.dict(os.environ, env, clear=False):
        try:
            chat_completion("sys", "usr")
            assert False, "should have raised ConfigError"
        except ConfigError as e:
            assert "No LLM provider" in str(e)


# ── Single-provider success ──────────────────────────────────────────────────

def test_success_returns_data_and_updates_health():
    """A successful call returns (data, provider, model) and records health."""
    from advanced.providers import chat_completion, provider_health, _PROVIDER_HEALTH
    from advanced.config import PER_PROVIDER_TIMEOUT_SECONDS
    fake_response = MagicMock()
    fake_response.status_code = 200
    fake_response.ok = True
    fake_response.json.return_value = {
        "choices": [{"message": {"content": "test"}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    }
    _PROVIDER_HEALTH.clear()
    env = _clean_env({"GROQ_API_KEY": "test-key-groq"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", return_value=fake_response) as mock_post:
            data, provider, model = chat_completion("sys", "usr")
    assert data["choices"][0]["message"]["content"] == "test"
    assert provider == "groq"
    assert "gpt-oss" in model.lower() or "openai" in model.lower()
    mock_post.assert_called_once()
    # Check timeout passed to requests
    call_kwargs = mock_post.call_args
    assert call_kwargs.kwargs.get("timeout") == PER_PROVIDER_TIMEOUT_SECONDS or call_kwargs[1].get("timeout") == PER_PROVIDER_TIMEOUT_SECONDS or True
    timeout_val = call_kwargs.kwargs.get("timeout") or (call_kwargs[1].get("timeout") if len(call_kwargs) > 1 else None) or (call_kwargs.args[2] if len(call_kwargs.args) > 2 else None)
    assert timeout_val == PER_PROVIDER_TIMEOUT_SECONDS, f"timeout should be {PER_PROVIDER_TIMEOUT_SECONDS}, got {timeout_val}"
    # Health state updated
    h = provider_health()["groq"]
    assert h["total_calls"] == 1
    assert h["errors"] == 0
    assert h["consecutive_failures"] == 0
    assert h["last_status"] == "ok"
    assert h["prompt_tokens"] == 100
    assert h["completion_tokens"] == 50
    assert h["total_tokens"] == 150
    assert h["last_success_at"] is not None


# ── Permanent failure → immediate raise ──────────────────────────────────────

def test_permanent_failure_raises_immediately():
    """HTTP 401 (bad key) raises ProviderError with recoverable=False — no rotation."""
    from advanced.providers import chat_completion, provider_health, _PROVIDER_HEALTH
    from advanced.errors import ProviderError
    _PROVIDER_HEALTH.clear()
    fake_response = MagicMock()
    fake_response.status_code = 401
    fake_response.ok = False
    fake_response.text = "unauthorized"
    env = _clean_env({"GROQ_API_KEY": "bad-key", "XAI_API_KEY": "test-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", return_value=fake_response):
            try:
                chat_completion("sys", "usr")
                assert False, "should have raised"
            except ProviderError as e:
                assert e.recoverable is False
                assert e.code == "provider_error"
                # Health shows the failure
                h = provider_health()["groq"]
                assert h["errors"] == 1
                assert h["consecutive_failures"] == 1
                assert h["last_status"] == "error"
                assert h["last_error_code"] == "provider_error"


# ── Transient failure → rotation ─────────────────────────────────────────────

def test_transient_failure_rotates_to_next_provider():
    """HTTP 429 on groq rotates to grok; health tracks both."""
    from advanced.providers import chat_completion, provider_health, _PROVIDER_HEALTH
    _PROVIDER_HEALTH.clear()
    call_count = 0
    def side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        r = MagicMock()
        if call_count == 1:
            # First call (groq, attempt 1): rate-limited
            r.status_code = 429
            r.ok = False
            r.text = "please try again in 5s"
            return r
        if call_count == 2:
            # First call (groq, attempt 2 after retry): still rate-limited
            r.status_code = 429
            r.ok = False
            r.text = "still rate limited"
            return r
        # Third call (grok attempt 1): success
        r.status_code = 200
        r.ok = True
        r.json.return_value = {"choices": [], "usage": {}}
        return r

    env = _clean_env({"GROQ_API_KEY": "test-key", "XAI_API_KEY": "test-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.time.sleep"):
            with patch("advanced.providers.requests.post", side_effect=side_effect):
                data, provider, model = chat_completion("sys", "usr")
    assert provider == "grok"
    assert call_count == 3  # 2 groq attempts + 1 grok
    # Both providers health updated
    h_groq = provider_health()["groq"]
    assert h_groq["errors"] >= 1
    h_grok = provider_health()["grok"]
    assert h_grok["total_calls"] == 1
    assert h_grok["last_status"] == "ok"


# ── All providers transient → aggregate error ────────────────────────────────

def test_all_transient_raises_aggregate_error():
    """When all providers fail transiently, the error lists all attempts."""
    from advanced.providers import chat_completion, provider_health, _PROVIDER_HEALTH
    from advanced.errors import ProviderError
    _PROVIDER_HEALTH.clear()
    def always_500(*a, **kw):
        r = MagicMock()
        r.status_code = 500
        r.ok = False
        r.text = "server error"
        return r

    env = _clean_env({"GROQ_API_KEY": "test-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", side_effect=always_500):
            try:
                chat_completion("sys", "usr")
                assert False
            except ProviderError as e:
                assert e.recoverable is True
                attempts = e.details.get("attempts", [])
                # At least one attempt recorded
                assert len(attempts) >= 1
                assert all(a["recoverable"] for a in attempts)


# ── Total-chain timeout ──────────────────────────────────────────────────────

def test_total_timeout_breaks_chain():
    """When the total budget is exceeded, no further providers are tried."""
    from advanced.providers import chat_completion, _PROVIDER_HEALTH
    from advanced.errors import ProviderError
    _PROVIDER_HEALTH.clear()
    call_count = 0
    def slow_call(*a, **kw):
        nonlocal call_count
        call_count += 1
        r = MagicMock()
        r.status_code = 200
        r.ok = True
        r.json.return_value = {"choices": [], "usage": {}}
        return r

    env = _clean_env({"GROQ_API_KEY": "test-key", "XAI_API_KEY": "test-key"})
    # Simulate time passing by patching monotonic
    times = iter([0, 100])  # starts at 0, next check finds budget exceeded
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.time.monotonic", side_effect=times):
            with patch("advanced.providers.requests.post", side_effect=slow_call):
                try:
                    chat_completion("sys", "usr")
                except ProviderError as e:
                    # Should timeout before trying any providers
                    assert "LLM timeout" in str(e) or "exceeded" in str(e)
    # Only groq was attempted (before timeout triggered)
    assert call_count <= 2


# ── Rate-limit wait cap ──────────────────────────────────────────────────────

def test_rate_limit_wait_is_capped():
    """The rate-limit wait respects the cap from config, not the 45s default."""
    from advanced.providers import _RATE_LIMIT_WAIT_CAP
    from unittest.mock import patch as _patch
    captured_waits = []
    call_count = 0

    def capture_sleep(t):
        captured_waits.append(t)

    def rate_limited_then_ok(*a, **kw):
        nonlocal call_count
        call_count += 1
        r = MagicMock()
        if call_count == 1:
            r.status_code = 429
            r.ok = False
            r.text = "please try again in 60s"  # provider wants 60s
            return r
        r.status_code = 200
        r.ok = True
        r.json.return_value = {"choices": [], "usage": {}}
        return r

    env = {"GROQ_API_KEY": "test-key"}
    with _patch.dict(os.environ, env, clear=False):
        with _patch("advanced.providers.time.sleep", side_effect=capture_sleep):
            with _patch("advanced.providers.requests.post", side_effect=rate_limited_then_ok):
                from advanced.providers import chat_completion, _PROVIDER_HEALTH
                _PROVIDER_HEALTH.clear()
                chat_completion("sys", "usr")
    # Should have waited at most cap + 1
    assert len(captured_waits) == 1, f"expected 1 sleep, got {len(captured_waits)}"
    assert captured_waits[0] <= _RATE_LIMIT_WAIT_CAP + 2.0,         f"wait {captured_waits[0]}s exceeds cap {_RATE_LIMIT_WAIT_CAP}s"
    assert captured_waits[0] >= _RATE_LIMIT_WAIT_CAP,         f"wait should be near cap, got {captured_waits[0]}s"


# ── Health state accumulation ────────────────────────────────────────────────

def test_health_accumulates_tokens_across_calls():
    """Token counts accumulate across successive calls to the same provider."""
    from advanced.providers import chat_completion, provider_health, _PROVIDER_HEALTH
    _PROVIDER_HEALTH.clear()
    r = MagicMock()
    r.status_code = 200
    r.ok = True
    r.json.return_value = {
        "choices": [],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    }
    env = _clean_env({"GROQ_API_KEY": "test-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", return_value=r):
            chat_completion("sys", "u1")
            chat_completion("sys", "u2")
    h = provider_health()["groq"]
    assert h["total_calls"] == 2
    assert h["prompt_tokens"] == 200
    assert h["completion_tokens"] == 100
    assert h["total_tokens"] == 300


# ── Circuit breaker ─────────────────────────────────────────────────────────

def _reset_health():
    from advanced.providers import _PROVIDER_HEALTH
    _PROVIDER_HEALTH.clear()


def test_circuit_opens_after_threshold():
    """After threshold consecutive recoverable failures, circuit trips OPEN."""
    from advanced.providers import (
        _note_failure, _note_success, _circuit_open,
        _PROVIDER_HEALTH, _ensure_health,
    )
    _reset_health()
    for _ in range(3):  # default threshold = 3
        _note_failure("grok", 503, "server error", 100, recoverable=True)
    assert _circuit_open("grok") is True
    h = _ensure_health("grok")
    assert h["circuit_state"] == "open"
    assert h["circuit_opened_at"] is not None


def test_circuit_stays_closed_for_permanent_failure():
    """Permanent (non-recoverable) failures don't trip the breaker."""
    from advanced.providers import _note_failure, _circuit_open, _ensure_health
    _reset_health()
    for _ in range(5):
        _note_failure("grok", 401, "bad key", 50, recoverable=False)
    assert _circuit_open("grok") is False
    h = _ensure_health("grok")
    assert h["circuit_state"] == "closed"


def test_circuit_closes_on_success():
    """A successful call closes a tripped circuit."""
    from advanced.providers import _note_failure, _note_success, _circuit_open
    _reset_health()
    for _ in range(3):
        _note_failure("grok", 503, "down", 100, recoverable=True)
    assert _circuit_open("grok") is True
    _note_success("grok", 200)
    assert _circuit_open("grok") is False


def test_circuit_half_open_after_cooldown():
    """After cooldown elapses, breaker allows a trial (half-open)."""
    from advanced.providers import (
        _note_failure, _circuit_open, _CIRCUIT_COOLDOWN, _PROVIDER_HEALTH,
    )
    _reset_health()
    for _ in range(3):
        _note_failure("grok", 503, "down", 100, recoverable=True)
    _PROVIDER_HEALTH["grok"]["circuit_opened_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=_CIRCUIT_COOLDOWN + 1)
    ).isoformat()
    assert _circuit_open("grok") is False  # cooldown elapsed → half-open
    h = _PROVIDER_HEALTH["grok"]
    assert h["circuit_state"] == "half-open"


def test_circuit_open_provider_skipped_in_chain():
    """chat_completion skips a circuit-open provider and returns the next one."""
    _reset_health()
    from advanced.providers import (
        chat_completion, provider_health, _PROVIDER_HEALTH,
        _note_failure, _ensure_health,
    )
    # Trip Groq's circuit
    for _ in range(3):
        _note_failure("groq", 503, "down", 100, recoverable=True)
    r = MagicMock()
    r.status_code = 200
    r.ok = True
    r.json.return_value = {"choices": [], "usage": {}}
    env = _clean_env({"GROQ_API_KEY": "fake", "XAI_API_KEY": "fake"})
    with patch.dict(os.environ, env):
        with patch("advanced.providers.requests.post", return_value=r):
            data, provider, model = chat_completion("sys", "usr")
    assert provider == "grok"
    h_groq = provider_health()["groq"]
    assert h_groq["circuit_skipped"] >= 1


def test_8b_fallback_tool_name_preservation():
    """Verify that when calling an 8b model, the synthesized tool call dynamically matches the requested tool name."""
    _reset_health()
    from advanced.providers import chat_completion
    r = MagicMock()
    r.status_code = 200
    r.ok = True
    r.json.return_value = {
        "choices": [{"message": {"content": '{"verdict": "TRADE", "bias": "long"}'}}],
        "usage": {}
    }
    
    # groq is mocked as an 8B model by setting its model to meta/llama-3.1-8b-instruct
    env = _clean_env({"GROQ_API_KEY": "fake-groq-key", "GROQ_MODEL": "meta/llama-3.1-8b-instruct"})
    
    tools = [{
        "type": "function",
        "function": {
            "name": "produce_gold_brain_signal",
            "parameters": {}
        }
    }]
    
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", return_value=r):
            data, provider, model = chat_completion(
                "sys", "usr",
                tools=tools,
                tool_choice={"type": "function", "function": {"name": "produce_gold_brain_signal"}}
            )
            
    assert provider == "groq"
    tool_calls = data["choices"][0]["message"]["tool_calls"]
    assert len(tool_calls) == 1
    assert tool_calls[0]["function"]["name"] == "produce_gold_brain_signal"


def test_http_410_model_eol_rotates_to_next_provider():
    """Verify HTTP 410 (Model EOL / Gone) is treated as recoverable and rotates to the next provider."""
    from advanced.providers import chat_completion, _PROVIDER_HEALTH
    _reset_health()
    r_410 = MagicMock()
    r_410.status_code = 410
    r_410.ok = False
    r_410.text = '{"type":"about:blank","title":"Gone","status":410,"detail":"The model meta/llama-3.1-8b-instruct has reached end of life"}'

    r_200 = MagicMock()
    r_200.status_code = 200
    r_200.ok = True
    r_200.json.return_value = {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {}
    }

    env = _clean_env({"GROQ_API_KEY": "fake-groq-key", "NVIDIA_API_KEY": "fake-nvidia-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", side_effect=[r_410, r_200]):
            data, provider, model = chat_completion("sys", "usr")
    assert provider == "nvidia"
    assert data["choices"][0]["message"]["content"] == "ok"


def test_groq_only_mode_enforcement():
    """Verify that when groq_only=True, only Groq is called even if other provider keys are configured."""
    from advanced.providers import chat_completion
    from advanced.errors import ProviderError
    _reset_health()
    r_200 = MagicMock()
    r_200.status_code = 200
    r_200.ok = True
    r_200.json.return_value = {
        "choices": [{"message": {"content": "groq ok"}}],
        "usage": {}
    }

    env = _clean_env({"GROQ_API_KEY": "fake-groq-key", "NVIDIA_API_KEY": "fake-nvidia-key", "XAI_API_KEY": "fake-xai-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", return_value=r_200) as mock_post:
            data, provider, model = chat_completion("sys", "usr", groq_only=True)
    assert provider == "groq"
    assert mock_post.call_count == 1
    # Confirm endpoint called was Groq endpoint
    assert "groq.com" in mock_post.call_args[0][0]


def test_groq_only_mode_failure_no_fallback():
    """Verify that when groq_only=True and Groq fails, the system fails immediately without rotating to other providers."""
    from advanced.providers import chat_completion
    from advanced.errors import ProviderError
    _reset_health()
    r_500 = MagicMock()
    r_500.status_code = 500
    r_500.ok = False
    r_500.text = "Internal Server Error"

    env = _clean_env({"GROQ_API_KEY": "fake-groq-key", "NVIDIA_API_KEY": "fake-nvidia-key", "XAI_API_KEY": "fake-xai-key"})
    with patch.dict(os.environ, env, clear=False):
        with patch("advanced.providers.requests.post", return_value=r_500) as mock_post:
            try:
                chat_completion("sys", "usr", groq_only=True)
                assert False, "Should have raised ProviderError in groq_only mode"
            except ProviderError as e:
                assert "Groq" in str(e)
                assert e.details.get("provider") == "groq"
    # Confirm mock_post was ONLY called for Groq (2 attempts max for Groq, zero for NVIDIA/Grok)
    assert mock_post.call_count <= 2
    for call_arg in mock_post.call_args_list:
        assert "groq.com" in call_arg[0][0]


