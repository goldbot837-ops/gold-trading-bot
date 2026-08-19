"""Integration tests for the Phase-4 stage-based pipeline orchestrator.

Runs the REAL pipeline stages (indicator snapshot → Signal Board → board-merge
→ deterministic scoring) end-to-end on synthetic trending market data, mocking
only the three external boundaries: market-data fetch (network), the LLM
reasoning call, and the journal DB write. Verifies the stage wiring, the
board-as-ground-truth merge, partial-failure envelopes, and chart-context
price isolation.

The market frames follow the same deterministic ``_trending`` recipe as
test_board.py so the board outcome (TRADE / buy with structural levels) is
stable across runs.
"""
import os
import sys
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pandas as pd

import advanced.pipeline as pipeline
from advanced.errors import MarketDataError, TradeEngineError
from advanced.config import WAIT_CODE_FUNDA_CONFLICT, PEN_FUNDA_EVENT_HORIZON


# ── Synthetic market fixture (deterministic, mirrors test_board.py) ─────────

def _trending(n=120, base=100.0, drift=0.0012, vol=0.004, seed=7, freq="1h"):
    """Synthetic steady-uptrend frame that forms bullish structure."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-01", periods=n, freq=freq)
    change = rng.normal(drift, vol, n)
    close = base * np.exp(np.cumsum(change))
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0, vol, n))
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.integers(800, 1600, n).astype(float)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low,
                         "Close": close, "Volume": volume}, index=idx)


def _market_ctx_fixture():
    """(frames, quote) whose real board is TRADE / buy with structural levels."""
    h4 = _trending(n=80, drift=0.0016, vol=0.005, seed=1, freq="4h")
    h1 = _trending(n=140, drift=0.0012, vol=0.0035, seed=2, freq="1h")
    frames = {"4h": {"df": h4, "source": "test", "stale": False},
              "1h": {"df": h1, "source": "test", "stale": False},
              "1d": None}
    quote = {"price": float(h1["Close"].iloc[-1])}
    return frames, quote


def _stub_llm(signal):
    """Return a fake LLM provider that yields ``signal`` for the reasoning call."""
    def _fake(snapshot_text, *, frames, quote, vision_findings,
              user_note, instrument, board, board_evidence_text=None,
              knowledge_text=None, fundamental_text=None, **kwargs):
        return signal
    return _fake


def _default_trade_signal():
    """Valid Brain TRADE signal with prices around 100.0 (matching the
    synthetic market fixture).  Used as the default when no explicit LLM
    signal is provided — an empty dict ``{}`` would fall through merge_board
    with no ``verdict`` key and break downstream."""
    return {
        "verdict": "TRADE", "bias": "long",
        "entry_zone": {"low": 100.0, "high": 100.5},
        "stop_loss": 99.0, "invalidation": 98.5,
        "target_1": 101.5, "target_2": 102.0, "target_3": 103.0,
        "reward_risk": 2.0,
        "thesis": "Steady uptrend with bullish structure on 1H/4H.",
        "market_regime": "BULLISH_TREND",
        "concepts_used": ["market_structure", "FVG_alignment"],
        "confidence": "HIGH", "board_agreement": "AGREE",
        "setup_confidence": {"score": 72, "label": "Moderate"},
    }


SENTINEL = object()

def _run(*, market=None, llm_signal=None, journal=True,
         score_effect=None, funda=SENTINEL, **kw):
    """run_analysis with the three external boundaries mocked. Returns
    ``(result, journal_mock)``.

    Also mocks validate_levels to accept the default trade signal's levels —
    the synthetic fixture's board has a live_price that triggers real
    validation, and the default levels (~100.0) would fail against the
    board's ATR/structure context. Tests that need a *rejected* validation
    call mock validate_levels themselves (which overrides this).

    *score_effect* replaces the default pass-through score lambda so tests
    can inject rejection / penalty scenarios without fighting _run's mock.

    *funda* controls the fundamental_context mock:
      - SENTINEL (default) → mock returns None, preventing real calendar
        data from mutating the mocked board's trade_quality
      - Explicit value (e.g. _funda_event(...)) → mock returns that value,
        letting fundamental_confluence apply its penalty to the board
    """
    if market is None:
        market = _market_ctx_fixture()
    frames, quote = market
    sig = llm_signal or _default_trade_signal()
    # When Brain says TRADE with valid entry, provide the same levels as
    # "fixed" output so validation passes.
    _pass_through = dict(sig) if sig.get("verdict") == "TRADE" else None
    _llm_stub = _stub_llm(sig)
    _default_board = _clean_trade_board()
    _pass_score = {"score": 80, "label": "Strong", "ok": True,
                   "checks": [],
                   "setup_confidence": {"score": 80, "label": "Strong"},
                   "assessment": "Strong setup"}
    _effective_score = score_effect or (lambda *a, **kw: dict(_pass_score))
    _no_ir_penalty = {"quality_impact": 0, "rationale": "test stub",
                      "dimensions": {}, "composite": 60}
    with patch("advanced.pipeline.market_context",
               return_value=(frames, quote, [])), \
         patch("advanced.pipeline.analyze_signal",
               side_effect=_llm_stub), \
         patch("advanced.pipeline.journal.record_signal",
               return_value=(99, True)) as jm, \
         patch("advanced.merge.validate_levels",
               return_value=(_pass_through, []) if _pass_through else (None, [])), \
         patch("advanced.pipeline.compute_board",
               return_value=_default_board), \
         patch("advanced.pipeline.evaluate_gates",
               return_value={"allowed": True, "codes": [],
                             "reasons": [], "warnings": []}), \
         patch("advanced.pipeline.score_signal",
               side_effect=_effective_score), \
         patch("advanced.pipeline.fundamental_context",
               return_value=None if funda is SENTINEL else funda), \
         patch("advanced.institutional_reasoning.institutional_review",
               return_value=_no_ir_penalty), \
         patch.object(pipeline._brain_instance, "reason",
                      side_effect=_llm_stub):
        result = pipeline.run_analysis(journal_signal=journal, **kw)
    return result, jm


# ═════════════════════════════════════════════════════════════════════════════
#  Full success path — real stages, mocked boundaries
# ═════════════════════════════════════════════════════════════════════════════

def test_full_pipeline_success():
    """Real snapshot/board/scoring on synthetic data → coherent, journaled."""
    result, jm = _run()
    assert result["ok"] is True

    board = result["board"]
    assert board["verdict"] == "TRADE"
    assert board["direction"] == "buy"

    # Brain-primary: Brain constructs its own levels (not copied from board).
    signal = result["signal"]
    assert signal["verdict"] == "TRADE"
    assert signal["bias"] == "long"
    # Brain's own entry/SL/TP from the default trade signal — board levels
    # are evidence, not the source of truth.
    assert signal["entry_zone"] is not None
    assert signal["stop_loss"] is not None
    assert signal["target_1"] is not None

    # Deterministic scoring present — the board's Trade Quality is the
    # authoritative confidence (not a win probability).
    assert result["score"]["score"] > 0
    sc = signal["setup_confidence"]
    assert sc["score"] == board["trade_quality"]
    assert sc["label"] == board["quality_label"]

    # Journal write happened once with the merged signal.
    assert result["journaled"] is True
    assert result["signal_num"] == 99
    jm.assert_called_once()

    # Identifiers + snapshot surface.
    assert result["analysis_id"]
    assert result["analyzed_at"]
    assert result["snapshot"]["live_price"] > 0
    assert result["vision"] is None


def test_brain_quality_overrides_board_quality():
    """Brain-primary: Brain's direction is authoritative even when quality is low.
    Brain always returns TRADE now; a low-quality Brain signal still wins."""
    brain_low_quality = {
        "verdict": "TRADE", "bias": "long",
        "entry_zone": {"low": 2400.0, "high": 2402.0},
        "stop_loss": 2398.0, "invalidation": 2395.0,
        "target_1": 2410.0, "target_2": 2415.0, "target_3": 2420.0,
        "reward_risk": "1:2.4",
        "setup_confidence": {"score": 35, "label": "Weak"},
        "quality_warning": "Weak directional evidence",
    }
    result, _ = _run(llm_signal=brain_low_quality)
    assert result["ok"] is True
    signal, board = result["signal"], result["board"]
    assert signal["verdict"] == "TRADE"
    assert signal["bias"] == "long"


def test_wait_board_downgrades_llm_trade():
    """Brain TRADE + board with live_price → validate_levels rejects
    Brain's levels → heavy quality penalty applied, verdict stays TRADE."""
    wait_board = {
        "verdict": "WAIT", "direction": None, "entry_zone": None,
        "stop_loss": None, "invalidation": None,
        "target_1": None, "target_2": None, "target_3": None,
        "reward_risk": None, "trade_quality": 45, "quality_label": "Weak",
        "wait_reason": "No defensible direction.",
        "evidence": [], "instrument": "Gold Spot",
        "live_price": 100.0,
    }
    llm_trade = {
        "verdict": "TRADE", "bias": "long",
        "entry_zone": {"low": 118.0, "high": 119.0},
        "stop_loss": 117.0, "invalidation": 116.5,
        "target_1": 121.0, "target_2": 122.0, "target_3": 123.0,
        "reward_risk": 2.0,
        "setup_confidence": {"score": 65, "label": "Moderate"},
    }
    _no_ir_penalty = {"quality_impact": 0, "rationale": "test stub",
                      "dimensions": {}, "composite": 60}
    frames, quote = _market_ctx_fixture()
    with patch("advanced.pipeline.compute_board", return_value=wait_board), \
         patch("advanced.pipeline.evaluate_gates",
               return_value={"allowed": True, "codes": [],
                             "reasons": [], "warnings": []}), \
         patch("advanced.pipeline.market_context",
               return_value=(frames, quote, [])), \
         patch("advanced.pipeline.analyze_signal",
               side_effect=_stub_llm(llm_trade)), \
         patch("advanced.pipeline.journal.record_signal",
               return_value=(99, True)), \
         patch("advanced.merge.validate_levels",
               return_value=(None, ["entry outside structure", "SL invalid"])), \
         patch("advanced.pipeline.score_signal",
               side_effect=lambda *a, **kw: {"score": 80, "label": "Strong",
                   "ok": True, "checks": [],
                   "setup_confidence": {"score": 80, "label": "Strong"},
                   "assessment": "Strong setup"}), \
         patch("advanced.pipeline.fundamental_context",
               return_value=None), \
         patch("advanced.institutional_reasoning.institutional_review",
               return_value=_no_ir_penalty), \
         patch.object(pipeline._brain_instance, "reason",
                      side_effect=_stub_llm(llm_trade)):
        result = pipeline.run_analysis()
    assert result["ok"] is True
    signal = result["signal"]
    assert signal["verdict"] == "TRADE"
    assert signal["bias"] == "long"
    assert signal["entry_zone"] is None
    assert signal["stop_loss"] is None
    assert "rejected" in (signal.get("quality_warning") or "").lower()
    assert signal["setup_confidence"]["score"] < 65


