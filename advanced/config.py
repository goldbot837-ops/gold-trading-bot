"""
Centralized configuration for the Advanced Analysis backend.

Single home for the genuine Advanced Analysis tuning knobs and operational
parameters that are shared across modules. Modules import these names so the
value lives in exactly one place — no drifted copies between board.py,
board_levels.py and scoring.py.

Groups
------
  * Evidence / quality — Deterministic Signal Board weights, thresholds and
    penalties (board.py).
  * Risk / levels      — R:R floors and fee assumptions shared by board.py,
    board_levels.py and scoring.py.
  * Market data        — cache TTL and provider cooldown (market.py).
  * Providers          — LLM provider timeout budget and rate-limit policy
    (providers.py).

Operational knobs (caches, timeouts) are env-overridable, Railway style, so a
deploy can tune them without a code change. Analytical constants (weights,
floors, penalties) are deliberately NOT env-overridable: they encode trading
rules, and letting a stray env var silently change signal behavior is the kind
of surprise the architecture explicitly avoids.
"""
import os


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# ── Evidence weights (evidence.py / board.py) ───────────────────────────────
# Per-source weight; the board's max score is the sum (107). Changing a weight
# changes the directional vote — treat as BEHAVIOR CHANGING. The last four are
# the Phase-2 momentum / volatility / volume sources.
EVIDENCE_WEIGHTS = {
    "struct_4h": 20,
    "struct_1h": 10,
    "ema":       15,
    "fvg_4h":     8,
    "fvg_1h":     6,
    "ob_4h":      8,
    "ob_1h":      6,
    "rsi":        6,
    "key":        6,
    "macd":       8,
    "bb_squeeze": 5,
    "volume":     4,
    "vwap":       5,
    "macro_dxy":   4,
    "macro_smt":   3,
    "ict_ote":     4,
    "ict_sweep":   4,
    "ict_model":   3,
}

# Phase-6 regime-adaptive evidence multipliers (item 23). In a trend the SMC
# structure carries more of the vote; in a range, RSI extreme and key-level
# proximity lead while structure fades. Multipliers are capped at ±20% of base
# so tuning can never overpower a source (overfit mitigation). Analytical
# constants are deliberately NOT env-overridable — see module docstring.
REGIME_WEIGHT_MULTIPLIERS = {
    "trending": {"struct_4h": 1.2, "struct_1h": 1.1, "rsi": 0.8},
    "ranging": {"rsi": 1.2, "key": 1.2, "struct_4h": 0.8, "struct_1h": 0.8},
}

# Phase-6 per-instrument RSI extreme thresholds (item 24). Base 30/70; offsets
# widen the extremes for trend-happy instruments (XAU, BTC) so RSI is slower
# to scream, and tighten them for range-bound FX pairs so RSI is quicker.
# Unlisted instruments fall back to the base 30/70.
RSI_OVERSOLD = 30
RSI_OVERBOUGHT = 70
RSI_THRESHOLD_OFFSETS = {
    "XAU/USD": (-3, +3),   # (27, 73) wider — gold trends hard
    "BTC/USD": (-3, +3),   # (27, 73) wider — crypto trends hard
    "EUR/USD": (+2, -2),   # (32, 68) tighter — range-bound FX
    "GBP/USD": (+2, -2),   # (32, 68) tighter — range-bound FX
}

# Quality score = agreement_weight * agreement + coverage_weight * coverage
QUALITY_AGREEMENT_WEIGHT = 0.62
QUALITY_COVERAGE_WEIGHT   = 0.38

# Quality bands
QUALITY_STRONG     = 72
QUALITY_MODERATE   = 50
QUALITY_WEAK_FLOOR = 38
AGREE_FLOOR        = 0.55   # min agreement share to call a direction

# Penalties (subtracted from the quality score)
PEN_CONFLICT   = 10
PEN_ENTRY_FAR  = 8
PEN_RR_FLOOR   = 12
PEN_RR_EXTREME = 8    # extreme R:R — unrealistic reward / noise-tight stop
PEN_TIGHT_SL   = 5    # stop within 0.3% of price — likely noise-stopped

