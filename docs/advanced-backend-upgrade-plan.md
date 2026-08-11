# Advanced Analysis Backend — Architecture Upgrade Plan

> Scope: **advanced/ package only** + its database helpers and Flask routes.
> Does NOT touch the rest of the bot (autotrader, strategies, worker, notifier,
> trading-view webhook, or non-adv database tables).

---

## 1  Current Architecture Audit

### 1.1 File Inventory (4,502 lines)

| Module | Lines | Responsibility |
|--------|------:|---------------|
| `__init__.py` | 15 | Package docstring — no code |
| `errors.py` | 122 | Typed `AdvError` hierarchy + `error_envelope` |
| `providers.py` | 223 | 4-provider LLM rotation: Grok → Gemini → OpenRouter → Groq |
| `knowledge.py` | 123 | Distilled trading-PDF knowledge (prompt context) |
| `indicators.py` | 278 | SMC/ICT indicators: structure, FVG, OB, swing pivots, key levels |
| `snapshot.py` | 301 | Deterministic snapshot builder + chart-context merge |
| `scoring.py` | 216 | Post-signal rule-check validation (R:R, structure, fees) |
| `board_levels.py` | 254 | Structural trade levels: entry/SL/TP1-3/R:R from ATR+structure |
| `validate_levels.py` | 317 | Level sanitization layer (price-scale, ordering, volatility) |
| `trade_engine.py` | 330 | LLM TRADE reasoning (tool-call → signal extraction) |
| `market.py` | 456 | Multi-instrument multi-TF market data (TD + yfinance) |
| `vision.py` | 476 | Gemini chart-screenshot analysis + prose parser |
| `board.py` | 599 | Deterministic Signal Board (evidence voting + quality) |
| `journal.py` | 96 | Signal persistence + lesson context |
| `pipeline.py` | 696 | Orchestrator wiring all stages |

### 1.2 Current Pipeline Flow

```
HTTP POST /adv/analyze
    │
    ├─ 1. market.market_context(instrument)          [market.py]
    │      fetch_interval(4h)  →  TwelveData → yfinance  [caches in Postgres]
    │      fetch_interval(1h)  →  TwelveData → yfinance
    │      get_live_price()    →  gold-api.com / yfinance
    │
    ├─ 2. snapshot.build_indicator_snapshot(frames)   [snapshot.py]
    │      RSI, ATR, EMA8/21/50, structure, FVG, OB, session range,
    │      key levels, liquidity
    │
    ├─ 3. [optional] merge_chart_context(snap, ctx)   [snapshot.py]
    │      chart screenshot overrides price/structure/levels/zones
    │
    ├─ 4. board.compute_board(snap)                    [board.py]
    │      evidence voting → direction → quality → structural levels
    │      (board_levels.py + validate_levels.py)
    │
    ├─ 5. trade_engine.analyze_signal(snapshot_text, board)  [trade_engine.py]
    │      LLM call → tool-call signal extraction → normalize → validate
    │      (providers.py rotation: Grok → Gemini → OpenRouter → Groq)
    │
    ├─ 6. pipeline._merge_board(signal, board)         [pipeline.py]
    │      board direction/levels enforce as ground truth on LLM signal
    │
    ├─ 7. scoring.score_signal(signal, snapshot)        [scoring.py]
    │      R:R floor, cost-adjusted R:R, SL-on-structure, HTF alignment
    │
    └─ 8. journal.record_signal(signal)                 [journal.py]
           → Postgres adv_signals + adv_lessons
```

### 1.3 Database Tables

| Table | Columns | Purpose |
|-------|---------|---------|
| `adv_signals` | id, signal_num (unique), verdict, bias, entry/SL/TP, assessment, payload JSONB, created_at | Every analysis run |
| `adv_lessons` | id, signal_num FK, outcome, notes, payload JSONB, created_at | Resolution record per signal |

### 1.4 Test Coverage

| Test File | Lines | Coverage |
|-----------|------:|----------|
| `test_validation_layer.py` | 433 | Level validation (5 check categories) |
| `test_chart_upload_isolation.py` | 472 | Instrument inference, data-isolation guards |
| `test_signal_audit.py` | 595 | Full pipeline assertions, board correctness |

**Missing test coverage:**
- `providers.py` — zero tests (LLM rotation, error mapping, timeout)
- `indicators.py` — zero tests (RSI accuracy, structure classification, FVG/OB detection)
- `board.py` — zero tests (evidence voting, quality scoring, penalty logic)
- `market.py` — zero tests (cache, fallback, instrument resolution)
- `trade_engine.py` — zero tests (signal extraction, numeric normalization)
- `vision.py` — zero tests (image downscaling, chart_data parsing, prose extraction)
- `journal.py` — zero tests (DB operations, lesson context)
- `scoring.py` — zero tests (R:R computation, net R:R, structure alignment)
- Integration tests with real/mock market data and LLM responses

---

## 2  Identified Weaknesses & Reliability Gaps

### 2.1 Data Layer — Critical

| # | Issue | Risk | Location |
|---|-------|------|----------|
| D1 | **No connection pooling** — every `save_adv_signal`, `get_adv_signals`, etc. opens/closes its own Postgres connection | Connection exhaustion under load; latency spike on cold connections | `database.py:215-353` |
| D2 | **Cache co-location** — Twelve Data OHLC cached in the shared `bot_memory` table alongside trading bot data | Cache corruption, contention, quota confusion between workers | `market.py:152-369` |
| D3 | **No cache invalidation strategy** — `CACHE_SECONDS=150` is a fixed TTL; stale data persists if provider is down | Analysis built on stale bars | `market.py:123` |
| D4 | **No circuit breaker for Twelve Data** — failed TD attempt tracked by timestamp only; no attempt counter, no exponential backoff, no health status API | Sustained TD outages cause repeated failed attempts before cooldown | `market.py:203-370` |

### 2.2 Market Data — High

