# Advanced Analyzing — Implementation-Ready Blueprint

**Product:** Goldbot (the gold-trading web dashboard + autotrader product).
**Deployment context:** `happy-spontaneity` — a **Railway workspace** that hosts Goldbot. It is infrastructure only, not a separate product.
**Scope:** The **Advanced Analyzing** section *only*. No other Goldbot section, no autotrader behavior, no other panel.
**Status:** Partial implementation exists (commit `497cc17`). This blueprint is the single source of truth for the complete intended design; §14 flags what is already built vs. what must still be built.
**Reader:** A developer/agent implementing Advanced Analyzing end-to-end, without guessing.

---

## 1. Purpose

Advanced Analyzing is Goldbot's professional analysis-only engine. It reads live XAU/USD market data across multiple timeframes, computes a deterministic SMC/ICT indicator snapshot, optionally analyzes a user-uploaded chart screenshot (Gemini Vision), reasons over all of it with an LLM (Grok/xAI → OpenRouter → Groq) to produce **one professional, fully-attributed signal**, scores it deterministically ("Setup Confidence", never a win probability), journals every signal with a sequential number, and records resolved outcomes as lessons that feed back into future reasoning (self-learning).

**Hard non-goal:** Advanced Analyzing NEVER opens, closes, or sizes a position. It is advisory only.

---

## 2. System Context

```
┌────────────────────────────────────────────────────────────────┐
│  GOLDBOT (product)                                             │
│  github.com/goldbot837-ops/gold-trading-bot  ·  branch: main   │
│  local dir: ~/trading-bot                                      │
│                                                                │
│  Services (all in Railway workspace "happy-spontaneity"):      │
│   • web     — Flask dashboard  (dashboard/app.py)  ← ADV panel │
│   • worker  — gold_autotrader.py (SMC agent loop)  ← untouched │
│   • Postgres — shared bot DB  (bot_memory, adv_* tables)       │
└────────────────────────────────────────────────────────────────┘
        │ env vars (web service)
        ▼
┌────────────────────────────────────────────────────────────────┐
│  HAPPY SPONTANEITY (Railway workspace — hosting context only)  │
│  Project id 8528b222-8e9c-41e1-b500-675404860cc8               │
│  Production env id 13a21944-e3db-4245-9912-97929c757dd7        │
│  Deploy: `railway up --detach -y` (Railway↔GitHub is broken)   │
└────────────────────────────────────────────────────────────────┘
```

- **Goldbot = product.** All naming/UI/behavior below belongs to Goldbot.
- **Happy Spontaneity = workspace.** Only referenced for where services run and where env vars live.

### Environment variables (web service, Advanced Analyzing subset)

| Env var | Owner | Purpose | Required |
|---|---|---|---|
| `XAI_API_KEY` | advanced.providers | Direct Grok/xAI (primary reasoning) | No (falls through) |
| `OPENROUTER_API_KEY` | advanced.providers | OpenRouter fallback (`x-ai/grok-4.5`) | No (currently set) |
| `GROQ_API_KEY` | advanced.providers | Groq final tier (`llama-3.3-70b-versatile`) | No |
| `GEMINI_API_KEY` | advanced.vision | Gemini Vision chart analysis | Only for chart upload |
| `TWELVE_DATA_API_KEY` | advanced.market | Exact XAU/USD spot bars | No (yfinance fallback) |
| `DASHBOARD_PASSWORD` | dashboard auth | Session login for all routes | Yes |
| `DATABASE_URL` | database.py | Postgres (adv_signals, adv_lessons, bot_memory) | Yes |
| Optional model overrides | providers/vision | `XAI_MODEL`, `OPENROUTER_MODEL`, `GROQ_MODEL`, `GEMINI_MODEL` | No |

Keys are read from the environment **at call time** — rotating a key in Railway + redeploy takes effect with zero code changes.

---

## 3. Architecture

Layered, thin-routes over a service package. **Frontend → thin Flask routes → `advanced/` pipeline → services → providers/DB.**

```
 index.html (adv panel)
   │  fetch()
   ▼
 dashboard/app.py  /adv/analyze  /adv/vision  /adv/history  /adv/resolve  /adv/health
   │ (auth-guarded; jsonify only — no logic)
   ▼
 advanced/pipeline.py  ─── orchestrator (stage order fixed)
   │
   ├─► advanced/market.py    ── multi-TF XAU/USD (Twelve Data → yfinance; gold-api live tick)
   ├─► advanced/indicators.py ── pure math: RSI/ATR/EMA/SMC (structure, FVG, OB, session, levels)
   ├─► advanced/snapshot.py   ── deterministic snapshot the LLM treats as ground truth
   ├─► advanced/vision.py     ── Gemini Vision chart screenshot (service-layer key isolation)
   ├─► advanced/knowledge.py  ── PDF-derived SMC/ICT/risk knowledge (prompt context + scoring rules)
   ├─► advanced/trade_engine.py ── LLM signal via providers; strict schema; validation
   ├─► advanced/providers.py  ── Grok→OpenRouter→Groq rotation (service-layer key isolation)
   ├─► advanced/scoring.py    ── deterministic rule checks + Setup Confidence
   └─► advanced/journal.py    ── persist signals; lessons → self-learning context
   └── database.py ── adv_signals / adv_lessons / bot_memory (shared Postgres)
```

**Stage order (fixed, per spec):**
`market data → indicator snapshot → [chart vision] → LLM TRADE reasoning → deterministic scoring → journaling`