# A stop narrower than this share of price is treated as noise-prone
TIGHT_SL_PCT   = 0.003

# ── Risk / levels (board.py, board_levels.py, scoring.py) ─────────────────────
MIN_RR            = 1.0    # knowledge: below 1:1 is poor risk; 1.0–1.3 is borderline
EXEC_MIN_RR       = 1.3    # execution-eligibility floor (knowledge "min_rr" 1:1.3) —
                           # drives execution_eligible on the analyzed signal. Ladder:
                           # MIN_RR 1.0 = geometry repair target · EXEC_MIN_RR 1.3 =
                           # analysis approval · adv_executor 1.5 = broker dispatch.
PRO_RR            = 2.0    # professional floor
RR_EXTREME        = 10     # reward:risk above this is treated as unrealistic
TAKER_FEE_PCT     = 0.001  # 0.1% per side (matches root config.py)
SLIPPAGE_PCT      = 0.0005 # 0.05% per side (matches root config.py)
MAX_ENTRY_SLIP_PCT = 0.005 # entry zone not more than 0.5% from price

# ── Intraday signal lifecycle (intraday.py / gates.py / lifecycle.py) ─────────
# Per-chart-timeframe hold horizon in hours — the "never multi-day" contract.
# A 5m setup is actionable for a couple of hours, a 1h setup up to 12h, and the
# slowest chart the engine accepts (4H) still expires within a single day. The
# button flow (no chart) uses 1H semantics via DEFAULT_HOLD_HORIZON_HOURS, so a
# chartless analysis can never turn into a multi-day positional signal.
HOLD_HORIZON_HOURS = {"5m": 2, "15m": 4, "30m": 6, "1h": 12, "4h": 24}
DEFAULT_HOLD_HORIZON_HOURS = 12

# Intraday target cap — a target farther than this multiple of ATR is not a
# same-day reach (validate_levels enforces the same 2.5× ATR clip intraday).
INTRADAY_TARGET_ATR = 2.5

# Machine-readable WAIT codes — first-class results, not prose, so the UI can
# distinguish "market closed" from "news blackout" from "no directional confluence" without
# parsing text. Stored on the signal and rendered as distinguishable chips.
WAIT_CODE_MARKET_CLOSED = "market_closed"
WAIT_CODE_NEWS_BLACKOUT = "news_blackout"
WAIT_CODE_SESSION_OFF   = "session_off"
WAIT_CODE_NO_CONFLUENCE = "no_directional_confluence"
WAIT_CODE_LEGACY_NO_CONFLUENCE = "no_confluence"
WAIT_CODE_QUALITY_FELL  = "quality_fell"
WAIT_CODE_DATA_UNAVAILABLE = "data_unavailable"
WAIT_CODE_FUNDA_CONFLICT = "fundamental_conflict"
WAIT_CODE_GEOMETRY_FAILED = "geometry_validation_failed"

# Statistical performance minimum sample size (journal/database.py)
MIN_RESOLVED_SAMPLE_SIZE = 5


# ── Fundamental confluence (confluence.py) ─────────────────────────────────────
# Direction-neutral: the calendar carries impact + time, not a directional stance,
# so the confluence layer penalises event risk without inventing "CPI bearish →
# downgrade buys".  Feed unavailable / no events → neutral (fail-open, zero
# change to the common case).
PEN_FUNDA_EVENT_HORIZON = 10   # high-impact event inside the hold horizon
PEN_FUNDA_EVENT_IMINENT = 18   # event ≤ FUNDA_IMINENT_HOURS out → material conflict
FUNDA_IMINENT_HOURS     = 3.0  # hours before event → prefer WAIT (pre-blackout zone)

# ── Scorer enforcement (pipeline.py) ───────────────────────────────────────────
# When score_signal returns ok=False (R:R below floor, structure conflict, etc.)
# the pipeline applies quality penalties to setup_confidence.score — these are
# hard rules from the knowledge base, not advisory penalties. The verdict stays
# TRADE; quality score absorbs the penalty.

