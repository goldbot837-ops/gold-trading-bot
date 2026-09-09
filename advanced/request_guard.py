"""
Rate limiting + request deduplication for the Advanced Analyzing endpoints.

Each full analysis is one or more LLM calls, so two failure modes matter at
the route boundary: one client hammering the endpoint (quota exhaustion) and
one client double-clicking the same analysis (duplicated LLM + DB work). These
two guards sit in front of the pipeline and address both.

Both guards are thread-safe, in-memory and per-process — deliberately no Redis
or external state. A Railway single-process deploy gets correct protection
without adding infra; a future multi-worker deploy would move the same logic to
a shared store without changing the callers' API.

  SlidingWindowRateLimiter
      Per-key sliding-window counter. A request is allowed when the window
      (window_seconds) holds fewer than max_requests prior timestamps. Stale
      timestamps are pruned lazily on every call so the window really slides.
      ``allow()`` returns (allowed, retry_after_seconds) so the route can emit
      a 429 with an accurate ``Retry-After`` header.

  RequestDedupe
      Coalesces identical in-flight AND recently-completed analyses. The first
      caller becomes the RUNNER and runs the work; a duplicate caller becomes a
      WAITER, blocks up to wait_seconds and reuses the runner's result instead
      of duplicating the pipeline. A completed result stays reusable for
      cache_seconds, so a rapid double-click never runs the analysis twice.
      ``submit(key, fn)`` returns ``(result, reused)`` — ``reused=True`` means
      the caller did NOT run ``fn``. If a waiter gives up waiting (the analysis
      genuinely exceeds the wait budget), it falls back to running ``fn``
      itself; that is the one path where work can run twice, and it is rare by
      design.
"""
import json
import threading
import time

from .config import (
    DEDUPE_WAIT_SECONDS,
    DEDUPE_WINDOW_SECONDS,
    RATE_LIMIT_MAX_REQUESTS,
    RATE_LIMIT_WINDOW_SECONDS,
)

# ─────────────────────────────────────────────────────────────────────────────
#  Sliding-window rate limiter
# ─────────────────────────────────────────────────────────────────────────────

class SlidingWindowRateLimiter:
    """Per-key sliding-window rate limiter.

    ``max_requests`` requests are allowed per ``window_seconds`` per key.
    Thread-safe; timestamps pruned lazily on each call.
    """

    def __init__(self, max_requests, window_seconds, *, clock=time.monotonic):
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(0.0, float(window_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._hits = {}  # key -> sorted list[float] of hit timestamps

    def allow(self, key):
        """Record a request for ``key``.

        Returns ``(allowed, retry_after)``:
          * allowed=True  → within budget, the request was recorded.
          * allowed=False → over budget; ``retry_after`` is the seconds until
            the oldest hit in the window slides out.
        """
        now = self._clock()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                self._hits[key] = [now]
                return True, 0.0
            # Prune hits older than the window — the window slides forward.
            cutoff = now - self.window_seconds
            if hits and hits[0] <= cutoff:
                hits = [t for t in hits if t > cutoff]
                self._hits[key] = hits
            if len(hits) >= self.max_requests:
                retry_after = max(0.0, self.window_seconds - (now - hits[0]))
                return False, retry_after
            hits.append(now)
            return True, 0.0

    def reset(self, key=None):
        """Clear all hits (or just ``key``). Test/diagnostics helper."""
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


# ─────────────────────────────────────────────────────────────────────────────
#  In-flight + short-window request deduplication
# ─────────────────────────────────────────────────────────────────────────────

class RequestDedupe:
    """Coalesce identical analysis requests (in-flight and recently cached).

    ``submit(key, fn)`` returns ``(result, reused)``. Runner/waiter protocol:
      * FIRST caller with a key → RUNNER. ``fn`` runs once (outside the lock),
        the result is stored in the slot, the slot is marked done.
      * LATER caller, runner still running → WAITER. Blocks on the slot's event
        up to ``wait_seconds``, then returns the runner's stored result.
      * LATER caller, result done and younger than ``cache_seconds`` →
        returns the cached result immediately.
      * WAITER whose wait expires → falls back to running ``fn`` itself and
        returns ``(result, False)``.
    """

    def __init__(self, cache_seconds=75, wait_seconds=45, *, clock=time.monotonic):
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.wait_seconds = max(0.0, float(wait_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._slots = {}  # key -> {"event", "result", "done", "ts"}

    def submit(self, key, fn):
        now = self._clock()
        with self._lock:
            slot = self._slots.get(key)
            if slot is not None and slot["done"] and \
                    now - slot["ts"] > self.cache_seconds:
                # Stale completed result — evict and become the runner.
                del self._slots[key]
                slot = None
            if slot is None:
                slot = {"event": threading.Event(), "result": None,
                        "done": False, "ts": now}
                self._slots[key] = slot
                runner = True
            else:
                runner = False
            event = slot["event"]

        if runner:
            try:
                result = fn()
                with self._lock:
                    slot["result"] = result
                    slot["done"] = True
                    slot["ts"] = self._clock()
                    self._slots[key] = slot
                return result, False
            finally:
                event.set()

        # Waiter: fresh cached result, else wait for the runner.
        if slot["done"]:
            return slot["result"], True
        event.wait(self.wait_seconds)
        with self._lock:
            if self._slots.get(key) is slot and slot["done"]:
                return slot["result"], True
        # Runner finished but the slot was already replaced, or we timed out —
        # run the work ourselves rather than returning nothing.
        result = fn()
        return result, False

    def clear(self):
        """Drop all slots. Test/diagnostics helper."""
        with self._lock:
            self._slots.clear()


# ─────────────────────────────────────────────────────────────────────────────
#  Module-level singletons for the dashboard adv routes
# ─────────────────────────────────────────────────────────────────────────────
# Imported lazily by dashboard/app.py (``from advanced.request_guard import
# rate_limiter, request_dedupe``) so a stateful single-process deploy shares ONE
# limiter + dedupe across requests, keyed per client IP / per analysis.

rate_limiter = SlidingWindowRateLimiter(
    RATE_LIMIT_MAX_REQUESTS, RATE_LIMIT_WINDOW_SECONDS)

request_dedupe = RequestDedupe(
    DEDUPE_WINDOW_SECONDS, DEDUPE_WAIT_SECONDS)


# ─────────────────────────────────────────────────────────────────────────────
#  Stable dedup key builder
# ─────────────────────────────────────────────────────────────────────────────

def analysis_key(instrument, user_note, vision_summary, vision_instrument,
                 vision_chart_data, chart_timeframe=None):
    """Stable tuple identifying one analysis — two requests with the same key
    are considered duplicates and share a single pipeline run.

    vision_chart_data is normalized via ``json.dumps(sort_keys=True)`` so the
    same chart content hashes identically regardless of key order.

    chart_timeframe distinguishes otherwise-identical analyses that differ
    only in requested timeframe; without it a 15m request fired right after
    a 4h one reused the 4h board for 75s (DEDUPE_WINDOW_SECONDS). It is
    normalized to lowercase/None here so "4H" and "4h" name one request.
    """
    tf = (chart_timeframe or "").strip().lower() if isinstance(
        chart_timeframe, str) else None
    return (instrument, user_note, vision_summary, vision_instrument,
            json.dumps(vision_chart_data, sort_keys=True)
            if vision_chart_data else None,
            tf or None)