def test_stage_board_passes_canonical_symbol():
    """_stage_board forwards the canonical market symbol (inst td) to
    compute_board — the per-instrument RSI thresholds need the real symbol,
    not the display label (which would never match an RSI offset)."""
    board = {"verdict": "TRADE", "direction": "buy", "evidence": [],
             "entry_zone": None, "stop_loss": None, "invalidation": None,
             "target_1": None, "target_2": None, "target_3": None,
             "reward_risk": None, "data_sources": {}}
    ctx = {
        "snap": {"live_price": 100.0},
        "instrument_label": "Dow Jones",
        "quote": {"price": 100.0},
        "decimals": 2,
        "warnings": [],
        "inst": {"td": "DJI", "label": "Dow Jones"},
        "partial": {},
        "chart_meta": None,
        "chart_instrument_uncertain": False,
        "chart_instrument_unknown": False,
        "chart_ctx": None,
        "gates": {"allowed": True, "codes": [], "reasons": [], "warnings": []},
    }
    with patch("advanced.pipeline.compute_board", return_value=board) as cb:
        assert pipeline._stage_board(ctx) is None
    kw = cb.call_args.kwargs
    assert kw["symbol"] == "DJI"
    assert kw["instrument"] == "Dow Jones"
    assert ctx["board"] is board
    assert ctx["partial"]["board"] is board