# ── Market data (market.py) ───────────────────────────────────────────────────
CACHE_SECONDS          = _env_int("ADV_CACHE_SECONDS", 150)
RETRY_COOLDOWN_SECONDS = _env_int("ADV_RETRY_COOLDOWN_SECONDS", 60)

# HTTP retry policy for market-data fetchers (exponential backoff, capped).
# TD gets more attempts than yfinance: TD is the primary exact-data provider,
# yfinance is already the fallback and does its own internal retries.
TD_MAX_RETRIES     = _env_int("ADV_TD_MAX_RETRIES", 3)
YF_MAX_RETRIES     = _env_int("ADV_YF_MAX_RETRIES", 2)
RETRY_BASE_SECONDS = _env_float("ADV_RETRY_BASE_SECONDS", 2.0)
RETRY_CAP_SECONDS  = _env_float("ADV_RETRY_CAP_SECONDS", 10.0)

# Staleness horizon per interval — a last bar OLDER than this is flagged as
# stale. Values are ~4x the bar length (1h=4h, 4h=16h, 1d=4d, 5m=20m):
# generous enough for data-delivery lag and holiday windows, tight enough to
# surface a real provider outage so a signal is never silently built on
# long-dead bars.
STALE_AFTER_SECONDS = {"5m": 1200, "1h": 14400, "4h": 57600, "1d": 345600}

# ── LLM providers (providers.py) ──────────────────────────────────────────────
# Total budget for the ENTIRE provider chain. A single healthy call is 5-15s,
# so 60s allows one provider a full attempt plus a retry of a second, but
# bounds worst-case cascading failure (5 providers x long timeouts) to a
# meaningful error instead of an open-ended wait.
TOTAL_TIMEOUT_SECONDS = _env_float("ADV_LLM_TOTAL_TIMEOUT", 60)
# Per-provider request timeout. Must stay well under the total budget.
PER_PROVIDER_TIMEOUT_SECONDS = _env_float("ADV_LLM_PER_PROVIDER_TIMEOUT", 20)
# Cap on the wait before a rate-limit retry within a single provider.
RATE_LIMIT_WAIT_CAP_SECONDS = _env_float("ADV_LLM_RATE_LIMIT_WAIT_CAP", 10)

# Circuit breaker: after this many consecutive recoverable failures a provider
# is tripped OPEN (skipped in rotation) for the cooldown, then allowed one
# trial attempt. A half-open success closes the circuit; a failure re-opens it.
# Permanent failures (bad key / bad request) never trip the breaker — they
# raise immediately so the real config problem stays visible.
CIRCUIT_BREAKER_THRESHOLD        = _env_int("ADV_CIRCUIT_THRESHOLD", 3)
CIRCUIT_BREAKER_COOLDOWN_SECONDS = _env_float("ADV_CIRCUIT_COOLDOWN_SECONDS", 300)

# ── Request guards (request_guard.py / dashboard adv routes) ─────────────────
# In-memory per-process throttle + coalescer in front of the expensive
# Advanced Analyzing endpoints (each analysis is one or more LLM calls).
# Env-overridable, Railway style, so a deploy under load can relax them
# without a code change. Defaults: 12 analyses per 60s per client IP, and
# identical in-flight requests reuse each other's result for 75s.
RATE_LIMIT_MAX_REQUESTS   = _env_int("ADV_RATE_LIMIT_MAX", 12)
RATE_LIMIT_WINDOW_SECONDS = _env_int("ADV_RATE_LIMIT_WINDOW", 60)
# A completed analysis result is reused for a duplicate key within this window;
# a duplicate of an IN-FLIGHT analysis waits up to DEDUPE_WAIT_SECONDS for the
# runner's result before falling back to running the analysis itself.
DEDUPE_WINDOW_SECONDS = _env_float("ADV_DEDUPE_WINDOW", 75)
DEDUPE_WAIT_SECONDS   = _env_float("ADV_DEDUPE_WAIT", 45)
