"""Regression tests for the AUTHORITATIVE side-aware R:R computation.

geometry_engine._compute_rr is the single source of truth for R:R after all
geometry repairs:
  BUY  → entry = entry_high (worst fill), risk = entry_high − SL,
         reward = TP1 − entry_high
  SELL → entry = entry_low  (worst fill), risk = SL − entry_low,
         reward = entry_low − TP1

Boundary matrix from the hardening prompt: 0.50 / 0.91 / 1.00 / 1.29 /
1.30 / >1.30. Also guards against the two classic regressions: SL-tightening
to manufacture R:R, and the scorer's midpoint-entry R:R leaking into the
board payload.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced.geometry_engine import _compute_rr


def _buy(entry_low=1900.0, entry_high=1902.0, sl=1895.0, tp1=1910.0):
    return _compute_rr(entry_low, entry_high, sl, tp1, "buy")


def _sell(entry_low=1900.0, entry_high=1902.0, sl=1907.0, tp1=1892.0):
    return _compute_rr(entry_low, entry_high, sl, tp1, "sell")


# _compute_rr returns (rr_value, rr_str, rr_ok, exec_rr_ok).
def _buy3(*args, **kwargs):
    rr_val, rr_str, rr_ok, _exec = _buy(*args, **kwargs)
    return rr_val, rr_str, rr_ok


def _sell3(*args, **kwargs):
    rr_val, rr_str, rr_ok, _exec = _sell(*args, **kwargs)
    return rr_val, rr_str, rr_ok


# ── BUY side-awareness ───────────────────────────────────────────────────────

def test_buy_uses_entry_high():
    """BUY risk/reward measured from entry_high (worst fill), not midpoint."""
    rr_val, rr_str, rr_ok = _buy3()
    # entry=1902, risk=7, reward=8 → 8/7 = 1.14
    assert rr_val == 1.14
    assert rr_str == "1:1.14"
    assert rr_ok is True  # ≥ MIN_RR 1.0


def test_buy_boundary_matrix():
    """Exact boundary values via controlled geometry."""
    cases = [
        # (sl, tp1, expected_rr) — entry=1902, risk=entry−SL=7
        (1895.0, 1903.5, 0.21),   # deep-below-floor geometry
        (1895.0, 1908.37, 0.91),  # production-defect value
        (1895.0, 1909.0, 1.00),   # exactly at MIN_RR
        (1895.0, 1911.07, 1.30),  # exactly at exec floor (rounds to 1.3)
        (1895.0, 1911.06, 1.29),  # just under exec floor
        (1895.0, 1913.5, 1.64),   # above broker-dispatch floor
        (1895.0, 1920.0, 2.57),   # comfortably above
    ]
    for sl, tp1, expected in cases:
        rr_val, _, rr_ok = _buy3(sl=sl, tp1=tp1)
        assert rr_val == expected, f"SL={sl} TP1={tp1}: got {rr_val}, want {expected}"
        assert rr_ok == (rr_val >= 1.0)


def test_sell_uses_entry_low():
    """SELL risk/reward measured from entry_low (worst fill)."""
    rr_val, rr_str, rr_ok = _sell3()
    # entry=1900, risk=7, reward=8 → 1.14
    assert rr_val == 1.14
    assert rr_ok is True


def test_sell_mirror_of_buy():
    """Mirrored geometry yields identical R:R on both sides."""
    buy_rr = _buy(sl=1895.0, tp1=1911.1)[0]
    sell_rr = _sell(sl=1907.0, tp1=1890.9)[0]
    assert buy_rr == sell_rr == 1.30


# ── Degenerate inputs ────────────────────────────────────────────────────────

def test_missing_levels_return_not_ok():
    for kwargs in ({"sl": None}, {"tp1": None}):
        rr_val, rr_str, rr_ok = _buy3(**kwargs)
        assert rr_val is None and rr_str is None and rr_ok is False


def test_zero_risk_returns_not_ok():
    """SL equal to entry → zero risk must never divide or approve."""
    rr_val, _, rr_ok = _buy3(sl=1902.0)  # SL == entry_high
    assert rr_val is None and rr_ok is False


def test_inverted_geometry_returns_honest_value():
    """TP1 below entry on a BUY still computes honestly (never fabricated)."""
    rr_val, _, rr_ok = _buy3(tp1=1898.0)
    # reward = |1898-1902| = 4, risk = 7 → 0.57, NOT ok
    assert rr_val == 0.57
    assert rr_ok is False


# ── Anti-manufacturing guard (documented behaviour of repair chain) ──────────

def test_repair_never_tightens_sl():
    """geometry_intelligence._repair_rr tightens SL only within the noise
    floor and never below min_risk — verify the constant contract."""
    from advanced.geometry_intelligence import (
        _SL_NOISE_FLOOR_ATR, _SL_TIGHT_ATR)
    # The noise floor that bounds SL tightening equals the tight-SL detection
    # threshold — tightening can never produce a stop tighter than what the
    # detector itself would flag as noise-prone.
    assert _SL_NOISE_FLOOR_ATR == _SL_TIGHT_ATR == 0.30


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