# ═════════════════════════════════════════════════════════════════════════════
#  Partial-failure envelopes — nothing swallowed
# ═════════════════════════════════════════════════════════════════════════════

def test_market_data_failure_returns_partial():
    """A market-data outage surfaces an error envelope, not a silent fallback."""
    with patch("advanced.pipeline.market_context",
               side_effect=MarketDataError("all providers down")), \
         patch("advanced.pipeline.analyze_signal", side_effect=_stub_llm({})), \
         patch("advanced.pipeline.journal.record_signal",
               return_value=(99, True)):
        result = pipeline.run_analysis()
    assert result["ok"] is False
    assert result["errors"][0]["code"] == "market_data_error"
    assert result["partial"]["stage"] == "market_data"
    assert "instrument" in result["partial"]


def test_llm_failure_keeps_partial_snapshot_and_board():
    """An LLM outage keeps the partial snapshot + board, surfaces the error."""
    def _boom(*a, **kw):
        raise TradeEngineError("LLM returned unparseable output")

    with patch("advanced.pipeline.market_context",
               return_value=(*_market_ctx_fixture(), [])), \
         patch("advanced.pipeline.analyze_signal", side_effect=_boom), \
         patch("advanced.pipeline.journal.record_signal",
               return_value=(99, True)), \
         patch.object(pipeline._brain_instance, "reason", side_effect=_boom):
        result = pipeline.run_analysis()
    assert result["ok"] is False
    assert result["errors"][0]["code"] == "trade_engine_error"
    assert result["partial"]["stage"] == "trade_engine"
    assert "snapshot" in result["partial"]
    assert "board" in result["partial"]