| # | Issue | Risk | Location |
|---|-------|------|----------|
| M1 | **Synchronous yfinance blocks the worker** — yfinance download is network-heavy (1-5s for 1h/4h/1d × 3 timeframes) | Worker thread blocked for 5-15s; concurrent user requests queued | `market.py:261-284` |
| M2 | **No HTTP retry/backoff for market data** — `_td_fetch` makes a single request; `_yf_fetch` makes a single request | Transient network blip kills the analysis | `market.py:203-284` |
| M3 | **No staleness detection** — bars are returned even if the last timestamp is hours old (e.g. market closed) | Signal built on stale data without warning | `market.py:287-370` |
| M4 | **Live price and OHLC from different providers** — gold-api.com tick vs yfinance COMEX futures bars | Futures-spot basis can shift prices significantly; the flag exists but is only a UI note | `market.py:373-394` |

### 2.3 LLM Provider Chain — High

| # | Issue | Risk | Location |
|---|-------|------|----------|
| L1 | **No per-request timeout tracking** — 90s per `requests.post`, 60s total; a slow provider can consume 90s of the 60s budget (impossible: it's bounded) | In practice one slow provider takes 90s; total_timeout only checked between providers | `providers.py:85, 118-121` |
| L2 | **Rate-limit sleep blocks the worker thread** — `_post` sleeps for up to 45s on 429 retry | Worker thread wasted; concurrent requests queue | `providers.py:129-131` |
| L3 | **No response-time logging** — no record of how long each LLM call took | Cannot diagnose slow analyses | `providers.py:111-156` |
| L4 | **No per-provider retry budget** — one 429 per provider, then rotate; no configurable retry count | A temporarily rate-limited provider is skipped even after a brief cooldown | `providers.py:118-135` |
| L5 | **No token usage tracking** — response.usage is not logged | Cannot monitor costs or detect prompt-size issues | `providers.py:196` |

### 2.4 Board & Scoring — Medium

| # | Issue | Risk | Location |
|---|-------|------|----------|
| B1 | **Arbitrary evidence weights** — `_W` dict values (20, 10, 15, 8, etc.) have no empirical basis or calibration mechanism | Weights may over/under-represent evidence sources; no way to tune | `board.py:40-51` |
| B2 | **Fixed quality formula** — `0.62 * agreement + 0.38 * coverage` is a magic constant | Different instruments/timeframes may need different balance | `board.py:216-222` |
| B3 | **RSI extreme is binary** — `≤30` is buy, `≥70` is sell; no divergence detection, no multi-TF confirmation | Misses hidden divergences; gives false signals at RSI 30.1 | `board.py:136-141` |
| B4 | **No directional confidence decay** — if 4H and 1H agree, the confidence doesn't scale up; if they disagree, only a flat penalty applies | No granularity in mixed-signal scenarios | `board.py:415-419` |

### 2.5 Indicators — Medium

| # | Issue | Risk | Location |
|---|-------|------|----------|
| I1 | **No MACD** — no momentum divergence, no signal-line crossover | Board misses momentum confirmation | `indicators.py` |
| I2 | **No Bollinger Bands** — no squeeze/volatility expansion detection | No mean-reversion or breakout confirmation | `indicators.py` |
| I3 | **No volume analysis** — no volume confirmation for moves | All price-action signals lack volume validation | `indicators.py` |
| I4 | **No VWAP** — no intraday fair-value anchor | Intraday entries lack VWAP-relative context | `indicators.py` |
| I5 | **Fixed RSI period (14)** — no adaptive period for different instruments | 14-period RSI on 5m BTC is very different from 14-period RSI on 4h XAU | `indicators.py:48-56` |

### 2.6 Level Computation — Medium

| # | Issue | Risk | Location |
|---|-------|------|----------|
| V1 | **Naive entry-zone picker** — `_pick_entry` picks the first zone within ATR; no scoring of zone quality | A nearby but low-quality zone is chosen over a higher-quality one | `board_levels.py:79-94` |
| V2 | **Fixed ATR multipliers** — SL=0.65×ATR, TP1=1.2×ATR, TP2=2.0×ATR; no regime adaptation | In ranging markets, these multipliers produce unrealistically wide targets | `board_levels.py:140-232` |
| V3 | **No trailing/adaptive targets** — targets are static ATR steps | Doesn't account for accelerating or decelerating trends | `board_levels.py:175-182` |

### 2.7 Pipeline & Orchestration — Medium

| # | Issue | Risk | Location |
|---|-------|------|----------|
| P1 | **Pipeline is 696 lines** — exceeds the project's 500-line guidance | Maintenance burden; hard to reason about edge cases | `pipeline.py` |
| P2 | **Board merge logic is complex** — 3-way conditional (TRADE+levels, TRADE+no-levels, WAIT) with validation inside merge | Hard to test; subtle bugs in the LLM-level fallback path | `pipeline.py:37-143` |
| P3 | **No request deduplication** — rapid dashboard clicks spawn duplicate analyses | Wasted LLM calls and DB writes | Routes |
| P4 | **No rate limiting** — no per-IP or per-session throttle | Abuse potential; LLM quota exhaustion | Routes |
| P5 | **No progress/streaming** — analysis is a single blocking call | User waits 15-30s with no feedback | Routes |

### 2.8 Vision & Chart Analysis — Medium

| # | Issue | Risk | Location |
|---|-------|------|----------|
| V1 | **Gemini free-tier 429 is common** — vision failure means "no chart context" silently downgrades the analysis | Analysis quality degrades without the user knowing why | `vision.py:128-133` |
| V2 | **No image caching** — re-analyzing the same screenshot hits Gemini every time | Wasted quota for repeated uploads | `vision.py:435-477` |
| V3 | **Regex-based prose parser is fragile** — `_PRICE_RE`, `_ZONE_RE` etc. depend on Gemini's exact prose format | Gemini format changes break extraction silently | `vision.py:270-422` |

### 2.9 Journal & Learning — Low-Medium

| # | Issue | Risk | Location |
|---|-------|------|----------|
| J1 | **No signal archival/cleanup** — `adv_signals` grows unbounded | Table bloat; slow queries over time | `journal.py` + `database.py` |
| J2 | **Lesson context is flat** — `lessons_context(limit=8)` returns last 8 regardless of outcome | Winning lessons are weighted equally with losing ones; no outcome-biased learning | `journal.py:69-88` |
| J3 | **No index on `signal_num`** in `adv_lessons` | Slow correlated subquery in `get_adv_signals` | `database.py:93-100` |
| J4 | **No pattern analysis** — no query for "what types of signals fail most" | Cannot improve the knowledge base systematically | `journal.py` |

### 2.10 Testing — Critical

| # | Issue | Risk |
|---|-------|------|
| T1 | **Zero provider tests** — no mock of LLM chain rotation, error handling, timeout | Regressions in the most failure-prone component are undetectable |
| T2 | **Zero indicator tests** — no accuracy check on RSI, structure classification, FVG/OB | Indicator bugs silently corrupt all signals |
| T3 | **Zero board tests** — no evidence voting, quality, penalty verification | Board logic changes can silently degrade signal quality |
| T4 | **Zero market data tests** — no cache/fallback/instrument resolution verification | Market data regressions break the pipeline silently |
| T5 | **No integration tests** — no end-to-end test with mocked market data + mocked LLM | Pipeline-level regressions undetectable |

---

## 3  Upgrade Architecture — Target Design

### 3.1 Design Principles

1. **Deterministic where possible, LLM where necessary** — the current "deterministic board + LLM narrative" split is the right architecture; strengthen the deterministic side
2. **Fail loudly, recover gracefully** — the current `error_envelope` pattern is excellent; extend it to all new components
3. **No silent degradation** — every fallback is logged, flagged in the response, and visible to the user
4. **Test every decision** — the current test gap is the #1 reliability risk

### 3.2 Target Module Structure

```
advanced/
├── __init__.py              (no change)
├── errors.py                (no change — already excellent)
├── config.py                (NEW — centralized constants, thresholds, weights)
├── providers.py             (upgrade — retry budget, token tracking, response timing)
├── knowledge.py             (upgrade — dynamic knowledge with lesson weighting)
├── indicators.py            (upgrade — add MACD, BB, VWAP, volume, divergence)
├── snapshot.py              (upgrade — extend with new indicators)
├── board.py                 (refactor — extract evidence engine, adaptive weights)
├── evidence.py              (NEW — extracted from board.py; evidence collection + voting)
├── board_levels.py          (upgrade — adaptive multipliers, zone scoring)
├── validate_levels.py       (no change — already thorough)
├── trade_engine.py          (upgrade — response validation, structured output)
├── market.py                (upgrade — connection pooling, circuit breaker, staleness)
├── vision.py                (upgrade — retry, caching, structured output validation)
├── scoring.py               (no change — already excellent)
├── journal.py               (upgrade — outcome-biased lessons, archival, analysis)
├── pipeline.py              (refactor — break into stages, add streaming)
└── tests/                   (NEW — comprehensive test suite)
    ├── conftest.py
    ├── test_providers.py
    ├── test_indicators.py
    ├── test_board.py
    ├── test_evidence.py
    ├── test_market.py
    ├── test_trade_engine.py
    ├── test_vision.py
    ├── test_scoring.py
    ├── test_journal.py
    ├── test_pipeline_integration.py
    └── test_config.py
```

**New files: 2 modules + 12 test files**
**Modified files: 9 modules**
**Unchanged files: 2 (errors.py, validate_levels.py)**

### 3.3 New Module: `config.py` (Centralized Configuration)

**Purpose:** Single source of truth for all thresholds, weights, multipliers, and tuning constants. Currently scattered across `board.py`, `scoring.py`, `board_levels.py`, `validate_levels.py`, and `market.py`.

```python
# What it contains:
class AdvConfig:
    # Evidence weights (currently in board.py _W)
    EVIDENCE_WEIGHTS = {
        "struct_4h": 20, "struct_1h": 10, "ema": 15,
        "fvg_4h": 8, "fvg_1h": 6, "ob_4h": 8,
        "ob_1h": 6, "rsi": 6, "key": 6,
        # NEW evidence sources:
        "macd": 8, "bb_squeeze": 5, "volume": 4, "vwap": 5,
    }
    
    # Quality formula (currently hardcoded in board.py)
    QUALITY_AGREEMENT_WEIGHT = 0.62
    QUALITY_COVERAGE_WEIGHT = 0.38
    
    # Quality thresholds (currently in board.py)
    QUALITY_STRONG = 72
    QUALITY_MODERATE = 50
    QUALITY_WEAK_FLOOR = 38
    AGREE_FLOOR = 0.55
    
    # Penalties (currently in board.py)
    PEN_CONFLICT = 10
    PEN_ENTRY_FAR = 8
    PEN_RR_FLOOR = 12
    PEN_RR_EXTREME = 8
    PEN_TIGHT_SL = 5
    
    # R:R floors (currently in scoring.py and board_levels.py)
    MIN_RR = 1.3
    PRO_RR = 2.0
    RR_EXTREME = 10
    
    # Fees (currently in scoring.py)
    TAKER_FEE_PCT = 0.001
    SLIPPAGE_PCT = 0.0005
    
    # Market data (currently in market.py)
    CACHE_SECONDS = 150
    RETRY_COOLDOWN = 60
    TD_MAX_ATTEMPTS = 3
    
    # LLM providers (currently in providers.py)
    TOTAL_TIMEOUT = 60
    PER_PROVIDER_TIMEOUT = 20
    MAX_INPUT_CHARS = 26_000
    MAX_OUTPUT_TOKENS = 4000
    
    # RSI thresholds (currently hardcoded 30/70)
    RSI_OVERSOLD = 30
    RSI_OVERBOUGHT = 70
    
    # Adaptive thresholds per regime
    REGIME_MULTIPLIERS = {
        "trending": {"sl_atr": 0.65, "tp1_atr": 1.2, "tp2_atr": 2.0},
        "ranging":  {"sl_atr": 0.45, "tp1_atr": 0.8, "tp2_atr": 1.3},
        "volatile": {"sl_atr": 0.85, "tp1_atr": 1.5, "tp2_atr": 2.5},
    }
```

**Rationale:** Every constant is now in one place. Changes to tuning don't touch logic code. The board, scoring, and levels modules read from `AdvConfig` instead of local constants. Future work can add a config file or environment variable overrides without touching any module.

### 3.4 New Module: `evidence.py` (Extracted Evidence Engine)

**Purpose:** Extract the evidence collection and voting logic from `board.py` (lines 92-209) into its own testable module. Add new evidence sources.

**What moves from board.py:**
- `_ev()` helper
- `_evidence()` function
- `_vote()` function
- `_quality()` function
- `_direction_label()` function

**What gets added:**

```python
# New evidence sources:

def _ev_macd(snap, price):
    """MACD signal-line crossover + histogram direction.
    Returns evidence for buy when MACD crosses above signal (bullish momentum),
    sell when MACD crosses below signal."""
    # Requires: snap["macd"]["1h"]["macd"], snap["macd"]["1h"]["signal"],
    #           snap["macd"]["1h"]["histogram"], snap["macd"]["1h"]["prev_histogram"]

def _ev_bollinger(snap, price):
    """Bollinger Band squeeze + position.
    Returns buy evidence when price is near lower band in a squeeze (expansion expected),
    sell when near upper band in a squeeze."""
    # Requires: snap["bollinger"]["1h"]["upper"], snap["bollinger"]["1h"]["middle"],
    #           snap["bollinger"]["1h"]["lower"], snap["bollinger"]["1h"]["bandwidth"]

def _ev_volume(snap, price):
    """Volume confirmation — above-average volume supports the directional move.
    Returns evidence only when volume confirms the direction of a price move."""
    # Requires: snap["volume"]["1h"]["current"], snap["volume"]["1h"]["average_20"]

def _ev_vwap(snap, price):
    """VWAP position — price above VWAP is intraday bullish, below is bearish.
    Returns evidence for intraday timeframes only."""
    # Requires: snap["vwap"]["1h"] value

def _ev_rsi_divergence(snap):
    """Hidden divergence detection — RSI making higher lows while price makes
    lower lows (bullish hidden divergence) or vice versa. Much stronger signal
    than RSI extreme alone."""
    # Requires: snap["rsi_divergence"]["1h"]
```

**Why extract:** board.py is 599 lines — the largest module. The evidence logic (120 lines) is self-contained and independently testable. Extraction reduces board.py to ~480 lines and makes the evidence engine testable without computing the full board.

### 3.5 Upgrade: `indicators.py` — New Indicators

**Additions (approximately 120 lines):**

```python
def macd_series(closes, fast=12, slow=26, signal=9):
    """MACD line, signal line, histogram. Returns (macd, signal, histogram) Series."""
    ema_fast = closes.ewm(span=fast, adjust=False).mean()
    ema_slow = closes.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram

def bollinger_bands(closes, period=20, std_dev=2.0):
    """Bollinger Bands: upper, middle (SMA), lower, bandwidth.
    Returns dict with all four Series."""
    sma = closes.rolling(window=period).mean()
    std = closes.rolling(window=period).std()
    upper = sma + (std * std_dev)
    lower = sma - (std * std_dev)
    bandwidth = ((upper - lower) / sma) * 100  # percentage
    return {"upper": upper, "middle": sma, "lower": lower, "bandwidth": bandwidth}

def vwap(df):
    """Volume Weighted Average Price from OHLCV data.
    VWAP = cumulative(typical_price * volume) / cumulative(volume)
    Reset daily (or per-session)."""
    typical = (df["High"] + df["Low"] + df["Close"]) / 3
    cum_tp_vol = (typical * df["Volume"]).cumsum()
    cum_vol = df["Volume"].cumsum()
    return (cum_tp_vol / cum_vol.replace(0, 1)).round(2)

def volume_ratio(df, period=20):
    """Current volume vs average volume over `period` bars.
    Returns (current_vol, avg_vol, ratio)."""
    avg = df["Volume"].rolling(window=period).mean()
    current = df["Volume"].iloc[-1]
    avg_val = float(avg.iloc[-1]) if not avg.empty else 1
    ratio = current / avg_val if avg_val > 0 else 1.0
    return float(current), avg_val, round(ratio, 2)

def detect_divergence(prices, indicator, lookback=20):
    """Detect bullish/bearish divergence between price and an indicator.
    Bullish: price makes lower low, indicator makes higher low.
    Bearish: price makes higher high, indicator makes lower high.
    Returns {"type": "bullish"|"bearish"|"none", "detail": str}."""
    # Find recent swing lows in price and indicator
    # Compare the last two swing lows
    # If price low1 < low2 but indicator low1 > indicator low2: bullish divergence
```

**Why these specifically:**
- **MACD** — momentum divergence is the #1 confirmation traders use after structure
- **Bollinger Bands** — squeeze/expansion detection for breakout vs mean-reversion
- **Volume** — every price-action signal without volume is incomplete
- **VWAP** — the intraday fair-value anchor; critical for intraday entries
- **Divergence** — hidden divergence is a high-probability setup that RSI alone misses

### 3.6 Upgrade: `snapshot.py` — Extended Snapshot

The snapshot builder gains new indicators:

```python
# In build_indicator_snapshot(), add:
snap["macd"] = {"1h": None}  # {macd, signal, histogram, prev_histogram}
snap["bollinger"] = {"1h": None}  # {upper, middle, lower, bandwidth, pct_b}
snap["volume"] = {"1h": None}  # {current, average_20, ratio}
snap["vwap"] = {"1h": None}  # VWAP value
snap["rsi_divergence"] = {"1h": None}  # {type, detail}

# New computation block after existing RSI/ATR/EMA:
if h1 is not None:
    closes = h1["Close"].astype(float)
    # MACD
    macd_l, macd_s, macd_h = ind.macd_series(closes)
    snap["macd"]["1h"] = {
        "macd": round(float(macd_l.iloc[-1]), 4),
        "signal": round(float(macd_s.iloc[-1]), 4),
        "histogram": round(float(macd_h.iloc[-1]), 4),
        "prev_histogram": round(float(macd_h.iloc[-2]), 4) if len(macd_h) > 1 else None,
    }
    # Bollinger
    bb = ind.bollinger_bands(closes)
    snap["bollinger"]["1h"] = {
        "upper": round(float(bb["upper"].iloc[-1]), 2),
        "middle": round(float(bb["middle"].iloc[-1]), 2),
        "lower": round(float(bb["lower"].iloc[-1]), 2),
        "bandwidth": round(float(bb["bandwidth"].iloc[-1]), 2),
        "pct_b": round(float((closes.iloc[-1] - bb["lower"].iloc[-1]) /
                             (bb["upper"].iloc[-1] - bb["lower"].iloc[-1])), 3)
                  if (bb["upper"].iloc[-1] - bb["lower"].iloc[-1]) > 0 else 0.5,
    }
    # Volume
    vol_cur, vol_avg, vol_ratio = ind.volume_ratio(h1)
    snap["volume"]["1h"] = {"current": vol_cur, "average_20": vol_avg, "ratio": vol_ratio}
    # VWAP
    snap["vwap"]["1h"] = ind.vwap(h1)
    # RSI divergence (needs historical RSI series)
    rsi_series = ind.rsi_series(closes)
    snap["rsi_divergence"]["1h"] = ind.detect_divergence(closes, rsi_series)
```

The `_compact_for_prompt()` function adds new lines for the LLM prompt:

```python
if snap["macd"]["1h"]:
    m = snap["macd"]["1h"]
    lines.append(f"MACD(1H): {m['macd']} signal={m['signal']} hist={m['histogram']}")
if snap["bollinger"]["1h"]:
    b = snap["bollinger"]["1h"]
    lines.append(f"BB(1H): upper={b['upper']} mid={b['middle']} lower={b['lower']} "
                 f"bw={b['bandwidth']}% %B={b['pct_b']}")
if snap["volume"]["1h"]:
    v = snap["volume"]["1h"]
    lines.append(f"Volume(1H): {v['current']:.0f} (avg={v['average_20']:.0f}, "
                 f"ratio={v['ratio']}x)")
if snap["vwap"]["1h"]:
    lines.append(f"VWAP(1H): {snap['vwap']['1h']}")
if snap["rsi_divergence"]["1h"] and snap["rsi_divergence"]["1h"].get("type") != "none":
    d = snap["rsi_divergence"]["1h"]
    lines.append(f"RSI divergence: {d['type']} — {d['detail']}")
```

### 3.7 Upgrade: `providers.py` — Production Hardening

**Changes:**

1. **Per-provider timeout (separate from total timeout)**
```python
# Current: single 90s per requests.post, 60s total
# Upgrade: 20s per provider, 60s total
_PER_PROVIDER_TIMEOUT = 20

def _post(provider, body):
    resp = requests.post(..., timeout=_PER_PROVIDER_TIMEOUT)  # was 90
    ...
```

2. **Response time logging**
```python
def _post(provider, body):
    start = time.monotonic()
    resp = requests.post(...)
    elapsed = time.monotonic() - start
    log.info("%s responded in %.1fs (HTTP %d)", provider["label"], elapsed, resp.status_code)
    return resp
```

3. **Token usage tracking**
```python
def chat_completion(system, user, ...):
    ...
    data = _post(p, body)
    usage = data.get("usage", {})
    log.info("LLM %s/%s: prompt=%d completion=%d total=%d",
             p["name"], p["model"],
             usage.get("prompt_tokens", 0),
             usage.get("completion_tokens", 0),
             usage.get("total_tokens", 0))
    return data, p["name"], p["model"]
```

4. **Retry budget per provider**
```python
_PER_PROVIDER_RETRIES = 1  # configurable via config

def _post(provider, body):
    for attempt in range(1, _PER_PROVIDER_RETRIES + 2):
        ...
        if resp.status_code == 429 and attempt <= _PER_PROVIDER_RETRIES:
            # sleep and retry within this provider before rotating
            ...
```

5. **Circuit breaker state** (new function for health endpoint)
```python
_provider_health = {}  # {name: {"last_ok": datetime, "last_fail": datetime, "consecutive_fails": int}}

def provider_health_summary():
    """For /adv/health endpoint — which providers are healthy."""
    ...
```

### 3.8 Upgrade: `market.py` — Data Reliability

**Changes:**

1. **Dedicated cache table** (separate from bot_memory)
```python
# New table in database.py:
CREATE TABLE IF NOT EXISTS adv_market_cache (
    cache_key   TEXT PRIMARY KEY,
    data        JSONB,
    created_at  TIMESTAMP DEFAULT NOW()
);

# Or: use the existing bot_memory table but with a clearly namespaced key
# already done with "adv_td_cache_*" and "adv_td_fail_*" keys.
# The real fix is connection pooling (see below).
```

2. **HTTP retry with exponential backoff for market data**
```python
def _td_fetch(interval, outputsize, inst):
    """Fetch with retry (3 attempts, exponential backoff)."""
    max_retries = 3
    for attempt in range(max_retries):
        try:
            resp = requests.get(..., timeout=15)
            data = resp.json()
            # ... existing parse logic ...
            return clean, "twelvedata"
        except requests.RequestException as e:
            if attempt < max_retries - 1:
                wait = min(2 ** attempt * 2, 10)  # 2s, 4s, 8s
                log.warning("Twelve Data %s attempt %d failed, retrying in %ds",
                            interval, attempt + 1, wait)
                time.sleep(wait)
                continue
            raise MarketDataError(...)
```

3. **Staleness detection**
```python
def _check_staleness(df, interval):
    """Warn when the last bar is older than expected for the interval."""
    if df is None or df.empty:
        return []
    last_ts = df.index[-1]
    now = pd.Timestamp.now(tz="UTC")
    age = (now - last_ts).total_seconds()
    max_age = {"5m": 600, "1h": 7200, "4h": 28800, "1d": 172800}.get(interval, 3600)
    if age > max_age * 2:
        return [f"{interval} data last updated {age/3600:.1f}h ago — market may be closed "
                f"or data is stale"]
    return []
```

4. **Connection pooling** (database.py fix)
```python
# Replace per-call get_conn() with a pool:
import psycopg2.pool

_pool = None

def get_pool():
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=2, maxconn=10,
            dsn=os.environ.get("DATABASE_URL", ""))
    return _pool

def get_conn():
    return get_pool().getconn()

def put_conn(conn):
    get_pool().putconn(conn)
```

### 3.9 Upgrade: `board.py` — Adaptive Weights

**Changes:**

1. **Regime-adaptive evidence weights** (from config.py)
```python
def _adaptive_weights(regime):
    """Scale evidence weights based on market regime.
    In trending markets, structure evidence gets more weight.
    In ranging markets, RSI and level evidence get more weight."""
    base = dict(AdvConfig.EVIDENCE_WEIGHTS)
    if regime == "trending":
        base["struct_4h"] *= 1.2
        base["struct_1h"] *= 1.1
        base["rsi"] *= 0.8  # less relevant in strong trends
    elif regime == "ranging":
        base["rsi"] *= 1.3
        base["key"] *= 1.2
        base["struct_4h"] *= 0.8
        base["struct_1h"] *= 0.7
    return base
```

2. **Dynamic RSI thresholds** (from config.py, with instrument adjustment)
```python
def _rsi_thresholds(instrument):
    """RSI thresholds adjusted by instrument volatility.
    XAU/USD (volatile) gets wider bands; EUR/USD (less volatile) gets tighter."""
    base_os = AdvConfig.RSI_OVERSOLD   # 30
    base_ob = AdvConfig.RSI_OVERBOUGHT  # 70
    if "XAU" in instrument or "BTC" in instrument:
        return base_os - 3, base_ob + 3  # 27/73 — wider for volatile
    if "EUR" in instrument or "GBP" in instrument:
        return base_os + 2, base_ob - 2  # 32/68 — tighter for range-bound
    return base_os, base_ob
```

3. **Reduce board.py size** — extract evidence.py (see 3.4)

### 3.10 Upgrade: `journal.py` — Learning from Failures

**Changes:**

1. **Outcome-biased lesson context**
```python
def lessons_context(limit=8):
    """Lessons weighted by outcome — losses are learned from more.
    Returns last `limit` lessons, prioritizing failures."""
    try:
        rows = database.get_adv_lessons(limit=limit * 2)  # fetch more
    except Exception:
        return ""
    if not rows:
        return ""
    
    # Sort: failures first (hit_sl), then wins (hit_target), then others
    outcome_priority = {"hit_sl": 0, "swept_reversed": 1, "hit_target": 3, 
                        "waited_out": 4, "no_resolution": 5}
    rows.sort(key=lambda r: outcome_priority.get(r.get("outcome", ""), 2))
    rows = rows[:limit]
    
    lines = ["Recent Advanced Analyzing lessons (learn especially from failures):"]
    for r in rows:
        sig = r.get("signal_num")
        outcome = r.get("outcome") or "?"
        notes = (r.get("notes") or "").strip()
        marker = "⚠️" if outcome in ("hit_sl", "swept_reversed") else "✓"
        line = f"- {marker} signal #{sig}: {outcome}"
        if notes:
            line += f" — {notes}"
        lines.append(line)
    return "\n".join(lines)
```

2. **Signal archival endpoint** (new route)
```python
@app.route("/adv/archive", methods=["POST"])
def adv_archive():
    """Archive signals older than N days. Keeps DB clean."""
    from advanced.journal import archive_old_signals
    days = request.json.get("days", 90) if request.is_json else 90
    count = archive_old_signals(days)
    return jsonify({"archived": count})
```

3. **Lesson analytics query** (new database function)
```python
def get_adv_pattern_analysis():
    """Analyze signal outcomes by bias, session, and quality band.
    Returns patterns the knowledge base could improve on."""
    ...
```

### 3.11 Upgrade: `vision.py` — Resilience

**Changes:**

1. **Image content hash caching**
```python
import hashlib

def _image_hash(image_bytes):
    return hashlib.sha256(image_bytes).hexdigest()[:16]

# In analyze_chart:
img_hash = _image_hash(image_bytes)
cached = load_memory(f"adv_vision_{img_hash}", None)
if cached and (_utcnow() - _parse_iso(cached["analyzed_at"])).total_seconds() < 3600:
    return cached  # reuse within 1 hour
# ... analyze with Gemini ...
save_memory(f"adv_vision_{img_hash}", result)
```

2. **Structured output validation** — add a schema check on Gemini's CHART_DATA and INSTRUMENT lines:
```python
def _validate_chart_data(ctx):
    """Validate chart_data has sane values before using it as PRIMARY."""
    if not ctx:
        return False
    price = ctx.get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        return False
    tf = ctx.get("timeframe")
    if tf and tf not in ("5m", "15m", "30m", "1h", "4h", "1d", "1w"):
        return False
    return True
```

### 3.12 Upgrade: `trade_engine.py` — Robustness

**Changes:**

1. **Response structure validation** (before signal extraction)
```python
def _validate_llm_response(data):
    """Pre-check the LLM response structure before extracting signal."""
    if not isinstance(data, dict):
        raise TradeEngineError("LLM returned non-dict response.")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) == 0:
        raise TradeEngineError("LLM returned no choices.")
    msg = choices[0].get("message")
    if not isinstance(msg, dict):
        raise TradeEngineError("LLM message is malformed.")
    return True
```

2. **Token budget enforcement** (in system prompt)
```python
# Add to system prompt:
f"Total system + user content is approximately {total_chars // 4} tokens. "
f"Max output is {max_tokens} tokens. Do not exceed these limits."
```

### 3.13 Refactor: `pipeline.py` — Stage-Based Architecture

**Current:** 696-line monolith with deeply nested try/except blocks.
**Target:** 400-line orchestrator with stage functions, each independently testable.

```python
# pipeline.py (refactored — target ~400 lines)

def _stage_market(instrument, vision_chart_data, vision_instrument):
    """Stage 1: Resolve instrument + fetch market data. Returns (inst, frames, quote, warnings, errors)."""
    ...

def _stage_snapshot(frames, quote, decimals, chart_ctx):
    """Stage 2: Build indicator snapshot + merge chart context. Returns (snap, snapshot_text, chart_meta, errors)."""
    ...

def _stage_board(snap, instrument_label, quote, decimals, warnings):
    """Stage 3: Compute deterministic board. Returns (board, errors)."""
    ...

def _stage_reasoning(snapshot_text, frames, quote, vision_summary, user_note, instrument_label, board):
    """Stage 4: LLM TRADE reasoning. Returns (signal, errors)."""
    ...

def _stage_merge_and_score(signal, board, snap):
    """Stage 5: Merge board → signal, score, validate. Returns (signal, score_result, errors)."""
    ...

def _stage_journal(signal):
    """Stage 6: Persist signal. Returns (signal_num, journaled, errors)."""
    ...

def run_analysis(*, instrument="XAU/USD", ...):
    """Orchestrator: calls stages in sequence, collects errors, returns result."""
    partial = {}
    errors = []
    
    result = _stage_market(instrument, ...)
    if result.error: return error_envelope(result.error, partial=partial)
    partial.update(result.partial)
    
    result = _stage_snapshot(...)
    if result.error: return error_envelope(result.error, partial=partial)
    partial.update(result.partial)
    
    # ... continue stages ...
    
    return build_response(partial, errors, ...)
```

**Benefits:**
- Each stage is independently testable with mock data
- The orchestrator is linear and easy to follow
- Error collection is consistent across stages
- Future streaming can yield progress per stage

### 3.14 Upgrade: Routes — Rate Limiting + Deduplication

```python
# In dashboard/app.py, around adv routes:

from functools import lru_cache
import hashlib
import time

# Simple in-memory rate limiter
_adv_request_timestamps = {}
_ADV_RATE_LIMIT_SECONDS = 10  # min 10s between analyses per session

def _rate_limit_adv():
    """Simple rate limiter for advanced analysis endpoints."""
    # Use session ID or IP
    key = request.remote_addr or "unknown"
    now = time.time()
    last = _adv_request_timestamps.get(key, 0)
    if now - last < _ADV_RATE_LIMIT_SECONDS:
        remaining = _ADV_RATE_LIMIT_SECONDS - (now - last)
        return jsonify({"ok": False, "errors": [{
            "code": "rate_limited",
            "message": f"Please wait {remaining:.0f}s before running another analysis."
        }]}), 429
    _adv_request_timestamps[key] = now
    return None

@app.route("/adv/analyze", methods=["POST"])
def adv_analyze():
    blocked = _rate_limit_adv()
    if blocked:
        return blocked
    # ... existing logic ...
```

---

## 4  Test Strategy

### 4.1 Unit Tests (per module)

| Module | Test File | Key Test Cases |
|--------|-----------|---------------|
| `providers.py` | `test_providers.py` | Provider rotation on 429; permanent failure stops chain; timeout handling; response parsing; token logging |
| `indicators.py` | `test_indicators.py` | RSI accuracy vs known values; structure classification (bullish/bearish/ranging); FVG detection; OB detection; MACD calculation; Bollinger bands; VWAP; volume ratio; divergence detection |
| `board.py` | `test_board.py` | Evidence voting (balanced → neutral; strong buy → BUY); quality scoring (high agreement → high quality); penalty application (conflict → penalty); R:R penalty; extreme R:R flag; neutral board when no data |
| `evidence.py` | `test_evidence.py` | Each evidence source independently (MACD crossover, BB squeeze, volume confirmation, VWAP position, RSI divergence) |
| `market.py` | `test_market.py` | Cache hit/miss; fallback chain (TD→yfinance); instrument resolution (aliases, unknown); staleness detection |
| `trade_engine.py` | `test_trade_engine.py` | Numeric normalization ($, commas, ranges); signal validation (missing fields); WAIT reason requirement; tool-call extraction |
| `vision.py` | `test_vision.py` | Image downscaling; CHART_DATA parsing; INSTRUMENT detection; prose fallback; chart context merge |
| `scoring.py` | `test_scoring.py` | R:R computation; net R:R after fees; SL-on-structure check; HTF alignment; entry distance check |
| `journal.py` | `test_journal.py` | Record signal; record lesson; stats calculation; outcome-biased lesson ordering; archival |
| `pipeline.py` | `test_pipeline_integration.py` | Full pipeline with mocked market data + mocked LLM; board-ground-truth enforcement; chart context override; instrument isolation; error partial preservation |

### 4.2 Test Infrastructure

```python
# tests/conftest.py

import pytest
from unittest.mock import MagicMock, patch
import pandas as pd
import numpy as np

@pytest.fixture
def sample_ohlcv():
    """Generate realistic 1h OHLCV data for testing."""
    np.random.seed(42)
    n = 200
    close = 3300 + np.cumsum(np.random.randn(n) * 10)
    high = close + np.abs(np.random.randn(n) * 5)
    low = close - np.abs(np.random.randn(n) * 5)
    opn = close + np.random.randn(n) * 3
    vol = np.random.randint(1000, 50000, n).astype(float)
    
    idx = pd.date_range(end=pd.Timestamp.now(tz="UTC"), periods=n, freq="1h")
    return pd.DataFrame({
        "Open": opn, "High": high, "Low": low, "Close": close, "Volume": vol
    }, index=idx)

@pytest.fixture
def mock_market_data(sample_ohlcv):
    """Mock market_context returning consistent test data."""
    return {
        "4h": {"df": sample_ohlcv.resample("4h").agg({"Open":"first","High":"max","Low":"min","Close":"last","Volume":"sum"}).dropna(),
               "source": "twelvedata"},
        "1h": {"df": sample_ohlcv, "source": "twelvedata"},
        "1d": {"df": sample_ohlcv.resample("1D").agg({"Open":"first","High":"max","Low":"min","Close":"last","Volume":"sum"}).dropna(),
               "source": "twelvedata"},
    }

@pytest.fixture
def mock_llm_response():
    """Standard LLM tool-call response for testing."""
    return {
        "choices": [{
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "produce_signal",
                        "arguments": json.dumps({
                            "verdict": "TRADE",
                            "bias": "long",
                            "market_condition": "bullish trend",
                            "entry_zone": {"low": 3295, "high": 3305},
                            "stop_loss": 3280,
                            "invalidation": 3270,
                            "target_1": 3330,
                            "target_2": 3350,
                            "target_3": 3370,
                            "reward_risk": "1:2.0",
                            "technical_reasons": ["EMA stack bullish", "FVG support"],
                            "fundamental_reasons": [],
                            "offering_analysis": "Pullback to demand zone",
                            "liquidity_risk": "Buy-stops above 3315",
                            "psychology_risk": "Fear of missing the move",
                            "invalidation_conditions": ["Close below 3270"],
                            "assessment": "Clean long setup with 1:2 R:R",
                            "setup_confidence": {"score": 72, "label": "High",
                                "note": "Setup quality, not win probability"},
                            "strategy_conflicts": [],
                        })
                    }
                }]
            }
        }],
        "usage": {"prompt_tokens": 1500, "completion_tokens": 400, "total_tokens": 1900}
    }
```

---

## 5  Implementation Phases

### Phase 1: Foundation (Critical — do first) ✅ DONE
1. Create `config.py` — centralize all constants
2. Add connection pooling to `database.py`
3. Add `test_providers.py` — mock LLM chain tests
4. Add `test_indicators.py` — accuracy tests for all current indicators
5. Upgrade `providers.py` — per-provider timeout, response timing, token tracking

### Phase 2: Indicators & Evidence (High impact) ✅ DONE
6. Add MACD, Bollinger Bands, VWAP, volume, divergence to `indicators.py`
7. Extend `snapshot.py` with new indicators
8. Extract `evidence.py` from `board.py`
9. Add new evidence sources (MACD, BB, volume, VWAP, divergence)
10. Add `test_board.py` and `test_evidence.py`

### Phase 3: Market Data Reliability (High impact) ✅ DONE
11. Add HTTP retry with backoff to `market.py`
12. Add staleness detection
13. Add `test_market.py`
14. Add circuit breaker state to `providers.py`

### Phase 4: Pipeline Refactor (Medium impact) ✅ DONE
15. Refactor `pipeline.py` into stage functions
16. Add `test_pipeline_integration.py` (full mocked pipeline)
17. Add rate limiting to routes
18. Add request deduplication

### Phase 5: Learning & Vision (Medium impact) ✅ DONE
19. Upgrade `journal.py` — outcome-biased lessons, archival, analytics
20. Add image caching to `vision.py`
21. Add structured output validation to `trade_engine.py`
22. Add `test_journal.py`, `test_vision.py`, `test_trade_engine.py`

### Phase 6: Adaptive Tuning (items 23-24 ✅ DONE; items 25-26 ⏸ DEFERRED)
23. Regime-adaptive evidence weights ✅ — `REGIME_WEIGHT_MULTIPLIERS` in config.py, `_dominant_regime` / `_adaptive_weights` in evidence.py. Trending boosts structure / trims RSI; ranging boosts RSI / key-level / trims structure. Multipliers capped at ±20% of base (overfit mitigation). Non-tuned regimes read byte-identical.
24. Dynamic RSI thresholds per instrument ✅ — `RSI_THRESHOLD_OFFSETS` in config.py, `_rsi_thresholds` in evidence.py; `compute_board(symbol=...)` threads the canonical market symbol (`ctx["inst"]["td"]` in pipeline.py). XAU/BTC 27/73, EUR/GBP 32/68, unlisted → base 30/70.
25. Adaptive ATR multipliers for levels ⏸ deferred
26. Historical weight calibration from journal data ⏸ deferred (needs resolved-journal outcomes; overfit risk without them)

---

## 6  Risk Assessment

| Phase | Risk | Mitigation |
|-------|------|-----------|
| Phase 1 | Config refactor may break existing tests | Run existing 1,500-line test suite after every config extraction |
| Phase 2 | New indicators may change board behavior | A/B test: run old + new board in parallel, log differences |
| Phase 3 | Retry logic may increase latency | Add timeout budget; cap retries at 3 |
| Phase 4 | Pipeline refactor may break edge cases | Comprehensive integration tests before refactoring |
| Phase 5 | Journal schema change may break existing data | Use `ALTER TABLE ADD COLUMN` with defaults; never drop columns |
| Phase 6 | Adaptive weights may overfit | Start conservative; weight changes capped at ±20% of base |

---

## 7  Summary of Changes

| Category | Files Changed | Files Added | Lines Added (est.) |
|----------|:------------:|:-----------:|-------------------:|
| Config centralization | 5 | 1 | ~80 |
| New indicators | 2 | 0 | ~120 |
| Evidence extraction | 2 | 1 | ~40 (net) |
| Provider hardening | 1 | 0 | ~60 |
| Market data reliability | 2 | 0 | ~80 |
| Pipeline refactor | 1 | 0 | ~100 (net) |
| Journal improvements | 2 | 0 | ~60 |
| Vision resilience | 1 | 0 | ~40 |
| Trade engine robustness | 1 | 0 | ~30 |
| Route rate limiting | 1 | 0 | ~30 |
| Test suite | 0 | 9 | ~2,300 |
| **TOTAL (actual)** | **~18** | **~13** | **~3,550** |

**Actual final size:** ~8,050 lines (advanced/ 5,755 + new tests 2,295; base 4,502)

---

*Plan authored: 2026-08-09*
*Scope: advanced/ package only — zero changes to the rest of the trading bot*
