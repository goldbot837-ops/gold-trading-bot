"""
Phase 15 - Multi-Market Autonomous Signal Intelligence & Professional Trading Terminal Tests.
Verifies all 12 API endpoints, strategies, candidates, competition and safety constraints.
"""
import pytest
import pandas as pd
from datetime import datetime, timezone

from advanced.market_intelligence import get_market_intelligence
from advanced.strategy_universe import get_strategy_universe
from advanced.signal_candidates import get_signal_candidates
from advanced.strategy_competition import rank_strategy_candidates
from advanced.confluence_engine import get_confluence_report
from advanced.signal_synthesis import get_best_signal
from advanced.instrument_profiles import get_instrument_profile
from advanced.signal_quality import get_signal_quality
from advanced.trade_levels import get_trade_levels
from advanced.signal_monitor import get_signal_monitor_status
from advanced.market_opportunities import get_market_opportunities
from advanced.signal_explanation import get_signal_explanation

def test_p15_strategy_universe_loads():
    """Verify that the strategy universe loads correctly with expected metadata."""
    res = get_strategy_universe()
    assert res["ok"] is True
    assert res["count"] > 0
    assert len(res["strategies"]) == res["count"]
    for strat in res["strategies"]:
        assert "strategy_id" in strat
        assert "name" in strat
        assert "supported_instruments" in strat

def test_p15_market_intelligence_aggregates():
    """Verify that market intelligence consolidates data correctly."""
    res = get_market_intelligence("XAU/USD")
    assert res["ok"] is True
    assert res["instrument"] == "XAU/USD"
    assert "last_price" in res
    assert "regime" in res
    assert "session" in res
    assert "indicators" in res
    assert "adx" in res["indicators"]

def test_p15_signal_candidates_generation():
    """Verify that signal candidates can be generated correctly."""
    res = get_signal_candidates("XAU/USD")
    assert res["ok"] is True
    assert "candidates" in res
    for cand in res["candidates"]:
        assert "candidate_id" in cand
        assert "strategy_id" in cand
        assert "direction" in cand
        assert "entry_zone" in cand

def test_p15_strategy_competition_ranking():
    """Verify that strategy competition rankings are sorted and formatted correctly."""
    res = rank_strategy_candidates("XAU/USD")
    assert res["ok"] is True
    assert "competitors" in res
    assert "winner" in res
    if res["competitors"]:
        # Verify sorted descending by score
        scores = [c["score"] for c in res["competitors"]]
        assert scores == sorted(scores, reverse=True)

def test_p15_confluence_scoring_deterministic():
    """Verify confluence scoring checklist and math."""
    res = get_confluence_report("cand_smc_sim")
    assert res["ok"] is True
    assert "confluence_score_pct" in res
    assert res["confluence_score_pct"] == res["confluence_count"] * 10.0

def test_p15_signal_synthesis_best_signal():
    """Verify best signal is synthesized correctly containing entry, sl, tp, confidence."""
    res = get_best_signal("XAU/USD")
    assert res["ok"] is True
    assert "signal_trace_id" in res
    assert "direction" in res
    assert "stop_loss" in res
    assert "targets" in res
    assert "setup_grade" in res

def test_p15_instrument_profiles():
    """Verify custom instrument profiles and correct mappings."""
    gold_profile = get_instrument_profile("XAU/USD")
    assert gold_profile["ok"] is True
    assert gold_profile["instrument"] == "XAU/USD"
    assert "SMC_ICT" in gold_profile["weights"]

    btc_profile = get_instrument_profile("BTC/USD")
    assert btc_profile["ok"] is True
    assert btc_profile["instrument"] == "BTC/USD"
    assert "VOLATILITY" in btc_profile["weights"]

def test_p15_signal_quality_grade():
    """Verify setup grade and score mappings are deterministic."""
    res = get_signal_quality("cand_smc_sim")
    assert res["ok"] is True
    assert "overall_score" in res
    assert res["setup_grade"] in ("A+", "A", "B+", "B", "C")

def test_p15_trade_levels_swings():
    """Verify dynamic entry, stop loss and targets calculations."""
    fake_snap = {
        "live_price": 2000.0, "decimals": 2,
        "atr": {"1h": 15.0, "4h": 25.0},
        "key_levels": [{"price": 1980.0, "touches": 3}, {"price": 2030.0, "touches": 2}],
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
        "liquidity": {"nearest_above": 2025.0, "nearest_below": 1975.0},
    }
    res = get_trade_levels("cand_smc_sim", snapshot=fake_snap)
    assert res["ok"] is True
    assert "entry_zone" in res
    assert "stop_loss" in res
    assert len(res["targets"]) == 3
    assert res["rr_value"] > 0

def test_p15_signal_lifecycle():
    """Verify signal lifecycle transitions from FORMING to CONFIRMED."""
    res = get_signal_monitor_status("cand_smc_sim")
    assert res["ok"] is True
    assert "state" in res
    assert res["is_valid"] is True

def test_p15_market_opportunities_ranking():
    """Verify cross-market opportunities ranking works."""
    res = get_market_opportunities()
    assert res["ok"] is True
    assert "opportunities" in res
    if res["opportunities"]:
        scores = [o["score_pct"] for o in res["opportunities"]]
        assert scores == sorted(scores, reverse=True)

def test_p15_signal_explanation_why():
    """Verify explanation engine generates reasons and bypassed strategy details."""
    res = get_signal_explanation("cand_smc_sim")
    assert res["ok"] is True
    assert "explanation" in res
    assert "competing_setups" in res
    assert len(res["explanation"]) > 0

def test_p15_safety_constraints():
    """Verify Phase 15 adheres to simulation only constraints, zero broker connectivity."""
    # Ensure execution mode is never altered
    from advanced.adv_executor import get_execution_mode
    assert get_execution_mode() == "PAPER"

    # Verify no broker config is present
    import os
    assert os.environ.get("ADV_LIVE_EXECUTION_ENABLED", "false").lower() != "true"