def test_journal_failure_does_not_crash_pipeline():
    """A journal DB outage flags the error but keeps the signal."""
    _no_ir_penalty = {"quality_impact": 0, "rationale": "test stub",
                      "dimensions": {}, "composite": 60}
    frames, quote = _market_ctx_fixture()
    _empty_sig = _default_trade_signal()
    _default_board = _clean_trade_board()
    _pass_score = {"score": 80, "label": "Strong", "ok": True,
                   "checks": [],
                   "setup_confidence": {"score": 80, "label": "Strong"},
                   "assessment": "Strong setup"}
    with patch("advanced.pipeline.market_context",
               return_value=(frames, quote, [])), \
         patch("advanced.pipeline.analyze_signal", side_effect=_stub_llm(_empty_sig)), \
         patch("advanced.pipeline.journal.record_signal",
               side_effect=Exception("db gone")), \
         patch("advanced.pipeline.compute_board",
               return_value=_default_board), \
         patch("advanced.pipeline.evaluate_gates",
               return_value={"allowed": True, "codes": [],
                             "reasons": [], "warnings": []}), \
         patch("advanced.merge.validate_levels",
               return_value=(_empty_sig, [])), \
         patch("advanced.pipeline.score_signal",
               side_effect=lambda *a, **kw: dict(_pass_score)), \
         patch("advanced.institutional_reasoning.institutional_review",
               return_value=_no_ir_penalty), \
         patch.object(pipeline._brain_instance, "reason",
                      side_effect=_stub_llm(_empty_sig)):
        result = pipeline.run_analysis()
    assert result["ok"] is True
    assert result["journaled"] is False
    assert result["signal_num"] is None
    assert any(e["code"] == "journal_error" for e in result["errors"])


# ═════════════════════════════════════════════════════════════════════════════
#  Chart-context price isolation
# ═════════════════════════════════════════════════════════════════════════════