**Failure contract:** every stage failure is a typed error (never `except: pass`, never silent). JSON responses always carry `errors[]`; any `partial` result produced before a failure is preserved and returned.

---

## 4. Feature Hierarchy

```
Advanced Analyzing
├─ 4.1 Analyze Controls
│   ├─ Chart screenshot upload (optional)          → Gemini Vision
│   ├─ RUN ADVANCED ANALYSIS button               → full pipeline
│   └─ Analyst note (optional free text)           → user_note
├─ 4.2 LLM Providers status card                   → /adv/health (✓/✗ + model, never keys)
├─ 4.3 Status zones (never hidden)
│   ├─ Errors (red)    ─ typed error boxes
│   ├─ Warnings (orange) ─ degraded-provider notices
│   └─ Chart Vision card (purple) ─ Gemini summary
├─ 4.4 Signal output (professional signal card)
│   ├─ Header: bias + verdict + 5-state sentiment + market-condition scores
│   ├─ Setup Confidence / Win-Rate box
│   ├─ Trade Levels (Entry / Invalidation / SL / TP1-3 / R:R)  [TRADE only]
│   ├─ WAIT reason block                                    [WAIT only]
│   ├─ Technical Reasons · Fundamental Reasons
│   ├─ Offering Analysis · Liquidity Risk · Psychology Risk
│   ├─ Invalidation Conditions · Strategy Conflicts · Assessment
│   └─ Provider / Model attribution line
├─ 4.5 History & Journals
│   ├─ Recent Signals table
│   ├─ Today Journal / This Week Journal / This Month Journal / Previous All Trades
│   ├─ Signal numbering (#N)
│   └─ Signal status buttons (resolution → lessons)
└─ 4.6 Self-learning feed (lessons → future prompts)
```

---

## 5. Service / API Integration Matrix

| Service | Internal module | Responsibility | Endpoint | Key env | Model | Failure behavior |
|---|---|---|---|---|---|---|
| **Twelve Data** | advanced.market | **Exact XAU/USD spot** bars (designated source for reasoning) | `api.twelvedata.com/time_series` | `TWELVE_DATA_API_KEY` | — | Rejected → yfinance fallback + orange warning |
| **yfinance** | advanced.market | Fallback OHLC (GC=F futures) when Twelve Data fails | `yf.download` | — | — | Fails → `market_data_error` |
| **gold-api.com** | advanced.market | Live spot tick (current price) | `api.gold-api.com/price/XAU` | none | — | Fails → fall back to last 1h close + warning |
| **Grok / xAI** | advanced.providers | **Primary LLM reasoning** for TRADE signal | `api.x.ai/v1/chat/completions` | `XAI_API_KEY` | `grok-4` | Transient → rotate to OpenRouter |
| **OpenRouter** | advanced.providers | Fallback LLM (Grok via OpenRouter) | `openrouter.ai/api/v1/chat/completions` | `OPENROUTER_API_KEY` | `x-ai/grok-4.5` | Transient → rotate to Groq |
| **Groq** | advanced.providers | **Final LLM tier** (kept per original decision) | `api.groq.com/openai/v1/chat/completions` | `GROQ_API_KEY` | `llama-3.3-70b-versatile` | Fails → typed `provider_error` |
| **Gemini Vision** | advanced.vision | **Chart/screenshot analysis ONLY** — never decides trades, never reads market data | `generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` | `GEMINI_API_KEY` | `gemini-flash-latest` | 429 → `rate_limit_error` (TRADE still runs); bad image → `validation_error` |
| **Postgres** | database.py | adv_signals, adv_lessons, bot_memory cache | `DATABASE_URL` | — | — | Journaling fails → `journal_error` but signal still shown |

### Provider rotation semantics (advanced/providers.py)

