"""
Tests for the Phase-5 Gemini vision layer (advanced/vision.py).

Covers image content-hash caching (hit / miss / stale / DB-down), chart-data
validation, structured CHART_DATA parsing, and the full analyze_chart flow
with the Gemini HTTP layer mocked. No real network or Gemini key needed.
Because vision.py imports ``from database import load_memory, save_memory``
inside analyze_chart, the DB fns are patched on the database module itself.

Run: python -m pytest tests/test_vision.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import database
from advanced import vision
from advanced.errors import ConfigError, RateLimitError, ValidationError


# ── _image_hash ──────────────────────────────────────────────────────────────

def test_image_hash_stable_and_short():
    a = vision._image_hash(b"chart-bytes-1")
    b = vision._image_hash(b"chart-bytes-1")
    c = vision._image_hash(b"chart-bytes-2")
    assert a == b
    assert a != c
    assert len(a) == 16
    assert all(ch in "0123456789abcdef" for ch in a)


# ── _validate_chart_data ─────────────────────────────────────────────────────

def test_validate_chart_data_accepts_sane():
    assert vision._validate_chart_data({"price": 2410.5, "timeframe": "1h"}) is True
    assert vision._validate_chart_data({"price": 100, "timeframe": "4h"}) is True
    assert vision._validate_chart_data({"price": 100, "timeframe": None}) is True


def test_validate_chart_data_rejects_bad():
    assert vision._validate_chart_data(None) is False
    assert vision._validate_chart_data({}) is False
    assert vision._validate_chart_data({"price": 0, "timeframe": "1h"}) is False
    assert vision._validate_chart_data({"price": -5, "timeframe": "1h"}) is False
    assert vision._validate_chart_data({"price": "high", "timeframe": "1h"}) is False
    assert vision._validate_chart_data({"price": 2410.5, "timeframe": "2h"}) is False


# ── _cache_fresh ─────────────────────────────────────────────────────────────

def test_cache_fresh_rejects_junk():
    assert vision._cache_fresh(None) is False
    assert vision._cache_fresh({}) is False
    assert vision._cache_fresh({"ok": True}) is False          # no analyzed_at
    assert vision._cache_fresh({"ok": False,
                                "analyzed_at": vision._now_iso()}) is False


def test_cache_fresh_honors_ttl():
    assert vision._cache_fresh({"ok": True,
                                "analyzed_at": vision._now_iso()}) is True
    assert vision._cache_fresh({"ok": True,
                                "analyzed_at": "2020-01-01T00:00:00Z"}) is False


# ── analyze_chart flows ──────────────────────────────────────────────────────

def _no_key():
    raise ConfigError("no key")


def _fake_gemini_response():
    return {"candidates": [{"content": {"parts": [{"text": (
        "CHART_DATA: price=2410.50 timeframe=1h regime=bullish\n"
        "1H structure is bullish, HH/HL intact above 2395.\n"
        "INSTRUMENT: XAU/USD"
    )}]}}]}


def test_analyze_chart_cache_hit_skips_gemini(monkeypatch):
    cached = {"ok": True, "summary": "cached prose", "instrument": "XAU/USD",
              "chart_data": None, "model": "m",
              "analyzed_at": vision._now_iso()}
    monkeypatch.setattr(database, "load_memory", lambda k, d: cached)
    # A cache hit must never reach the key lookup / Gemini HTTP call.
    monkeypatch.setattr(vision, "_get_key", _no_key)

    result = vision.analyze_chart(b"chart-bytes")
    assert result["cached"] is True
    assert result["summary"] == "cached prose"


def test_analyze_chart_full_flow(monkeypatch):
    seen = {}

    def fake_post(key, body):
        seen["key"] = key
        return _fake_gemini_response()

    monkeypatch.setattr(database, "load_memory", lambda k, d: None)
    monkeypatch.setattr(database, "save_memory",
                        lambda k, v: seen.setdefault("saved", (k, v)))
    monkeypatch.setattr(vision, "_get_key", lambda: "test-key")
    monkeypatch.setattr(vision, "_downscale", lambda b: ("b64data", "image/jpeg"))
    monkeypatch.setattr(vision, "_post", fake_post)

    result = vision.analyze_chart(b"chart-bytes")

    assert result["ok"] is True
    assert result["cached"] is False
    assert result["instrument"] == "XAU/USD"
    assert result["model"] == vision.GEMINI_MODEL
    cd = result["chart_data"]
    assert cd["usable"] is True
    assert cd["source"] == "structured"
    assert cd["price"] == 2410.5
    assert cd["timeframe"] == "1h"
    # Meta lines are stripped from the prose before it reaches the LLM.
    assert "CHART_DATA" not in result["summary"]
    assert "INSTRUMENT" not in result["summary"]
    assert "1H structure is bullish" in result["summary"]
    assert seen["key"] == "test-key"
    assert seen["saved"][0].startswith("adv_vision_")
    assert seen["saved"][1]["cached"] is False
    assert seen["saved"][1]["instrument"] == "XAU/USD"


def test_analyze_chart_invalid_chart_data_rejected(monkeypatch):
    def fake_post(key, body):
        return {"candidates": [{"content": {"parts": [{"text": (
            "CHART_DATA: price=-5 timeframe=4h regime=bullish\n"
            "No visible price scale on this chart.\n"
            "INSTRUMENT: XAU/USD"
        )}]}}]}

    monkeypatch.setattr(database, "load_memory", lambda k, d: None)
    monkeypatch.setattr(database, "save_memory", lambda k, v: None)
    monkeypatch.setattr(vision, "_get_key", lambda: "test-key")
    monkeypatch.setattr(vision, "_downscale", lambda b: ("b64data", "image/jpeg"))
    monkeypatch.setattr(vision, "_post", fake_post)

    result = vision.analyze_chart(b"chart-bytes")
    assert result["ok"] is True
    # A hallucinated negative price must never become the PRIMARY anchor.
    assert result["chart_data"]["usable"] is False
    assert result["chart_data"]["source"] == "invalid"


def test_analyze_chart_stale_cache_reanalyzes(monkeypatch):
    stale = {"ok": True, "summary": "old analysis", "instrument": None,
             "chart_data": None, "analyzed_at": "2020-01-01T00:00:00Z"}
    saved = {}
    monkeypatch.setattr(database, "load_memory", lambda k, d: stale)
    monkeypatch.setattr(database, "save_memory",
                        lambda k, v: saved.update({"key": k, "value": v}))
    monkeypatch.setattr(vision, "_get_key", lambda: "test-key")
    monkeypatch.setattr(vision, "_downscale", lambda b: ("b64data", "image/jpeg"))
    monkeypatch.setattr(vision, "_post", lambda k, b: _fake_gemini_response())

    result = vision.analyze_chart(b"chart-bytes")
    assert result["cached"] is False
    assert result["summary"] != "old analysis"
    assert saved["value"]["cached"] is False


def _boom_load(*args, **kwargs):
    raise RuntimeError("db down")


def test_analyze_chart_cache_read_failure_still_analyzes(monkeypatch):
    """A DB outage on the cache read must not block Gemini analysis — and the
    write is skipped so it does not re-throw."""
    monkeypatch.setattr(database, "load_memory", _boom_load)
    monkeypatch.setattr(vision, "_get_key", lambda: "test-key")
    monkeypatch.setattr(vision, "_downscale", lambda b: ("b64data", "image/jpeg"))
    monkeypatch.setattr(vision, "_post", lambda k, b: _fake_gemini_response())

    result = vision.analyze_chart(b"chart-bytes")
    assert result["ok"] is True
    assert result["cached"] is False


def test_analyze_chart_no_image_bytes():
    with pytest.raises(ValidationError):
        vision.analyze_chart(None)
    with pytest.raises(ValidationError):
        vision.analyze_chart(b"")


def test_analyze_chart_429_raises_rate_limit(monkeypatch):
    def quota(key, body):
        raise RateLimitError("quota exhausted", provider="gemini")

    monkeypatch.setattr(database, "load_memory", lambda k, d: None)
    monkeypatch.setattr(vision, "_get_key", lambda: "test-key")
    monkeypatch.setattr(vision, "_downscale", lambda b: ("b64data", "image/jpeg"))
    monkeypatch.setattr(vision, "_post", quota)

    with pytest.raises(RateLimitError):
        vision.analyze_chart(b"chart-bytes")