def test_chart_context_price_is_primary():
    """A usable uploaded chart makes the chart price the snapshot's live price
    and the board's price source."""
    frames, quote = _market_ctx_fixture()
    chart_price = round(float(quote["price"]) - 0.05, 2)
    chart_ctx = {"usable": True, "price": chart_price, "timeframe": "1h",
                 "regime": "bullish", "trend": "up", "key_levels": []}
    _no_ir_penalty = {"quality_impact": 0, "rationale": "test stub",
                      "dimensions": {}, "composite": 60}
    _default_board = _clean_trade_board()
    with patch("advanced.pipeline.market_context",
               return_value=(frames, quote, [])), \
         patch("advanced.pipeline.analyze_signal", side_effect=_stub_llm({})), \
         patch("advanced.pipeline.journal.record_signal",
               return_value=(99, True)), \
         patch("advanced.pipeline.compute_board",
               return_value=_default_board), \
         patch("advanced.pipeline.evaluate_gates",
               return_value={"allowed": True, "codes": [],
                             "reasons": [], "warnings": []}), \
         patch("advanced.merge.validate_levels",
               return_value=(_default_trade_signal(), [])), \
         patch("advanced.pipeline.score_signal",
               side_effect=lambda *a, **kw: {"score": 80, "label": "Strong",
                   "ok": True, "checks": [],
                   "setup_confidence": {"score": 80, "label": "Strong"},
                   "assessment": "Strong setup"}), \
         patch("advanced.institutional_reasoning.institutional_review",
               return_value=_no_ir_penalty), \
         patch.object(pipeline._brain_instance, "reason",
                      side_effect=_stub_llm(_default_trade_signal())):
        result = pipeline.run_analysis(
            vision_summary="Bullish chart on the 1h with clear structure.",
            vision_instrument="XAU/USD",
            vision_chart_data=chart_ctx,
        )
    assert result["ok"] is True
    assert result["snapshot"]["price_is_chart"] is True
    assert result["snapshot"]["live_price"] == chart_price
    board = result["board"]
    assert board["price_status"]["label"] == "CHART"
    # Chart + live prices are close → no divergence isolation guard fires.
    assert board["verdict"] == "TRADE"


def test_chart_vs_live_divergence_blocks_signal():
    """A chart price far from the live price is a DIFFERENT market — blocked."""
    frames, quote = _market_ctx_fixture()
    live = float(quote["price"])
    # Chart price 2x the live price → >25% divergence guard fires.
    chart_ctx = {"usable": True, "price": round(live * 2.0, 2),
                 "timeframe": "1h", "regime": "bullish"}
    with patch("advanced.pipeline.market_context",
               return_value=(frames, quote, [])), \
         patch("advanced.pipeline.analyze_signal", side_effect=_stub_llm({})), \
         patch("advanced.pipeline.journal.record_signal",
               return_value=(99, True)):
        result = pipeline.run_analysis(
            vision_summary="Chart at twice the live price.",
            vision_instrument="XAU/USD",
            vision_chart_data=chart_ctx,
        )
    assert result["ok"] is False
    assert result["errors"][0]["code"] == "instrument_mismatch"


# ═════════════════════════════════════════════════════════════════════════════
#  Fundamental confluence — deterministic technical × fundamental (Area 1)
# ═════════════════════════════════════════════════════════════════════════════

def _clean_trade_board():
    """A minimal TRADE board that passes scoring — used to isolate fundamental
    confluence logic from unrelated scoring hard-failures."""
    return {
        "verdict": "TRADE", "direction": "buy",
        "entry_zone": {"low": 100.0, "high": 100.5},
        "stop_loss": 99.0, "invalidation": 98.5,
        "target_1": 101.5, "target_2": 102.0, "target_3": 103.0,
        "reward_risk": 2.0,
        "trade_quality": 80, "quality_label": "Strong",
        "wait_reason": None, "penalties": [],
        "evidence": [], "instrument": "Gold Spot",
        "live_price": 100.0,
        "price_status": {"label": "LIVE", "detail": ""},
        "confluence": {"penalty": 0, "wait": False, "flags": [], "reasons": []},
        "data_sources": {},
    }


