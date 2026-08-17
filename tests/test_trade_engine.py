"""
Tests for the Phase-5 TRADE engine (advanced/trade_engine.py).

Covers LLM-response structural validation (_validate_llm_response), lenient
numeric coercion (_coerce_float / _normalize_numbers), signal validation
(_validate_signal), and the full analyze_signal path with the provider chain
mocked (_call_llm). No real LLM, network, or Postgres — the journal analytics
feed is neutralized so knowledge_context stays deterministic.

Run: python -m pytest tests/test_trade_engine.py -q
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced import journal
from advanced import trade_engine as te
from advanced.errors import TradeEngineError


@pytest.fixture(autouse=True)
def _no_pattern_analytics(monkeypatch):
    """Knowledge context must not touch Postgres in these tests."""
    monkeypatch.setattr(journal.database, "get_adv_pattern_analysis",
                        lambda: {"total": {"resolved": 0}})


# ── _validate_llm_response ───────────────────────────────────────────────────

def test_validate_llm_response_accepts_plausible():
    te._validate_llm_response({"choices": [{"message": {"role": "assistant"}}]})


def test_validate_llm_response_rejects_non_dict():
    with pytest.raises(TradeEngineError, match="non-dict"):
        te._validate_llm_response("raw string")


def test_validate_llm_response_rejects_missing_choices():
    with pytest.raises(TradeEngineError, match="no choices"):
        te._validate_llm_response({})


def test_validate_llm_response_rejects_empty_choices():
    with pytest.raises(TradeEngineError, match="no choices"):
        te._validate_llm_response({"choices": []})


def test_validate_llm_response_rejects_malformed_message():
    with pytest.raises(TradeEngineError, match="malformed"):
        te._validate_llm_response({"choices": [{"message": "not a dict"}]})


# ── _coerce_float / _normalize_numbers ───────────────────────────────────────

def test_coerce_float_variants():
    assert te._coerce_float(4069.7) == 4069.7
    assert te._coerce_float("4069.7") == 4069.7
    assert te._coerce_float("$4,070.5") == 4070.5
    assert te._coerce_float("~4069.7") == 4069.7
    assert te._coerce_float("≈4069.7") == 4069.7
    assert te._coerce_float("4069-4071") == 4070.0
    assert te._coerce_float("4069 to 4071") == 4070.0
    assert te._coerce_float("abc 4070 def") == 4070.0


def test_coerce_float_unrecoverable():
    for bad in (None, "", "abc", "no numbers here"):
        with pytest.raises(ValueError):
            te._coerce_float(bad)


def test_normalize_numbers_coerces_and_ignores_bad():
    sig = {
        "verdict": "TRADE",
        "entry_zone": {"low": "$2,400.5", "high": "2402"},
        "stop_loss": "2398.0",
        "target_1": "2408-2412",
        "target_2": None,
        "target_3": "garbage",
        "setup_confidence": {"score": "78", "label": "High"},
    }
    out = te._normalize_numbers(sig)
    assert out["entry_zone"]["low"] == 2400.5
    assert out["entry_zone"]["high"] == 2402.0
    assert out["stop_loss"] == 2398.0
    assert out["target_1"] == 2410.0
    assert out["target_3"] == "garbage"          # left untouched
    assert out["setup_confidence"]["score"] == 78


def test_normalize_numbers_non_dict_noop():
    assert te._normalize_numbers(None) is None
    assert te._normalize_numbers("raw") == "raw"


# ── _validate_signal ─────────────────────────────────────────────────────────

def _trade_signal(**kw):
    sig = {
        "verdict": "TRADE", "bias": "long",
        "entry_zone": {"low": 2400.0, "high": 2402.0},
        "stop_loss": 2398.0, "invalidation": 2395.0,
        "target_1": 2410.0, "target_2": 2415.0, "target_3": 2420.0,
        "assessment": "balanced test assessment",
    }
    sig.update(kw)
    return sig


def test_validate_signal_accepts_trade():
    sig = _trade_signal()
    assert te._validate_signal(sig) is sig


def test_validate_signal_rejects_bad_verdict():
    with pytest.raises(TradeEngineError, match="Bad verdict"):
        te._validate_signal({"verdict": "MAYBE"})


def test_validate_signal_wait_requires_wait_reason():
    with pytest.raises(TradeEngineError, match="wait_reason"):
        te._validate_signal({"verdict": "WAIT"})
    ok = {"verdict": "WAIT", "bias": "neutral", "wait_reason": "no confluence"}
    assert te._validate_signal(ok) is ok


def test_validate_signal_requires_numeric_levels():
    for field in ("stop_loss", "target_1", "invalidation"):
        with pytest.raises(TradeEngineError, match=field):
            te._validate_signal(_trade_signal(**{field: "high"}))
    with pytest.raises(TradeEngineError, match="entry_zone"):
        te._validate_signal(_trade_signal(entry_zone={"low": None, "high": None}))


def test_validate_signal_requires_assessment():
    with pytest.raises(TradeEngineError, match="assessment"):
        te._validate_signal(_trade_signal(assessment="   "))


def test_validate_signal_rejects_non_numeric_optional_targets():
    for field in ("target_2", "target_3"):
        with pytest.raises(TradeEngineError, match="non-numeric"):
            te._validate_signal(_trade_signal(**{field: {}}))


# ── analyze_signal end-to-end ────────────────────────────────────────────────

def _trade_arguments():
    return {
        "verdict": "TRADE", "bias": "long",
        "market_condition": "Trending, 1H drives it",
        "thesis": "Bullish FVG + OB confluence at discount with HTF uptrend.",
        "market_regime": "BULLISH_TREND",
        "concepts_used": ["FVG_alignment", "order_block_tap", "market_structure"],
        "confidence": "HIGH",
        "board_agreement": "AGREE",
        "entry_zone": {"low": 2400.0, "high": 2402.0},
        "invalidation": 2395.0, "stop_loss": 2398.0,
        "target_1": 2410.0, "target_2": 2415.0, "target_3": 2420.0,
        "reward_risk": "1:2.4",
        "technical_reasons": ["1H FVG + OB confluence"],
        "fundamental_reasons": ["DXY weakness"],
        "offering_analysis": "Session offering at CE midpoint",
        "liquidity_risk": "Buy-stops above 2415 sweep risk",
        "psychology_risk": "Chasing the breakout trap",
        "invalidation_conditions": ["4H close below 2395"],
        "assessment": "Balanced long bias",
        "setup_confidence": {"score": 78, "label": "High", "note": ""},
        "strategy_conflicts": ["4H OB opposes"],
    }


def _llm_data(arguments=None):
    return {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "produce_signal",
                                 "arguments": json.dumps(
                                     arguments or _trade_arguments())},
                }],
            }
        }]
    }


def _board():
    return {
        "instrument": "XAU/USD",
        "verdict": "TRADE",
        "direction": "buy",
        "direction_state": "BUY",
        "trade_quality": 70,
        "live_price": 2400.0,
        "current_session": "asia",
        "chart_timeframe": "1h",
        "entry_zone": {"low": 2400.0, "high": 2402.0},
        "stop_loss": 2398.0, "invalidation": 2395.0,
        "target_1": 2410.0, "target_2": 2415.0, "target_3": 2420.0,
        "reward_risk": "1:2.4",
        "confluence": [{"name": "1H FVG"}],
        "conflicting_strategies": ["4H OB"],
        "why_signal": "1H FVG + bullish BOS confluence",
    }


def test_analyze_signal_trade_end_to_end(monkeypatch):
    captured = {}

    def fake_call(system, user_content, **kwargs):
        captured["system"] = system
        captured["user"] = user_content
        return (_llm_data(), "openrouter", "x-ai/grok-4.5")

    monkeypatch.setattr(te, "_call_llm", fake_call)

    result = te.analyze_signal(snapshot_text="1H FVG bullish, price 2400",
                               board=_board())

    assert result["verdict"] == "TRADE"
    assert result["bias"] == "long"
    assert result["entry_zone"] == {"low": 2400.0, "high": 2402.0}
    assert result["stop_loss"] == 2398.0
    # The explicit "not a probability" note is always emitted.
    assert result["setup_confidence"]["note"] == (
        "Setup-quality score, not a win probability.")
    assert result["_meta"]["provider"] == "openrouter"
    assert result["_meta"]["model"] == "x-ai/grok-4.5"

    # The token-budget line and the board-as-evidence both reach the prompt.
    assert "Token budget:" in captured["system"]
    assert str(te._MAX_OUTPUT_TOKENS) in captured["system"]
    # Brain-primary: board is evidence, not ground truth
    assert "reason independently" in captured["system"]
    assert "=== INDICATOR SNAPSHOT ===" in captured["user"]


def test_analyze_signal_normalizes_loose_numbers(monkeypatch):
    args = _trade_arguments()
    args["entry_zone"] = {"low": "$2,400.5", "high": "2,402"}
    args["stop_loss"] = "2,398.0"
    args["target_1"] = "2408-2412"
    args["target_2"] = "2415"

    monkeypatch.setattr(te, "_call_llm",
                        lambda s, u, **k: (_llm_data(args), "openrouter", "m"))

    result = te.analyze_signal(snapshot_text="snapshot", board=_board())
    assert result["entry_zone"]["low"] == 2400.5
    assert result["entry_zone"]["high"] == 2402.0
    assert result["stop_loss"] == 2398.0
    assert result["target_1"] == 2410.0
    assert result["target_2"] == 2415.0


def test_analyze_signal_wait_outcome(monkeypatch):
    args = _trade_arguments()
    args.update({
        "verdict": "WAIT", "bias": "neutral",
        "entry_zone": None, "stop_loss": None,
        "target_1": None, "target_2": None, "target_3": None,
        "invalidation": None,
        "wait_reason": "4H range, R:R below the 1:2 floor",
    })
    monkeypatch.setattr(te, "_call_llm",
                        lambda s, u, **k: (_llm_data(args), "openrouter", "m"))

    result = te.analyze_signal(snapshot_text="snapshot", board=_board())
    assert result["verdict"] == "WAIT"
    assert result["bias"] == "neutral"
    assert "R:R below" in result["wait_reason"]


def test_analyze_signal_rejects_garbage_response(monkeypatch):
    """_validate_llm_response is wired in: junk from the provider is a typed
    TradeEngineError, never a silent failure."""
    monkeypatch.setattr(te, "_call_llm", lambda *a, **k: ("not a dict", "p", "m"))
    with pytest.raises(TradeEngineError, match="non-dict"):
        te.analyze_signal(snapshot_text="snapshot", board=_board())


def test_analyze_signal_missing_tool_call(monkeypatch):
    data = {"choices": [{"message": {"role": "assistant", "content": "hi"}}]}
    monkeypatch.setattr(te, "_call_llm", lambda *a, **k: (data, "p", "m"))
    with pytest.raises(TradeEngineError, match="produce_signal"):
        te.analyze_signal(snapshot_text="snapshot", board=_board())


# ── Brain-primary: independent reasoning tests ────────────────────────────────

def test_analyze_signal_brain_can_wait_when_board_trades(monkeypatch):
    """Brain outputs WAIT while the board says TRADE — Brain wins."""
    args = _trade_arguments()
    args.update({
        "verdict": "WAIT", "bias": "neutral",
        "entry_zone": None, "stop_loss": None,
        "target_1": None, "target_2": None, "target_3": None,
        "invalidation": None,
        "wait_reason": "No structural confluence despite board signal.",
        "thesis": "Board sees buy setup but RSI divergence and lack of HTF "
                   "alignment make this a trap. Staying out.",
        "market_regime": "RANGING",
        "concepts_used": ["market_structure", "liquidity_sweep"],
        "confidence": "LOW",
        "board_agreement": "DISAGREE",
    })
    monkeypatch.setattr(te, "_call_llm",
                        lambda s, u, **k: (_llm_data(args), "openrouter", "m"))

    result = te.analyze_signal(
        snapshot_text="snapshot", board=_board(),
        board_evidence_text="DETERMINISTIC BOARD: Direction BUY, Quality 70",
    )
    assert result["verdict"] == "WAIT"
    assert result["bias"] == "neutral"
    assert result["thesis"].startswith("Board sees")
    assert result["board_agreement"] == "DISAGREE"


def test_analyze_signal_independent_thesis_fields(monkeypatch):
    """New Brain fields (thesis, market_regime, concepts_used, confidence)
    are accepted through validation and appear in the signal."""
    args = _trade_arguments()
    args["thesis"] = "FVG + OB confluence at CE with HTF uptrend confirmed."
    args["market_regime"] = "BULLISH_TREND"
    args["concepts_used"] = ["FVG_alignment", "order_block_tap"]
    args["confidence"] = "HIGH"
    args["board_agreement"] = "AGREE"

    monkeypatch.setattr(te, "_call_llm",
                        lambda s, u, **k: (_llm_data(args), "openrouter", "m"))

    result = te.analyze_signal(
        snapshot_text="snapshot", board=_board(),
        board_evidence_text="DETERMINISTIC BOARD: Direction BUY, Quality 70",
        knowledge_text="=== TRADING CONCEPTS ===\n1. MARKET STRUCTURE: ...",
    )
    assert result["thesis"] == args["thesis"]
    assert result["market_regime"] == "BULLISH_TREND"
    assert result["concepts_used"] == ["FVG_alignment", "order_block_tap"]
    assert result["confidence"] == "HIGH"
    assert result["board_agreement"] == "AGREE"


def test_analyze_signal_board_evidence_reaches_prompt(monkeypatch):
    """board_evidence_text and knowledge_text are passed through to the LLM
    user content."""
    captured = {}

    def fake_call(system, user_content, **kwargs):
        captured["user"] = user_content
        return (_llm_data(), "openrouter", "m")

    monkeypatch.setattr(te, "_call_llm", fake_call)

    te.analyze_signal(
        snapshot_text="snapshot",
        board=_board(),
        board_evidence_text="DETERMINISTIC BOARD: Direction BUY, Quality 70",
        knowledge_text="=== TRADING CONCEPTS ===\n1. MARKET STRUCTURE: Buy pullbacks",
    )
    assert "BOARD ASSESSMENT" in captured["user"]
    assert "DETERMINISTIC BOARD" in captured["user"]
    assert "TRADING KNOWLEDGE" in captured["user"]
    assert "MARKET STRUCTURE" in captured["user"]


def test_analyze_signal_board_direction_buy_lowercase(monkeypatch):
    """Board uses lowercase 'buy' direction — passes through validation."""
    board = _board()
    board["direction"] = "buy"  # lowercase, as merge.py reads

    monkeypatch.setattr(te, "_call_llm",
                        lambda s, u, **k: (_llm_data(), "openrouter", "m"))

    result = te.analyze_signal(
        snapshot_text="snapshot", board=board,
        board_evidence_text="Direction: buy",
    )
    assert result["verdict"] == "TRADE"


def test_analyze_signal_no_board_still_works(monkeypatch):
    """analyze_signal works when no board is provided (Brain-only reasoning)."""
    monkeypatch.setattr(te, "_call_llm",
                        lambda s, u, **k: (_llm_data(), "openrouter", "m"))

    result = te.analyze_signal(snapshot_text="snapshot")
    assert result["verdict"] == "TRADE"
    assert result["thesis"] == "Bullish FVG + OB confluence at discount with HTF uptrend."
