"""Regression tests for the direction-vs-execution-eligibility split.

Covers the production defect where a BUY signal with R:R 0.91 still showed
"VALIDATED & APPROVED" and an enabled Execute button. The pipeline must emit
execution_eligible / execution_blockers computed from the FINAL geometry's
authoritative side-aware R:R, market gates, and hard scorer checks — while
the directional signal itself (direction + all levels) stays fully intact.

R:R boundary matrix required by the hardening prompt:
  0.50 / 0.91 / 1.00 / 1.29 → NOT eligible
  1.30                      → eligible (floor is inclusive)
  >1.30                     → eligible
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced.config import EXEC_MIN_RR
from advanced.pipeline import _compute_execution_eligibility


# ─────────────────────────────────────────────────────────────────────────────
# Helpers — minimal final-signal shapes as produced by the pipeline
# ─────────────────────────────────────────────────────────────────────────────

def _signal(rr_value=None, rr_ok=None, side="buy", complete=True):
    sig = {
        "verdict": "TRADE",
        "status": "ACTIVE",
        "bias": "long" if side == "buy" else "short",
        "direction": side,
    }
    if complete:
        sig.update({
            "entry_zone": {"low": 1900.0, "high": 1902.0},
            "stop_loss": 1895.0,
            "invalidation": 1893.0,
            "target_1": 1910.0,
            "target_2": 1920.0,
            "target_3": 1935.0,
            "rr_value": rr_value,
            "rr_ok": rr_ok,
        })
    else:
        sig.update({
            "entry_zone": None, "stop_loss": None, "invalidation": None,
            "target_1": None, "target_2": None, "target_3": None,
            "rr_value": None, "rr_ok": None,
        })
    return sig


def _ctx(gates_allowed=True, checks=None, freshness="FRESH"):
    return {
        "gates": {"allowed": gates_allowed, "codes": [], "reasons": [],
                  "warnings": []} if gates_allowed is not None else None,
        "score_result": {"checks": checks or []},
        "data_freshness": {"freshness_state": freshness},
    }


def _check(name, passed):
    return {"name": name, "passed": passed, "detail": ""}


# ─────────────────────────────────────────────────────────────────────────────
# 1. Authoritative R:R boundary matrix (side-aware geometry value)
# ─────────────────────────────────────────────────────────────────────────────

def test_rr_boundaries():
    """0.50/0.91/1.00/1.29 blocked; 1.30 inclusive floor passes; above passes."""
    for rr in (0.50, 0.91, 1.00, 1.29):
        elig, blockers = _compute_execution_eligibility(
            _signal(rr_value=rr, rr_ok=False), _ctx())
        assert elig is False, f"R:R {rr} must NOT be execution-eligible"
        assert any(b.startswith("RR_BELOW_FLOOR") for b in blockers), \
            f"R:R {rr} must produce RR_BELOW_FLOOR blocker, got {blockers}"

    # Floor is inclusive at EXEC_MIN_RR.
    assert EXEC_MIN_RR == 1.3
    elig, blockers = _compute_execution_eligibility(
        _signal(rr_value=1.30, rr_ok=True), _ctx())
    assert elig is True, f"R:R exactly {EXEC_MIN_RR} must be eligible"

    for rr in (1.31, 1.50, 2.00, 3.00):
        elig, blockers = _compute_execution_eligibility(
            _signal(rr_value=rr, rr_ok=True), _ctx())
        assert elig is True, f"R:R {rr} must be eligible"


def test_rr_ok_false_blocks_even_with_passing_value():
    """rr_ok=False is authoritative even if rr_value looks acceptable."""
    elig, blockers = _compute_execution_eligibility(
        _signal(rr_value=2.0, rr_ok=False), _ctx())
    assert elig is False
    assert any(b.startswith("RR_BELOW_FLOOR") for b in blockers)


def test_missing_rr_blocks():
    """No R:R value → cannot approve execution."""
    elig, blockers = _compute_execution_eligibility(
        _signal(rr_value=None, rr_ok=None), _ctx())
    assert elig is False
    assert any(b.startswith("RR_BELOW_FLOOR") for b in blockers)


def test_rr_band_between_floors_blocked():
    """Production-caught case: R:R 1.09 passes the geometry floor (MIN_RR
    1.0 → rr_ok=True) but sits below EXEC_MIN_RR 1.3 — execution must still
    be blocked even though rr_ok says True."""
    sig = _signal(rr_value=1.09, rr_ok=True)
    elig, blockers = _compute_execution_eligibility(sig, _ctx())
    assert elig is False
    assert any(b.startswith("RR_BELOW_FLOOR") for b in blockers)
    # Direction and levels untouched by the eligibility verdict.
    assert sig["verdict"] == "TRADE"
    assert sig["direction"] == "buy"


# ─────────────────────────────────────────────────────────────────────────────
# 2. Geometry completeness
# ─────────────────────────────────────────────────────────────────────────────

def test_incomplete_geometry_blocks():
    """Missing SL or TP1 → NO_VALID_GEOMETRY, never approval."""
    for mutate in ("stop_loss", "target_1", "entry_zone"):
        sig = _signal(rr_value=2.0, rr_ok=True)
        sig[mutate] = None
        elig, blockers = _compute_execution_eligibility(sig, _ctx())
        assert elig is False, f"missing {mutate} must block execution"
        assert "NO_VALID_GEOMETRY" in blockers


def test_incomplete_geometry_still_directional():
    """Blocked eligibility must not strip the directional payload."""
    sig = _signal(complete=False)
    sig["verdict"] = "TRADE"
    elig, _ = _compute_execution_eligibility(sig, _ctx())
    assert elig is False
    # Direction + verdict untouched — the no-WAIT invariant holds.
    assert sig["verdict"] == "TRADE"
    assert sig["direction"] == "buy"


# ─────────────────────────────────────────────────────────────────────────────
# 3. Gates / scorer checks / data freshness intersections
# ─────────────────────────────────────────────────────────────────────────────

def test_closed_gates_block():
    sig = _signal(rr_value=2.0, rr_ok=True)
    ctx = _ctx()
    ctx["gates"] = {"allowed": False, "codes": ["news_blackout"],
                    "reasons": ["NFP in 30m"], "warnings": []}
    elig, blockers = _compute_execution_eligibility(sig, ctx)
    assert elig is False
    assert any(b.startswith("GATE_NEWS_BLACKOUT") for b in blockers)


def test_hard_scorer_failures_block():
    sig = _signal(rr_value=2.0, rr_ok=True)
    checks = [
        _check("SL on structure", True),
        _check("HTF alignment", False),
        _check("entry reachable", False),
        # Advisory-only checks must NOT block:
        _check("costs eat R:R", False),
        _check("session alignment", False),
        _check("R:R below floor", False),
    ]
    elig, blockers = _compute_execution_eligibility(sig, _ctx(checks=checks))
    assert elig is False
    assert any("HTF_ALIGNMENT" in b for b in blockers)
    assert any("ENTRY_REACHABLE" in b for b in blockers)
    # Advisory exclusions hold.
    assert not any("COSTS_EAT" in b.upper() for b in blockers)
    assert not any("SESSION_ALIGNMENT" in b for b in blockers)
    assert not any(b.startswith("CHECK_FAILED_R_R_BELOW_FLOOR")
                   for b in blockers)


def test_advisory_failures_do_not_block():
    """costs-eat-R:R and session alignment stay advisory (documented fail-open)."""
    sig = _signal(rr_value=2.0, rr_ok=True)
    checks = [_check("costs eat R:R", False),
              _check("session alignment", False)]
    elig, _ = _compute_execution_eligibility(sig, _ctx(checks=checks))
    assert elig is True


def test_stale_data_blocks():
    sig = _signal(rr_value=2.0, rr_ok=True)
    elig, blockers = _compute_execution_eligibility(
        sig, _ctx(freshness="STALE"))
    assert elig is False
    assert "DATA_STALE" in blockers


def test_all_clear_is_eligible():
    sig = _signal(rr_value=1.8, rr_ok=True)
    checks = [_check(n, True) for n in
              ("SL on structure", "HTF alignment", "entry reachable")]
    elig, blockers = _compute_execution_eligibility(sig, _ctx(checks=checks))
    assert elig is True
    assert blockers == []


def test_no_gates_payload_does_not_block():
    """gates=None (provider outage path) must not fabricate a blocker."""
    sig = _signal(rr_value=2.0, rr_ok=True)
    ctx = _ctx()
    ctx["gates"] = None
    elig, blockers = _compute_execution_eligibility(sig, ctx)
    assert elig is True
    assert not any(b.startswith("GATE_") for b in blockers)


# ─────────────────────────────────────────────────────────────────────────────
# 4. Direction ≠ approval semantics
# ─────────────────────────────────────────────────────────────────────────────

def test_blocked_signal_keeps_levels_and_direction():
    """The exact production scenario: BUY, R:R 0.91 — visible but not approved."""
    sig = _signal(rr_value=0.91, rr_ok=False, side="buy")
    elig, blockers = _compute_execution_eligibility(sig, _ctx())
    assert elig is False
    assert any(b.startswith("RR_BELOW_FLOOR") for b in blockers)
    # Signal remains fully directional with every level intact.
    assert sig["verdict"] == "TRADE"
    assert sig["direction"] == "buy"
    assert sig["entry_zone"]["low"] == 1900.0
    assert sig["stop_loss"] == 1895.0
    assert sig["target_3"] == 1935.0
    assert sig["rr_value"] == 0.91


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