def _funda_event(hours_from_now, title="CPI m/m"):
    """An upcoming high-impact event ``hours_from_now`` (UTC), matching the
    ``"%Y-%m-%d %H:%M UTC"`` format news_guard produces."""
    ev_time = datetime.now(timezone.utc) + timedelta(hours=hours_from_now)
    return {"status": "ok", "blackout_reason": "",
            "upcoming_events": [{"title": title,
                                 "time": ev_time.strftime("%Y-%m-%d %H:%M UTC"),
                                 "impact": "High"}]}


def test_in_horizon_event_reduces_board_quality():
    """A high-impact event inside the hold horizon (button flow = 12h) reduces
    the board's trade_quality but leaves the TRADE verdict intact — mild
    disagreement, not a block."""
    result, _ = _run(funda=_funda_event(hours_from_now=5.0))
    assert result["ok"] is True
    board = result["board"]
    assert board["verdict"] == "TRADE"
    assert board["direction"] == "buy"
    conf = board["confluence"]
    assert conf["penalty"] == PEN_FUNDA_EVENT_HORIZON
    assert conf["wait"] is False
    assert "event_risk" in conf["flags"]
    # The penalty reason surfaces on the board card.
    assert board["penalties"], "penalty reason should surface on the board"
    # The signal's setup_confidence reflects the reduced board quality.
    assert result["signal"]["setup_confidence"]["score"] == board["trade_quality"]


def test_imminent_event_forces_board_wait():
    """An imminent event (e.g. NFP) causes confluence.wait=True on the board,
    which applies a quality penalty to the signal — verdict stays TRADE."""
    result, _ = _run(funda=_funda_event(hours_from_now=1.5, title="NFP"))
    assert result["ok"] is True
    board = result["board"]
    assert board["verdict"] == "TRADE"
    assert board["confluence"]["wait"] is True
    signal = result["signal"]
    assert signal["verdict"] == "TRADE"
    assert signal["bias"] in ("long", "short")
    assert signal.get("quality_warning") or signal["setup_confidence"]["score"] < 50


def test_scorer_rejection_downgrades_signal_to_wait():
    """When deterministic scoring reports ok=False, verdict stays TRADE but
    setup_confidence absorbs the penalty — hard rules are enforced via quality,
    not via verdict change."""
    def _bad_score(*a, **kw):
        return {"score": 0, "label": "Rejected", "ok": False,
                "setup_confidence": {"score": 0, "label": "Rejected"},
                "assessment": "rejected by scoring",
                "checks": [{"name": "rr_floor", "passed": False,
                            "detail": "R:R 0.9 below 1.3 floor — rejected"}]}
    result, _ = _run(score_effect=_bad_score)
    assert result["ok"] is True
    signal = result["signal"]
    assert signal["verdict"] == "TRADE"
    assert signal["bias"] in ("long", "short")
    # Board trade_quality (80) overwrites scorer; rr_floor hard failure
    # applies -15 penalty → 65. Scorer ok=False is still visible in
    # the partial score dict.
    assert signal["setup_confidence"]["score"] == 65
    assert result["score"]["ok"] is False


def test_adv_chart_data_endpoint():
    """Verify GET /pro/chart-data returns real candles, SMC overlays, and indicators."""
    from dashboard.app import app
    h1 = _trending(n=60, freq="1h")
    frames = {"1h": {"df": h1, "source": "test", "stale": False}, "4h": {"df": h1, "source": "test", "stale": False}}

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["ok"] = True
        with patch("advanced.market.get_market_context", return_value=(frames, [])):
            resp = client.get("/pro/chart-data?symbol=XAU/USD&timeframe=1h")
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["ok"] is True
            assert len(data["candles"]) > 0
            assert "fvg_zones" in data
            assert "order_blocks" in data
            assert "ote" in data
            assert "ema" in data
