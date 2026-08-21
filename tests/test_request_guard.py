"""Tests for the Phase-4 request guards (advanced/request_guard.py).

Covers: sliding-window rate limiting (budget, retry-after, sliding expiry,
per-key isolation) and request deduplication (in-flight coalescing, fresh-cache
reuse, cache expiry, waiter-timeout fallback, stable dedup key). All timing is
injected via a fake clock or real threads with events — no sleeps that depend
on wall-clock precision.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced.request_guard import (
    SlidingWindowRateLimiter,
    RequestDedupe,
    analysis_key,
)


class _FakeClock:
    """Deterministic clock for window/cache expiry tests."""

    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now


# ═════════════════════════════════════════════════════════════════════════════
#  Sliding-window rate limiter
# ═════════════════════════════════════════════════════════════════════════════

def test_rate_limiter_allows_up_to_budget():
    clock = _FakeClock(1000.0)
    lim = SlidingWindowRateLimiter(3, 10, clock=clock)
    assert lim.allow("ip") == (True, 0.0)
    assert lim.allow("ip") == (True, 0.0)
    assert lim.allow("ip") == (True, 0.0)
    allowed, retry = lim.allow("ip")
    assert allowed is False
    assert retry > 0.0


def test_rate_limiter_retry_after_is_accurate():
    clock = _FakeClock(1000.0)
    lim = SlidingWindowRateLimiter(1, 10, clock=clock)
    assert lim.allow("ip") == (True, 0.0)
    clock.now = 1005.0
    allowed, retry = lim.allow("ip")
    assert allowed is False
    assert abs(retry - 5.0) < 1e-6  # oldest hit (t=1000) slides out at t=1010


def test_rate_limiter_window_slides_as_hits_age():
    clock = _FakeClock(1000.0)
    lim = SlidingWindowRateLimiter(3, 10, clock=clock)
    lim.allow("ip")  # t=1000
    lim.allow("ip")  # t=1000
    lim.allow("ip")  # t=1000
    assert lim.allow("ip")[0] is False
    # Advance past the window: all three hits are now stale → budget restored.
    clock.now = 1011.0
    allowed, _ = lim.allow("ip")
    assert allowed is True


def test_rate_limiter_is_per_key():
    lim = SlidingWindowRateLimiter(1, 10)
    assert lim.allow("a") == (True, 0.0)
    assert lim.allow("b") == (True, 0.0)  # independent budget
    assert lim.allow("a")[0] is False


def test_rate_limiter_reset():
    clock = _FakeClock(1000.0)
    lim = SlidingWindowRateLimiter(1, 10, clock=clock)
    lim.allow("ip")
    assert lim.allow("ip")[0] is False
    lim.reset("ip")
    assert lim.allow("ip") == (True, 0.0)


def test_rate_limiter_config_wired():
    from advanced.config import RATE_LIMIT_MAX_REQUESTS, RATE_LIMIT_WINDOW_SECONDS
    from advanced.request_guard import rate_limiter
    assert RATE_LIMIT_MAX_REQUESTS >= 1
    assert RATE_LIMIT_WINDOW_SECONDS >= 1
    assert rate_limiter.max_requests == RATE_LIMIT_MAX_REQUESTS
    assert rate_limiter.window_seconds == RATE_LIMIT_WINDOW_SECONDS


# ═════════════════════════════════════════════════════════════════════════════
#  Request deduplication — in-flight coalescing
# ═════════════════════════════════════════════════════════════════════════════

def test_inflight_duplicate_coalesces_single_run():
    """A waiter sharing the runner's key must NOT run the work; it reuses the
    runner's result."""
    dedupe = RequestDedupe(cache_seconds=10, wait_seconds=10)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def work():
        calls.append(1)
        entered.set()
        release.wait(timeout=5)
        return {"result": "done"}

    results = []

    def run_runner():
        results.append(dedupe.submit("key", work))

    t = threading.Thread(target=run_runner)
    t.start()
    assert entered.wait(timeout=2)  # runner is now blocked inside work
    waiter_result, waiter_reused = dedupe.submit("key", work)
    release.set()
    t.join(timeout=5)

    runner_result, runner_reused = results[0]
    assert calls == [1]                     # fn ran exactly once
    assert runner_result == {"result": "done"}
    assert waiter_result == {"result": "done"}
    assert runner_reused is False
    assert waiter_reused is True


def test_distinct_keys_are_not_coalesced():
    dedupe = RequestDedupe(cache_seconds=10, wait_seconds=1)
    calls = []

    def make(k):
        def _f():
            calls.append(k)
            return k
        return _f

    r1, u1 = dedupe.submit("a", make("a"))
    r2, u2 = dedupe.submit("b", make("b"))
    assert calls == ["a", "b"]
    assert r1 == "a" and r2 == "b"
    assert u1 is False and u2 is False