- Chain order: **Grok (xAI) → OpenRouter → Groq** — first provider with a configured key that succeeds wins.
- **Transient failures rotate:** `402, 408, 429, 500, 502, 503, 504`, connection errors, timeouts. Each provider gets its own single retry (429 waits use the server's `please try again in Xs`, capped at 45s+1).
- **Permanent failures raise immediately:** HTTP `400/401/403/404` = bad key/request. Rotating would mask a real config problem — never done.
- **No silent fallback:** every provider that failed is listed in the raised error `details.attempts`, so the UI shows the full story.
- **No provider configured** → `config_error` listing which keys to set.
- **All providers failed transiently** → `provider_error` "All LLM providers are currently unavailable", with `details.attempts`.

### API-key isolation (enforced at the service layer)

- LLM keys consumed **only** inside `advanced.providers`; Gemini key **only** inside `advanced.vision`; Twelve Data key **only** inside `advanced.market`. No other module imports them.
- Keys are read from env at call time; **never embedded, logged, or committed**.
- The health endpoint exposes booleans + model names only (`provider_summary()`); keys never leave the server.

---

## 6. Backend Module Reference

### advanced/errors.py — typed error framework
`AdvError` (base) + subclasses. Every subclass carries a stable `code`, human message, `details` dict, optional `recoverable` flag.

| Error class | code | Meaning | Recoverable |
|---|---|---|---|
| `ConfigError` | `config_error` | Missing/malformed env var or key | No |
| `MarketDataError` | `market_data_error` | Market data unavailable from all sources | No |
| `RateLimitError` | `rate_limit_error` | Provider 429 / quota | Yes |
| `ProviderError` | `provider_error` | Upstream failure; `recoverable` distinguishes transient vs permanent | varies |
| `VisionError` | `vision_error` | Gemini returned nothing/unparseable | No |
| `TradeEngineError` | `trade_engine_error` | LLM output unparseable/invalid | No |
| `ValidationError` | `validation_error` | Bad request input at a boundary | No |
| (route-level) | `unknown_error` | Unhandled exception (500) | No |
| (pipeline-level) | `journal_error` | Signal ok but save failed | — |

`error_envelope(exc, partial=None)` → `{"ok": False, "errors": [{code,message,details}], "partial": {...}}`. `safe_bool()` guards truthy-string coercion.

### advanced/market.py — multi-TF market data
- `SYMBOL = "XAU/USD"`. `get_live_price()` → gold-api.com `{"price", "source": "gold-api.com", "time"}`.
- `fetch_interval(interval, outputsize)` — order: **shared cache (150s) → Twelve Data exact spot → yfinance GC=F**; raises `MarketDataError` when all fail. Twelve Data failure is remembered for a 60s retry cooldown (`bot_memory`).
- `market_context(include_5m=True)` → `(frames, quote, warnings)`. **4h & 1h non-negotiable** (failure aborts analysis); **1d & 5m best-effort** (failure → warning, frame `None`). Degraded Twelve Data is surfaced as a warning so a yfinance-built signal is never presented as exact data.
- `_td_warnings()` surfaces "Twelve Data unavailable — analysis uses yfinance fallback" per degraded frame.
- Frames cached under `bot_memory` key `adv_td_cache_{interval}`; every frame runs through `data_quality.validate_ohlc` (corrupt bars dropped + flagged).

### advanced/indicators.py — pure math (identical formulas to strategy_library)
- Sessions (UTC): `ASIAN (0–7)`, `LONDON (7–12)`, `NEW_YORK (12–17)`, else `OFF`; IST = UTC+5:30 (signal-cycle timezone).
- `rsi_series` (Wilder 14), `atr_series` (Wilder 14), `sma`, `ema`.
- `market_structure(df, window=2, lookback=6)` → `{regime: bullish|bearish|ranging|insufficient, up_legs, down_legs, structure, swing_highs, swing_lows}`.
- `detect_fvg(df, lookback=80)` → recent `{side, top, bottom}` (bullish: c1.high<c3.low; bearish: c1.low>c3.high).
- `detect_order_blocks(df, direction, lookback=60)` → last opposite candle before displacement → `{side, top, bottom}`.
- `recent_session_range(df, "ASIAN")` → `{high, low, mid, count}`.
- `key_levels(df, num=6)` → clustered S&R `{price, kind, touches}` sorted by touches.

### advanced/snapshot.py — deterministic ground truth
`build_indicator_snapshot(frames, quote, live_price=None)` returns:
```
{ live_price, quote, sources{4h,1h,1d,5m},
  atr{4h,1h}, rsi{1h,5m}, ema{1h:{ema8,ema21,ema50}},
  structure{4h,1h}, fvg{4h,1h}, order_blocks{4h,1h:{bullish,bearish}},
  session_range, key_levels[], liquidity{nearest_above,nearest_below},
  current_session, ist_time }
```
Price priority: `live_price` → `quote.price` → last 1h close (never invented).
`_compact_for_prompt(snap)` flattens to the exact prompt text the LLM reads (price, session/IST, data sources, 4H/1H structure, ATR, RSI, EMA, FVGs, order blocks, Asian range, key levels, nearest liquidity).

### advanced/knowledge.py — PDF-derived knowledge (code-encoded, not prose)
`SESSION_MODEL` (liquidity==stoploss, hierarchy, Asian sweep rules), `FVG_MODEL` (3-candle, CE 50%, break-away vs FVG, golden zone 0.62–0.79), `STRUCTURE_MODEL` (HTF trend, BOS/MSS, discount/premium, inducement), `RISK_MODEL` (risk 1–2%, min R:R 1:1.3 / pro 1:2, SL on structure, scale TP, fees+slippage), plus 5 `assertions`. `knowledge_context()` → compact prompt string (the **only** LLM context source).

### advanced/trade_engine.py — LLM signal production
- `_SIGNAL_TOOL` — **the** professional signal schema (§11.C), enforced via a forced `produce_signal` tool call.
- Input budget: ≤26,000 chars (~10.4k tokens); output cap 4,000 tokens.
- `_normalize_numbers` leniently coerces `$ , ≈ ~`, averages `a-b` ranges (mirrors sibling XAU bot conventions).
- `_validate_signal` — verdict must be `TRADE`|`WAIT`; WAIT requires `wait_reason`; TRADE requires numeric `entry_zone{low,high}`, `stop_loss`, `target_1`, `invalidation`, and non-empty `assessment`.
- `analyze_signal(snapshot_text, frames, quote, vision_findings, user_note)` → validated signal dict + `_meta{model, provider, generated_at}`.

### advanced/scoring.py — deterministic referee
Constants: `MIN_RR=1.3`, `PRO_RR=2.0`, `TAKER_FEE_PCT=0.001` (0.1%/side), `SLIPPAGE_PCT=0.0005` (0.05%), `MAX_ENTRY_SLIP_PCT=0.005`.
Checks (all reported individually): **R:R floor**, **costs eat R:R** (fee+slippage netted on both legs), **SL on structure** (near key level / FVG edge / OB), **HTF alignment** (4H first, then 1H), **entry reachable** (≤0.5% from price).
Score = LLM `setup_confidence.score` (clamped 0–100) **− 12 per failed check**; label thresholds §11.E. `ok=False` when any hard check fails → caller downgrades/rejects.

### advanced/vision.py — Gemini chart analysis
- `_VISION_PROMPT` asks the model to report ONLY what is visible: TF/instrument, structure, FVG/OB/demand-supply with price ranges, liquidity/sweeps, session range, price-action patterns, marked key levels — and to **say plainly when the image is unreadable, never invent levels**.
- Pipeline: reject >6 MB → PIL downscale longest edge to 1280 → JPEG q88 → base64 → `generateContent` (temp 0.1, topP 0.9, max 800 tokens).
- Returns `{"ok": True, "summary": prose, "model"}`. 429 → `RateLimitError` with explicit "TRADE still runs without the chart image."

### advanced/journal.py — persistence + self-learning
- `record_signal(signal, meta)` → `(signal_num, journaled)`; never raises.
- `record_lesson(signal_num, outcome, notes, payload)` → `save_adv_lesson`.
- `lessons_context(limit=8)` → compact prose fed into the LLM system prompt so the engine reasons with its own track record (§11.L).
- `resolve_signal(signal_num, outcome, notes)` → user-driven outcome entry.

### advanced/pipeline.py — orchestrator
`run_analysis(vision_summary=None, user_note="", journal_signal=True)`:
1. market context (4h/1h mandatory) → on fail `error_envelope(stage=market_data)`
2. indicator snapshot → on fail `stage=snapshot`
3. LLM TRADE reasoning (`vision_findings=vision_summary`, `user_note`) → on fail `stage=trade_engine`
4. deterministic scoring → attach `setup_confidence` + `assessment`
5. journaling (best-effort, surfaced as `journal_error`)

Success body:
```json
{"ok": true, "signal": {...}, "score": {...}, "snapshot": {...},
 "warnings": [...], "vision": {"summary": "..."} | null,
 "journaled": true, "signal_num": 12}
```
`run_vision(image_bytes)` → standalone Gemini analysis (no full cycle).

---

## 7. Data Model (Postgres)

### adv_signals
| Column | Type | Notes |
|---|---|---|
| `id` | SERIAL PK | |
| `signal_num` | INTEGER UNIQUE | Sequential via `COALESCE(MAX(signal_num),0)+1` |
| `verdict` | TEXT | `TRADE` / `WAIT` |
| `bias` | TEXT | `long` / `short` / `neutral` |
| `market_condition` | TEXT | LLM narrative |
| `entry_low`, `entry_high` | FLOAT | Entry zone |
| `stop_loss`, `target_1..3`, `invalidation` | FLOAT | Levels |
| `reward_risk` | TEXT | e.g. `1:2.1` |
| `confidence_score` | FLOAT | Setup Confidence 0–100 |
| `confidence_label` | TEXT | Very High…Very Low |
| `assessment` | TEXT | |
| `payload` | JSONB | Full signal + `snapshot`/`score`/`warnings`/`_meta` |
| `created_at` | TIMESTAMP | Server time (UTC); display converted to IST |

### adv_lessons
| Column | Type | Notes |
|---|---|---|
| `id` | SERIAL PK | |
| `signal_num` | INTEGER | Reference to adv_signals |
| `outcome` | TEXT | `hit_sl` / `hit_target` / `swept_reversed` / `waited_out` / `no_resolution` |
| `notes` | TEXT | Why it happened (user or default) |
| `payload` | JSONB | Extra context |
| `created_at` | TIMESTAMP | |

### bot_memory (shared cache)
Key `adv_td_cache_{interval}` → `{cached_at, records, source, last_td_attempt, last_td_error}` (150s TTL, 60s TD retry cooldown).

---

## 8. REST API Reference (all auth-guarded)

`auth()` = Flask session `ok == True` (set by `/login` with `DASHBOARD_PASSWORD`). Any unauthenticated call → `401 {"error": "unauthorized"}`.

### POST /adv/analyze
Body: `{"user_note": "...", "with_vision": false}`. Runs full pipeline.
- **Intended (must implement):** when the UI first ran `/adv/vision` on an uploaded chart, the resulting `summary` must be passed as `vision_summary` into `run_analysis()` so Gemini findings are folded into the LLM as secondary input. *(Today the frontend displays the vision summary but the route drops it — see §14 gap G-3.)*
- Success → pipeline body (§6 pipeline). Failure → `{"ok": false, "errors":[...], "partial":{...}}`, 500 for unhandled.

### POST /adv/vision
Multipart field `chart` (image). No chart → `400 {"ok":false,"errors":[{code:"validation_error", message:"No chart screenshot uploaded."}]}`.
Success → `{"ok": true, "summary": "<prose>", "model": "gemini-flash-latest"}`.

### GET /adv/history?limit=N
`limit` clamped 1..100, default 20. Success → `{"ok": true, "signals": [row...]}` newest-first (ORDER BY signal_num DESC).
- **Intended:** accept `range=today|week|month|all` for the four journal views (§11.K), plus `include_lessons=true` to join resolution status per signal.

### POST /adv/resolve
Body: `{"signal_num": int, "outcome": str, "notes": str?}`. Validates `signal_num` is int (not bool), `outcome` non-empty str. Success → `{"ok": true, "saved": bool}`. Persists an `adv_lessons` row (status button action).

### GET /adv/health
Success → `{"ok": true, "providers": {"grok":[bool,model], "openrouter":[bool,model], "groq":[bool,model]}}`. **Booleans + model only — never keys.**

---

## 9. UI/UX Structure (panel anatomy)

Panel id `pnl-adv`, opened from the `ADV` nav item (`sp("adv", el)`); nav badge `ti-flask`. On open: `loadAdvHealth()` + `loadAdvHistory()`.

```
┌ ADVANCED ANALYZING · LLM TRADE REASONING ─────────────────────────┐
│ advisory note: full pipeline description; NEVER places trades     │
├─ Analyze Controls ────────────────────────────────────────────────┤
│  [🖼 Chart screenshot (optional)  [ file ] ]   [▶ RUN ADVANCED    │
│  ANALYSE]                                                         │
│  Analyst note (optional): [textarea]                              │
├─ LLM Providers ───────────────────────────────────────────────────┤
│  Grok ✓ x-ai/grok-4.5 · OpenRouter ✓ x-ai/grok-4.5 · Groq ✗ ...   │
│  (green ✓ / red ✗, model in muted text; "Loading..." first)       │
├─ Errors (red)   ── never hidden, rendered when present            │
├─ Warnings (orange) ── never hidden, rendered when present         │
├─ Chart Vision (purple card) ── Gemini summary + model footer      │
├─ Signal output (#adv-signal) ── professional signal card (§11.C)  │
├─ Recent Signals ──────────────────────────────────────────────────┤
│  # | Verdict | Bias | Price | Confidence | Time (IST)             │
│  (empty state: "No signals yet — run your first analysis.")       │
└────────────────────────────────────────────────────────────────────┘
```
Responsive: `.adv-controls`/`.adv-filelab`/`.adv-run` stack vertically under 640px (mobile).

---

## 10. Workflows & Data Flow

### W1. Full analysis (with chart) — intended end-to-end
1. User selects image + optional note → clicks RUN.
2. Frontend: clear status/signal/vision; lock button (`_advRunning`), spinner "ANALYZING...".
3. `fetch POST /adv/vision` (FormData `chart`) → backend Gemini `generateContent` → summary.
4. Frontend renders Chart Vision card.
5. `fetch POST /adv/analyze` with `{user_note, with_vision:true}` **and the vision summary threaded server-side**.
6. Backend: market_context → snapshot → LLM reasoning (vision findings as secondary input) → scoring → journal → returns signal.
7. Frontend renders warnings, signal card, (vision card already shown); button restored; file input cleared; history refreshed.

### W2. Full analysis (no chart)
Same minus steps 3–4; `/adv/analyze` runs directly.

### W3. Chart vision only
User uploads without the analysis run — not currently a separate button; vision runs as part of W1. (If a standalone "Analyze Chart" button is desired, it just calls `/adv/vision`.)

### W4. History / journals
`loadAdvHistory()` → `/adv/history?limit=20` → table; the four journal views are the same rows bucketed by `created_at` in IST (§11.K).

### W5. Resolve a signal (status buttons)
User clicks a status button on a past signal → `POST /adv/resolve` → `adv_lessons` row → future `lessons_context()` includes it.

### W6. Provider health
Panel open → `/adv/health` → ✓/✗ + model per provider (refreshable by re-opening the panel).

---

## 11. Exact Format Mappings

### 11.A Chart upload interface
- **UI:** `label.adv-filelab` (photo icon + "Chart screenshot (optional)") wrapping `input#adv-chart-file` (`accept="image/*"`, `.ifield`, width 200px/max 60vw). Selected file held in JS `fileInput.files[0]`; cleared in `finish()` after each run.
- **Backend validation (advanced/vision._downscale):** raw bytes ≤ 6 MB else `validation_error`; PIL must decode else `validation_error` ("Upload a PNG/JPG screenshot of the chart."); downscale longest edge → 1280; convert RGBA/P/LA → RGB; save JPEG q88.
- **User-visible:** no visible change on selection beyond the filename; during the run the button shows "ANALYZING...".

### 11.B Chart scanning / analysis states
| State | Trigger | UI | Backend |
|---|---|---|---|
| Idle | panel opened, no file | input enabled | — |
| Uploading/analyzing | RUN with file | button spinner "ANALYZING..." | `/adv/vision` → Gemini `generateContent` |
| Success | valid image | **Chart Vision** purple card: `summary` prose + footer "Vision model: gemini-flash-latest" | `{"ok":true, summary, model}` |
| Rate-limited | Gemini 429 | red error box, "…try again in a minute; the TRADE analysis still runs without the chart image." | `RateLimitError(rate_limit_error)` |
| Not an image | undecodable | red error box | `validation_error` |
| Empty result | Gemini no text | red error box | `vision_error` |
| Upstream fail | 5xx/timeout | red error box | `provider_error` |

### 11.C Professional signal format (schema + rendering)
LLM must emit `produce_signal` tool call with exactly:

| Field | Type | Required | Notes |
|---|---|---|---|
| `verdict` | enum | ✅ | `TRADE` \| `WAIT` |
| `bias` | enum | ✅ | `long` \| `short` \| `neutral` |
| `market_condition` | string | ✅ | trend/ranging/choppy + driving TF |
| `entry_zone` | `{low, high}` | TRADE only | small range; null for WAIT |
| `invalidation` | number | TRADE only | level that voids the setup |
| `stop_loss` | number | TRADE only | on structure (swing low / FVG / OB low for long) |
| `target_1..3` | number | TRADE only | TP1-3 (TP2/TP3 optional) |
| `reward_risk` | string | — | e.g. `1:2.1` |
| `technical_reasons` | string[] | ✅ | |
| `fundamental_reasons` | string[] | ✅ | |
| `offering_analysis` | string | ✅ | why this session/level is OFFERING the move |
| `liquidity_risk` | string | ✅ | resting buy/sell stops + sweep risk |
| `psychology_risk` | string | ✅ | the behavioral trap this setup tempts |
| `invalidation_conditions` | string[] | ✅ | |
| `assessment` | string | ✅ | overall balanced assessment |
| `setup_confidence` | `{score, label, note}` | ✅ | 0–100 **setup quality**, never probability |
| `strategy_conflicts` | string[] | ✅ | other signals arguing the other way + how handled |
| `wait_reason` | string | WAIT only | the honest reason |

**UI rendering order (advRenderSignal):**
1. Header card (1.5px border): bias badge (LONG green / SHORT red / NEUTRAL blue) + verdict badge (TRADE green / WAIT amber) + `market_condition` in muted; then **5-state sentiment** badge (§11.G) and **Market Condition Scores** (§11.F).
2. Row "Setup Confidence": `score / 100` + label badge (green ≥65 / amber ≥35 / red <35) + note ("…not a win probability."); row "Provider / Model": `provider · model`.
3. If WAIT → amber block "WAIT REASON" + `wait_reason` (no trade levels).
4. If TRADE → **Trade Levels** card (§11.D).
5. Cards: Technical Reasons, Fundamental Reasons, Offering Analysis, Liquidity Risk, Psychology Risk, Invalidation Conditions, Strategy Conflicts, Assessment.

### 11.D Entry / Stop-Loss / Take-Profit format
`Trade Levels` card rows (all `$`-prefixed, `--` when null):
```
Entry Zone      $4069.50 – $4071.25     (midpoint used for R:R math)
Invalidation    $4078.00
Stop Loss       $4062.80
TP1             $4088.00
TP2             $4105.00
TP3             $4125.00
R:R             1:2.1
```
Numeric coercion (`_coerce_float`): strip `$ , ≈ ~`; `a-b` or `a to b` → average; else first number found. Fields failing coercion are left untouched → validation rejects with specifics.

### 11.E Win Rate / Setup Confidence box
Two distinct numbers in one box — **never conflated**:
- **Setup Confidence** (LLM + deterministic): score 0–100, final = LLM score −12 per failed rule check (clamped). Label: `≥80 Very High`, `≥65 High`, `≥50 Moderate`, `≥35 Low`, `<35 Very Low`. Badge color: `≥65` green, `≥35` amber, `<35` red. Note text always states "Setup-quality score, not a win probability."
- **Win Rate** (historical, from the journal — deterministic, never from the LLM):
  `Win Rate = hit_target ÷ (hit_sl + hit_target + swept_reversed) × 100`, shown only when denominator ≥ 3, else `—`. Waited-out and no-resolution signals are excluded. Displayed as "Win Rate 58% (n=12 resolved)".

### 11.F Technical + Fundamental Market Condition Score
- **Technical Market Condition Score** (deterministic, 0–100, computed from the snapshot):
  - base 50; `+15` if 4H structure regime agrees with bias (long→bullish, short→bearish); `+10` if 1H also agrees;
  - `−15` if 4H conflicts with bias; `−10` if 1H conflicts;
  - `+10` if RSI(1H) in trend-supporting zone (long 45–65, short 35–55); `−10` if extreme against bias;
  - `+5` if an FVG/OB in the signal direction exists on 4H or 1H; `+5` if an Asian sweep+reclaim pattern is present.
  Clamp 0–100.
- **Fundamental Market Condition Score** (0–100, qualitative, derived from `fundamental_reasons`): ≥2 specific reasons → 70+, 1 → 50, none → 30, offsetting/contradictory reasons → 40. Labeled "qualitative".
- **Header display:** `Market Condition · Tech 68 · Fund 55 — "Bullish momentum on 4H, ranging 1H"` (string = LLM `market_condition`).

### 11.G STRONG BUY / BUY / NEUTRAL / SELL / STRONG SELL
Deterministic 5-state sentiment derived from `(verdict, bias, setup_confidence.score)` — the at-a-glance read; the TRADE/WAIT verdict badge remains the actionable instruction.

| State | Condition |
|---|---|
| **STRONG BUY** | verdict=TRADE ∧ bias=long ∧ score ≥ 65 |
| **BUY** | verdict=TRADE ∧ bias=long ∧ score < 65 |
| **STRONG SELL** | verdict=TRADE ∧ bias=short ∧ score ≥ 65 |
| **SELL** | verdict=TRADE ∧ bias=short ∧ score < 65 |
| **NEUTRAL** | everything else (WAIT, bias=neutral, or TRADE with conflicting/downgraded structure) |

Colors: STRONG BUY / BUY → green (STRONG BUY brighter/emphasized), STRONG SELL / SELL → red, NEUTRAL → blue. Shown as a badge in the signal header and (optionally) in the history/journal tables.

### 11.H TRADE button workflow
- `#adv-run-btn` (`.cbtn adv-run`, gear/play icon) → `runAdvAnalysis()`.
- **Guard:** `_advRunning` lock — double-clicks ignored.
- **During:** disabled; inner HTML `<i class='ti ti-loader adv-spin'></i> ANALYZING...`; clears error/warning/signal/vision.
- **Flow:** file? → `/adv/vision` (parse each response: non-JSON → fatal; HTTP error → errors; `ok:false` → errors; else render vision) → `/adv/analyze`. No file → `/adv/analyze` directly.
- **Finish (always):** re-enable button ("RUN ADVANCED ANALYSIS"), clear file input, refresh history.
- **Server:** route is auth-guarded; unauthorized → `401`.

### 11.I Multi-timeframe analysis
| TF | Role | Non-negotiable | Sources (order) | Fetch params | Produces |
|---|---|---|---|---|---|
| **4h** | Structure + bias | ✅ | cache → Twelve Data → yfinance | outputsize 160, yf period 120d/4h | structure, ATR, FVG, OB, key levels, liquidity |
| **1h** | Structure + bias + timing | ✅ | cache → Twelve Data → yfinance | outputsize 200, yf 60d/1h | structure, RSI, ATR, EMA8/21/50, FVG, OB |
| **1d** | HTF context | ⚠️ best-effort | cache → Twelve Data → yfinance | outputsize 160, yf 1y/1d | daily context |
| **5m** | Timing / entry precision | ⚠️ best-effort | cache → Twelve Data → yfinance | outputsize 200, yf 10d/5m | RSI(5m) |
| **Live tick** | Current price | ⚠️ | gold-api.com | — | `live_price` |

**Behavior:** any 4h/1h failure aborts analysis with `market_data_error`. 1d/5m/live-tick failures → warning + continue (live tick falls back to last 1h close). All sources share one cache/quota budget via `bot_memory`. `current_session` (ASIAN/LONDON/NEW_YORK/OFF) and `ist_time` are always included.

### 11.J Signal numbering & signal-status buttons
- **Numbering:** assigned at save: `SELECT COALESCE(MAX(signal_num),0)+1 FROM adv_signals`. Shown as `#N` in history table (muted) and journals.
- **Status buttons** (per past signal row — in the journal/history views):

| Button | outcome slug | Meaning |
|---|---|---|
| Hit SL | `hit_sl` | Price reached stop loss |
| Hit Target | `hit_target` | Price reached a target (win) |
| Swept & Reversed | `swept_reversed` | Liquidity sweep then reversal (user verdict counts outcome) |
| Waited Out | `waited_out` | Applied to WAIT signals |
| No Resolution | `no_resolution` | Not yet determined (excluded from win rate) |

Action → `POST /adv/resolve {signal_num, outcome, notes}` → `adv_lessons` row; a "resolved" badge replaces the buttons after save; future prompts include the lesson.

### 11.K Journals — Today / This Week / This Month / Previous All Trades
Four views over the same `adv_signals` (+ lessons for status), bucketed by `created_at` converted to **IST (Asia/Kolkata)**:
- **Today Journal** — signals with `created_at` today (IST).
- **This Week Journal** — since Monday 00:00 IST.
- **This Month Journal** — since the 1st 00:00 IST.
- **Previous All Trades** — all signals, newest first, paginated.

Table columns: `#` · Sentiment (5-state) · Verdict · Bias · Entry · SL · TP1–TP3 · R:R · Confidence · Status (resolved badge or status buttons) · Time (IST).

Data flow: frontend requests `/adv/history` (default or `range=`); bucketing may be server-side (`range` param) or client-side from the newest-first list — pick one, keep it consistent, and paginate "all".

### 11.L Trade review / self-learning format
- **Lesson record** (`adv_lessons`): `signal #N · outcome — why-notes`.
- **Review view (intended):** a per-signal card pairing *what was predicted* (bias, entry, SL, TP1-3, confidence, assessment) with *what actually happened* (outcome) + the analyst's `notes`. Sourced by joining `adv_signals` with `adv_lessons` on `signal_num`.
- **Self-learning feed:** `lessons_context(limit=8)` produces, and is injected into the LLM system prompt as:
  ```
  Recent Advanced Analyzing lessons (learn from these):
  - signal #12: hit_sl — 4H FVG filled after NY killzone, stop below liquidity swept first
  - signal #9: waited_out — correct call, structure choppy all session
  ```
  The engine therefore reasons with its own track record — the "learn from why predictions failed" memory design.

---

## 12. Error, Loading, Retry, Unavailable, Degraded States

### 12.1 Error state matrix (code → HTTP → UI)
| Code | HTTP | UI rendering |
|---|---|---|
| `config_error` | 200 with `ok:false` | red box: "No LLM provider configured. Set XAI_API_KEY… and optionally OPENROUTER_API_KEY or GROQ_API_KEY in Railway, then redeploy." |
| `market_data_error` | 200 `ok:false` (partial stage=market_data) | red box with the exact provider message |
| `rate_limit_error` | 200 `ok:false` | red box: "rate limit hit — try again in a minute" (provider named) |
| `provider_error` | 200 `ok:false` | red box; permanent (400/401/403/404) shows "check the {KEY} env var in Railway — this is a config problem, not a transient outage"; all-providers-down shows "All LLM providers are currently unavailable" + attempts in details |
| `vision_error` | 200 `ok:false` | red box (vision-only; TRADE continues) |
| `trade_engine_error` | 200 `ok:false` | red box with raw snippet detail |
| `validation_error` | 400 | red box (e.g. "No chart screenshot uploaded.") |
| `journal_error` | 200 `ok:true` + `errors[]` | signal still rendered; journaling failure noted |
| `unknown_error` | 500 | red box with message |
| `http_*` (frontend) | network | red fatal box ("Could not reach /adv/analyze — check that the dashboard server is running.") |
| unauthorized | 401 | login redirect (standard dashboard) |

**Invariants:** errors are **never hidden** (`.adv-err` red box always rendered when present); the pipeline preserves `partial.signal` and renders it when available; every error carries `details`.

### 12.2 Loading states
- RUN button: spinner icon + "ANALYZING..."; disabled.
- Provider card: "Loading..." until `/adv/health` resolves; then ✓/✗.
- (History refresh on each run finish — no blocking spinner.)

### 12.3 Retry states
- LLM: single retry per provider on transient failure; 429 waits parsed `please try again in Xs` (cap 45s+1), then rotates.
- Twelve Data: after a failure, no retry for 60s (retry cooldown), then automatic on the next run.
- User-facing retry: re-run button (idempotent; a new signal is journaled with a new #N).

### 12.4 Unavailable states
- No LLM provider key → `config_error` with exact env vars to set.
- All providers failed → `provider_error` "All LLM providers are currently unavailable", `details.attempts` lists each.
- No market data at all → `market_data_error`; analysis cannot reason.

### 12.5 Degraded states (still produce a signal, with warnings)
| Degradation | Warning shown | Signal quality |
|---|---|---|
| Twelve Data down → yfinance | orange: "{TF}: Twelve Data unavailable (…) — analysis uses yfinance fallback." | Built on futures fallback, labeled |
| Live tick down | orange: live XAU quote unavailable | uses last 1h close |
| 1d/5m frame down | orange per frame | continues (best-effort) |
| Gemini vision down | red error (vision only) | TRADE still runs without image |
| Journaling down | `journal_error` in `errors[]` | signal shown but not saved (`journaled:false`) |

---

## 13. Security & Permissions

- **Auth:** all five `/adv/*` routes require Flask session auth (`auth()`), backed by `DASHBOARD_PASSWORD`. No anonymous access.
- **Credential isolation (server-side, service layer):**
  - `XAI_API_KEY` / `OPENROUTER_API_KEY` / `GROQ_API_KEY` → consumed only by `advanced/providers.py`.
  - `GEMINI_API_KEY` → consumed only by `advanced/vision.py`.
  - `TWELVE_DATA_API_KEY` → consumed only by `advanced/market.py`.
  - No key is ever shipped to the frontend, logged, embedded, or committed. `.env` and `.gitignore` already exclude secrets; `.railwayignore` excludes local tooling.
  - `/adv/health` returns booleans + model names only.
- **Input validation at boundaries:** `user_note` coerced to str; `with_vision` via `safe_bool`; `limit` clamped 1..100; `signal_num` must be int-not-bool; `outcome` non-empty; chart bytes ≤ 6 MB and decodable.
- **Analysis-only:** no execution path exists in the `advanced/` package (verified non-goal).

---

## 14. Implementation Status vs. Intended (build checklist)

| # | Requirement | Status |
|---|---|---|
| 1 | advanced/ package (errors, indicators, knowledge, market, snapshot, vision, providers, trade_engine, scoring, journal, pipeline) | ✅ Implemented |
| 2 | Five auth-guarded routes + `init_db()` at web startup | ✅ Implemented |
| 3 | Advanced panel UI (controls, provider card, error/warning/vision zones, signal card, history) | ✅ Implemented |
| 4 | adv_signals / adv_lessons schemas + CRUD | ✅ Implemented |
| 5 | Provider chain Grok→OpenRouter→Groq with rotation + no-silent-fallback | ✅ Implemented |
| 6 | Deterministic Setup Confidence + rule checks + R:R/fee netting | ✅ Implemented |
| 7 | Gemini Vision (downscale, prompt, rate-limit handling) | ✅ Implemented |
| G-1 | **Thread vision summary into `/adv/analyze`** (route currently drops `with_vision`; must pass `vision_summary` to `run_analysis`) | 🔧 Build |
| G-2 | **5-state sentiment** (STRONG BUY…STRONG SELL) derived per §11.G | 🔧 Build |
| G-3 | **Market Condition scores** (Tech deterministic + Fund qualitative) per §11.F | 🔧 Build |
| G-4 | **Win Rate** statistic from resolved lessons (distinct from Setup Confidence) per §11.E | 🔧 Build |
| G-5 | **Journals** — Today / This Week / This Month / Previous All Trades views + `range` param | 🔧 Build |
| G-6 | **Signal status buttons** wired to `/adv/resolve` in journal/history rows | 🔧 Build |
| G-7 | **Trade review view** (predicted vs. actual + notes) per §11.L | 🔧 Build |
| G-8 | Set `GROQ_API_KEY` / `XAI_API_KEY` in Railway (optional; OpenRouter currently primary-effective) | 🔧 Ops |

---

## 15. Acceptance Criteria

1. From a clean checkout, running the web service creates `adv_signals`/`adv_lessons`, and the ADV panel loads with provider ✓/✗ and history.
2. RUN (no chart) produces a valid signal: TRADE (numeric entry/SL/TP1/invalidation + assessment) or WAIT (with wait_reason), a Setup Confidence 0–100 labeled non-probability, R:R ≥ 1:1.3 after fee+slip netting, and an `#N` journal row.
3. Uploading a chart runs Gemini Vision, displays the Chart Vision card, and **threads the summary into the TRADE reasoning** (G-1).
4. Errors surface as typed red boxes with `details`; degraded sources surface orange warnings; the pipeline never silently degrades.
5. Provider rotation works: with only `OPENROUTER_API_KEY` set, signals carry `openrouter / x-ai/grok-4.5`; no key set → `config_error`.
6. All four journal views bucket correctly in IST; resolving a signal writes a lesson that appears in the self-learning feed of subsequent analyses.
7. Unauthenticated access to any `/adv/*` route → 401.
8. No LLM/Gemini/Twelve Data key is ever returned by any endpoint, logged, or committed.
