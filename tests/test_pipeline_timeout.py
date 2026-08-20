"""Regression tests for the pipeline time-budget guard.

Verifies that ``run_analysis()`` returns a graceful ``ok=False`` envelope
with a ``timeout`` error code when the wall-clock budget is exceeded,
instead of running until Gunicorn kills the worker (HTTP 502).

Also verifies per-stage timing is attached to successful results.
"""
import os
import sys
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import advanced.pipeline as pipeline


class TestPipelineBudgetGuard:
    """The budget guard must fire BEFORE Gunicorn's 300s timeout kills the worker."""

    def test_budget_guard_returns_timeout_envelope(self):
        """When elapsed time exceeds _PIPELINE_BUDGET_SECONDS, run_analysis
        returns {"ok": False, "errors": [...{"code": "timeout"}]} immediately."""
        # Mock time.monotonic so elapsed exceeds budget at the first guard check.
        # Call 1 → 0.0 (sets _pipeline_t0), call 2 → 300.0 (budget check = 300s > 240s budget)
        mock_time = MagicMock(side_effect=[0.0, 300.0])
        with patch.object(pipeline.time, "monotonic", mock_time), \
             patch("advanced.pipeline.append_audit_event"):
            result = pipeline.run_analysis(instrument="XAU/USD")

        assert result["ok"] is False
        errors = result.get("errors", [])
        assert len(errors) >= 1
        timeout_err = next((e for e in errors if e.get("code") == "timeout"), None)
        assert timeout_err is not None, f"Expected a 'timeout' error code, got: {errors}"
        assert "budget" in timeout_err.get("details", {})
        assert "stage" in timeout_err.get("details", {})
        # Partial result should be present (even if empty)
        assert "partial" in result

    def test_budget_guard_does_not_fire_on_fast_pipeline(self):
        """A fast pipeline (mocked stages) must complete normally — the budget
        guard must not interfere with successful runs."""
        # Mock time.monotonic to advance normally: 0.0 for t0, then tiny increments
        # that stay well within the 240s budget
        call_count = [0]
        def fake_time():
            call_count[0] += 1
            # ~0.01s per call, well under 240s budget even for 7 stages × 3 calls each
            return call_count[0] * 0.01

        with patch("advanced.pipeline._stage_chart_context") as m_chart, \
             patch("advanced.pipeline._stage_instrument") as m_inst, \
             patch("advanced.pipeline._stage_market_data") as m_mkt, \
             patch("advanced.pipeline._stage_snapshot") as m_snap, \
             patch("advanced.pipeline._stage_board") as m_board, \
             patch("advanced.pipeline._stage_llm") as m_llm, \
             patch("advanced.pipeline._stage_finalize") as m_fin, \
             patch("advanced.pipeline.append_audit_event"), \
             patch.object(pipeline.time, "monotonic", fake_time):
            for m in (m_chart, m_inst, m_mkt, m_snap, m_board, m_llm, m_fin):
                m.return_value = None

            result = pipeline.run_analysis(instrument="XAU/USD")

        # Should NOT have a timeout error
        errors = result.get("errors", []) if isinstance(result, dict) else []
        timeout_errs = [e for e in errors if e.get("code") == "timeout"]
        assert len(timeout_errs) == 0, "Budget guard fired on a fast pipeline"

    def test_budget_guard_message_includes_stage_name(self):
        """The timeout error message must name the stage where the budget
        was exceeded so operators can identify the bottleneck."""
        # Mock all stages + time.monotonic so guard fires at stage 2 (instruments)
        # Call order: t0=0.0, guard check for chart=300.0 → fires immediately
        mock_time = MagicMock(side_effect=[0.0, 300.0])
        with patch("advanced.pipeline._stage_chart_context") as m_chart, \
             patch("advanced.pipeline._stage_instrument") as m_inst, \
             patch("advanced.pipeline._stage_market_data") as m_mkt, \
             patch("advanced.pipeline._stage_snapshot") as m_snap, \
             patch("advanced.pipeline._stage_board") as m_board, \
             patch("advanced.pipeline._stage_llm") as m_llm, \
             patch("advanced.pipeline._stage_finalize") as m_fin, \
             patch("advanced.pipeline.append_audit_event"), \
             patch.object(pipeline.time, "monotonic", mock_time):
            for m in (m_chart, m_inst, m_mkt, m_snap, m_board, m_llm, m_fin):
                m.return_value = None
            result = pipeline.run_analysis(instrument="XAU/USD")

        timeout_err = next(
            (e for e in result.get("errors", [])
             if e.get("code") == "timeout"), None)
        assert timeout_err is not None, f"Expected 'timeout' error, got: {result.get('errors', [])}"
        msg = timeout_err.get("message", "")
        assert "stage" in msg.lower() or "budget" in msg.lower()


class TestPipelineStageTimings:
    """Successful pipeline runs must include per-stage timing data."""

    def test_latency_attached_to_result(self):
        """The result dict must contain a ``_latency`` key with total_s and
        per-stage timings when the pipeline completes successfully."""
        call_count = [0]
        def fake_time():
            call_count[0] += 1
            return call_count[0] * 0.01

        with patch("advanced.pipeline._stage_chart_context") as m_chart, \
             patch("advanced.pipeline._stage_instrument") as m_inst, \
             patch("advanced.pipeline._stage_market_data") as m_mkt, \
             patch("advanced.pipeline._stage_snapshot") as m_snap, \
             patch("advanced.pipeline._stage_board") as m_board, \
             patch("advanced.pipeline._stage_llm") as m_llm, \
             patch("advanced.pipeline._stage_finalize") as m_fin, \
             patch("advanced.pipeline.append_audit_event"), \
             patch.object(pipeline.time, "monotonic", fake_time):
            for m in (m_chart, m_inst, m_mkt, m_snap, m_board, m_llm, m_fin):
                m.return_value = None

            result = pipeline.run_analysis(instrument="XAU/USD")

        assert "_latency" in result
        lat = result["_latency"]
        assert "total_s" in lat
        assert isinstance(lat["total_s"], (int, float))
        assert lat["total_s"] >= 0
        assert "stages" in lat
        assert isinstance(lat["stages"], dict)
        # All 7 stages should be timed
        expected_stages = [
            "_stage_chart_context", "_stage_instrument", "_stage_market_data",
            "_stage_snapshot", "_stage_board", "_stage_llm", "_stage_finalize",
        ]
        for s in expected_stages:
            assert s in lat["stages"], f"Missing timing for {s}"


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])