def test_completed_result_reused_within_cache_window():
    """A duplicate submitted right after completion reuses the cached result —
    the rapid-double-click case."""
    dedupe = RequestDedupe(cache_seconds=10, wait_seconds=1)
    calls = []

    def work():
        calls.append(1)
        return "result"

    r1, u1 = dedupe.submit("k", work)
    r2, u2 = dedupe.submit("k", work)
    assert calls == [1]
    assert u1 is False and u2 is True
    assert r1 == r2 == "result"


def test_cache_expiry_reruns_the_work():
    clock = _FakeClock(100.0)
    dedupe = RequestDedupe(cache_seconds=10, wait_seconds=1, clock=clock)
    calls = []

    def work():
        calls.append(1)
        return "r"

    dedupe.submit("k", work)      # completes at t=100
    clock.now = 115.0             # 15s later → outside the 10s cache window
    result, reused = dedupe.submit("k", work)
    assert reused is False
    assert calls == [1, 1]        # work ran again (cache expired)


def test_waiter_timeout_falls_back_to_running():
    """A waiter that gives up waiting runs the work itself (the one rare path
    where work runs twice — bounded by design)."""
    dedupe = RequestDedupe(cache_seconds=10, wait_seconds=0.1)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def work():
        calls.append(1)
        entered.set()
        release.wait(timeout=5)
        return "slow"

    results = []

    def run_runner():
        results.append(dedupe.submit("k", work))

    t = threading.Thread(target=run_runner)
    t.start()
    assert entered.wait(timeout=2)
    waiter_result, waiter_reused = dedupe.submit("k", work)  # times out at 0.1s
    release.set()
    t.join(timeout=5)

    assert waiter_result == "slow"
    assert waiter_reused is False  # waiter ran the work itself
    assert calls == [1, 1]         # runner + waiter fallback


def test_dedupe_config_wired():
    from advanced.config import DEDUPE_WINDOW_SECONDS, DEDUPE_WAIT_SECONDS
    from advanced.request_guard import request_dedupe
    assert DEDUPE_WINDOW_SECONDS >= 1
    assert DEDUPE_WAIT_SECONDS >= 1
    assert request_dedupe.cache_seconds == DEDUPE_WINDOW_SECONDS
    assert request_dedupe.wait_seconds == DEDUPE_WAIT_SECONDS


def test_analysis_key_normalizes_chart_data_key_order():
    k1 = analysis_key("XAU/USD", "note", None, None,
                      {"usable": True, "b": 2, "a": 1})
    k2 = analysis_key("XAU/USD", "note", None, None,
                      {"b": 2, "a": 1, "usable": True})
    assert k1 == k2
    k3 = analysis_key("XAU/USD", "note", None, None, None)
    assert k3 != k1
    k4 = analysis_key("BTC/USD", "note", None, None, None)
    assert k4 != k3


def test_analysis_key_distinguishes_timeframes():
    """Defect 3: requests differing only in chart_timeframe must NOT share a
    dedupe slot — a 15m request fired right after a 4h one previously reused
    the 4h board for the whole 75s window."""
    k_4h = analysis_key("XAU/USD", "", None, None, None, chart_timeframe="4h")
    k_15m = analysis_key("XAU/USD", "", None, None, None,
                         chart_timeframe="15m")
    assert k_4h != k_15m
    # Same timeframe → same key (dedupe still works for true duplicates).
    assert analysis_key("XAU/USD", "", None, None, None,
                        chart_timeframe="4h") == k_4h
    # Omitted vs explicit-None are identical (backward compatible).
    assert analysis_key("XAU/USD", "n", None, None, None) == \
        analysis_key("XAU/USD", "n", None, None, None, chart_timeframe=None)


def test_analysis_key_timeframe_case_insensitive():
    """'4H' and '4h' name the same request — normalize before keying."""
    assert analysis_key("XAU/USD", "", None, None, None,
                        chart_timeframe="4H") == \
        analysis_key("XAU/USD", "", None, None, None,
                     chart_timeframe="4h")


def test_analysis_key_dedupe_slots_isolated_by_timeframe():
    """End-to-end through RequestDedupe: two different-timeframe submissions
    inside one cache window must each run their own function and get their
    own result."""
    from advanced.request_guard import RequestDedupe
    d = RequestDedupe(60, 5)
    calls = []
    r1, reused1 = d.submit(
        analysis_key("XAU/USD", "", None, None, None, "4h"),
        lambda: (calls.append("4h") or {"tf": "4h"}))
    r2, reused2 = d.submit(
        analysis_key("XAU/USD", "", None, None, None, "15m"),
        lambda: (calls.append("15m") or {"tf": "15m"}))
    assert r1 == {"tf": "4h"}
    assert r2 == {"tf": "15m"}
    assert calls == ["4h", "15m"]
    # And a repeat of the first within the window is served from cache.
    r3, reused3 = d.submit(
        analysis_key("XAU/USD", "", None, None, None, "4h"),
        lambda: (_ for _ in ()).throw(AssertionError("must not re-run")))
    assert reused3 is True
