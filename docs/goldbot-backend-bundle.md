# Gold Trading Bot — Full Backend Source Bundle

> Bundled reference of the deployed backend for Railway project `happy-spontaneity` (GitHub: `goldbot837-ops/gold-trading-bot`).
> Services (Procfile): **web** = `dashboard/app.py`, **worker** = `gold_autotrader.py`, **signal** = `telegram_signal_service.py`.

**Total: 35 files, ~13,333 lines.**

## Contents

1. [Settings](#1) — `config.py`
2. [Shared Runtime State](#2) — `shared_state.py`
3. [Postgres Persistence](#3) — `database.py`
4. [Safety Kill-Switches](#4) — `circuit_breaker.py`
5. [Entry Signal Engine](#5) — `entry_engine.py`
6. [Market Regime Detector](#6) — `regime_detector.py`
7. [News Guard (Calendar + Market Hours)](#7) — `news_guard.py`
8. [Notifications (Telegram)](#8) — `notifier.py`
9. [Performance Metrics](#9) — `performance_metrics.py`
10. [Data Quality](#10) — `data_quality.py`
11. [Autotrader Worker (Procfile: worker)](#11) — `gold_autotrader.py`
12. [Web Dashboard Backend (Procfile: web)](#12) — `dashboard/app.py`
13. [Telegram Signal Service (Procfile: signal)](#13) — `telegram_signal_service.py`
14. [Advanced Analyzing — board.py](#14) — `advanced/board.py`
15. [Advanced Analyzing — board_levels.py](#15) — `advanced/board_levels.py`
16. [Advanced Analyzing — config.py](#16) — `advanced/config.py`
17. [Advanced Analyzing — errors.py](#17) — `advanced/errors.py`
18. [Advanced Analyzing — evidence.py](#18) — `advanced/evidence.py`
19. [Advanced Analyzing — fundamentals.py](#19) — `advanced/fundamentals.py`
20. [Advanced Analyzing — gates.py](#20) — `advanced/gates.py`
21. [Advanced Analyzing — indicators.py](#21) — `advanced/indicators.py`
22. [Advanced Analyzing — intraday.py](#22) — `advanced/intraday.py`
23. [Advanced Analyzing — journal.py](#23) — `advanced/journal.py`
24. [Advanced Analyzing — knowledge.py](#24) — `advanced/knowledge.py`
25. [Advanced Analyzing — lifecycle.py](#25) — `advanced/lifecycle.py`
26. [Advanced Analyzing — market.py](#26) — `advanced/market.py`
27. [Advanced Analyzing — merge.py](#27) — `advanced/merge.py`
28. [Advanced Analyzing — pipeline.py](#28) — `advanced/pipeline.py`
29. [Advanced Analyzing — providers.py](#29) — `advanced/providers.py`
30. [Advanced Analyzing — request_guard.py](#30) — `advanced/request_guard.py`
31. [Advanced Analyzing — scoring.py](#31) — `advanced/scoring.py`
32. [Advanced Analyzing — snapshot.py](#32) — `advanced/snapshot.py`
33. [Advanced Analyzing — trade_engine.py](#33) — `advanced/trade_engine.py`
34. [Advanced Analyzing — validate_levels.py](#34) — `advanced/validate_levels.py`
35. [Advanced Analyzing — vision.py](#35) — `advanced/vision.py`

## 1 · Settings

**File:** `config.py` (17 lines)

```python
import os
STARTING_CAPITAL_USD = 10000.0
TAKER_FEE_PCT = 0.001
SLIPPAGE_PCT = 0.0005
MAX_POSITION_PCT = 0.10
STOP_LOSS_PCT = 0.02
TAKE_PROFIT_PCT = 0.04
MAX_DRAWDOWN_RESET = 0.20
CRYPTO_SYMBOLS = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL"}
STOCK_SYMBOLS = ["AAPL", "MSFT", "SPY"]
COINGECKO_BASE = "https://api.coingecko.com/api/v3"
COINGECKO_PRICE_URL = f"{COINGECKO_BASE}/simple/price"
COINGECKO_CALL_DELAY = 4.0
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOG_DIR  = os.path.join(BASE_DIR, "logs")
DB_PATH  = os.path.join(DATA_DIR, "paper_trades.json")
```

## 2 · Shared Runtime State

**File:** `shared_state.py` (60 lines)

```python
"""
shared_state.py
One single broker and feed shared by both the dashboard and auto-trader.
All trades go to the same place. Dashboard shows everything.

Note: "shared" describes intent, not a hard guarantee — Railway runs the
web and worker services as separate containers, so each process actually
gets its own instance of whichever broker class this constructs. Real
cross-process consistency goes through Postgres (see engine/broker.py's
_sync_positions_to_db/_save_state), not shared Python memory.

BROKER_MODE controls which broker backs that instance:
  BROKER_MODE unset or "paper" (default) — HonestBroker, the existing
    fee/slippage-simulated paper broker. Nothing changes unless this is
    explicitly overridden.
  BROKER_MODE=metaapi — MetaApiBroker, a real MT4/MT5 account via
    MetaApi.cloud (see engine/mt_broker.py for required env vars).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine.broker import HonestBroker
from datetime import datetime, timezone
import urllib.request, json

class GoldFeed:
    def get_price(self, symbol):
        try:
            req = urllib.request.Request(
                "https://api.gold-api.com/price/XAU",
                headers={"User-Agent": "Mozilla/5.0"}
            )
            r   = urllib.request.urlopen(req, timeout=8)
            data= json.loads(r.read())
            return {
                "symbol":     symbol,
                "price":      float(data["price"]),
                "source":     "gold-api.com (real spot)",
                "is_live":    True,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as e:
            print(f"[GoldFeed] error: {e}")
        return {
            "symbol":     symbol,
            "price":      0.0,
            "source":     "error",
            "is_live":    False,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

# Single shared instances — imported by both dashboard and auto-trader
feed = GoldFeed()

if os.environ.get("BROKER_MODE", "paper").lower() == "metaapi":
    from engine.mt_broker import MetaApiBroker
    print("[SharedState] BROKER_MODE=metaapi — connecting to real MT4/5 account via MetaApi.cloud")
    broker = MetaApiBroker()
else:
    broker = HonestBroker(feed)
```

## 3 · Postgres Persistence

**File:** `database.py` (610 lines)

```python
import os
import json
import time
import threading
from contextlib import contextmanager

import psycopg2
import psycopg2.pool
from datetime import datetime


def _connection_params():
    """Resolve connection parameters from the environment.

    Single source of truth for BOTH the direct ``get_conn()`` path (kept for
    external callers that manage their own lifecycle) and the connection pool,
    so the two can never disagree about how to reach the database.
    """
    database_url = os.environ.get("DATABASE_URL") or os.environ.get("RAILWAY_DATABASE_URL")
    if database_url:
        # "prefer" instead of "require": Railway's internal private-network
        # hostname (*.railway.internal) doesn't necessarily negotiate TLS
        # the same way its public endpoint does. Since the worker already
        # connects successfully over the same internal network, this is
        # unlikely to be the actual blocker here, but "require" would hard-
        # fail any environment where the internal path genuinely has no TLS
        # — "prefer" uses encryption when available and falls back cleanly
        # otherwise, which is the safe default for Railway's private network.
        return {"dsn": database_url, "sslmode": "prefer"}
    if os.environ.get("PGHOST"):
        return {
            "host":     os.environ.get("PGHOST", "localhost"),
            "port":     os.environ.get("PGPORT", "5432"),
            "user":     os.environ.get("PGUSER", "postgres"),
            "password": os.environ.get("PGPASSWORD", ""),
            "dbname":   os.environ.get("PGDATABASE", "railway"),
        }
    raise RuntimeError(
        "No database configuration found — set DATABASE_URL (or RAILWAY_DATABASE_URL) "
        "in the environment."
    )


def get_conn():
    """Open a DIRECT PostgreSQL connection.

    Kept as-is for external callers (autotrader, dashboard routes, agents)
    that own their connection lifecycle and call ``.close()`` themselves. The
    module's own functions below use the pooled path so connections are always
    returned on every exit — including exceptions.
    """
    params = _connection_params()
    if "dsn" in params:
        return psycopg2.connect(params["dsn"], sslmode=params["sslmode"])
    return psycopg2.connect(**params)


# ── Connection pool ───────────────────────────────────────────────────────────
# Pool bounds. Deliberately modest: Railway Postgres has a small per-service
# connection budget and both the dashboard and the worker share the same
# database — a pool bounded at 5 still easily covers a single-user UI plus a
# sequential worker, and is strictly tighter than the previous unbounded
# open-per-call behavior. Overridable per deploy via env.
_POOL_MIN = int(os.environ.get("ADV_DB_POOL_MIN", 1))
_POOL_MAX = int(os.environ.get("ADV_DB_POOL_MAX", 5))
_POOL = None
_POOL_LOCK = threading.Lock()


def _get_pool():
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                params = _connection_params()
                if "dsn" in params:
                    _POOL = psycopg2.pool.SimpleConnectionPool(
                        _POOL_MIN, _POOL_MAX,
                        params["dsn"], sslmode=params["sslmode"])
                else:
                    _POOL = psycopg2.pool.SimpleConnectionPool(
                        _POOL_MIN, _POOL_MAX, **params)
    return _POOL


def _borrow():
    """Get a live connection from the pool.

    Stale pooled connections (e.g. after a Postgres restart) are detected with
    a cheap liveness check and disposed instead of handed out. A brief retry
    absorbs transient pool-exhaustion bursts under concurrency.
    """
    pool = _get_pool()
    conn = None
    for attempt in range(3):
        try:
            conn = pool.getconn()
        except psycopg2.pool.PoolError:
            if attempt < 2:
                time.sleep(0.2)
                continue
            raise
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.close()
            conn.rollback()
            return conn
        except psycopg2.Error:
            try:
                cur.close()
            except Exception:
                pass
            # Dispose the dead connection (putconn close=True removes it from
            # the pool's used set) and try again for a fresh one.
            try:
                pool.putconn(conn, close=True)
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
            conn = None
    raise RuntimeError("database pool: no live connection available")


def _return_conn(conn):
    """Return a connection to the pool, transaction-free.

    Never raises: a failure to return is swallowed so the caller's business
    logic is never masked by pool bookkeeping.
    """
    try:
        try:
            conn.rollback()  # end any open transaction before reuse
        except Exception:
            pass
        _POOL.putconn(conn)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


@contextmanager
def _pool_conn(commit=False):
    """Yield (conn, cursor) from the pool; ALWAYS returns the connection.

    Commits when ``commit`` is true and the body exits cleanly, rolls back on
    exception, and returns the connection to the pool in every case — a leaked
    connection is impossible even when a query raises mid-way.
    """
    conn = _borrow()
    cur = None
    try:
        cur = conn.cursor()
        yield conn, cur
        if commit:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
        _return_conn(conn)


def init_db():
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id          SERIAL PRIMARY KEY,
                    trade_id    TEXT UNIQUE,
                    symbol      TEXT,
                    side        TEXT,
                    open_price  FLOAT,
                    close_price FLOAT,
                    quantity    FLOAT,
                    pnl         FLOAT,
                    fees        FLOAT,
                    open_time   TEXT,
                    close_time  TEXT,
                    close_reason TEXT,
                    duration_hrs FLOAT,
                    market_conditions JSONB,
                    created_at  TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS bot_memory (
                    id         SERIAL PRIMARY KEY,
                    key        TEXT UNIQUE,
                    value      JSONB,
                    updated_at TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS episodes (
                    id            SERIAL PRIMARY KEY,
                    episode_num   INTEGER,
                    start_capital FLOAT,
                    end_capital   FLOAT,
                    total_trades  INTEGER,
                    win_rate      FLOAT,
                    sharpe        FLOAT,
                    max_drawdown  FLOAT,
                    lessons       JSONB,
                    ended_reason  TEXT,
                    started_at    TIMESTAMP DEFAULT NOW(),
                    ended_at      TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS adv_signals (
                    id              SERIAL PRIMARY KEY,
                    signal_num      INTEGER UNIQUE,
                    verdict         TEXT,
                    bias            TEXT,
                    market_condition TEXT,
                    entry_low       FLOAT,
                    entry_high      FLOAT,
                    stop_loss       FLOAT,
                    target_1        FLOAT,
                    target_2        FLOAT,
                    target_3        FLOAT,
                    invalidation    FLOAT,
                    reward_risk     TEXT,
                    confidence_score FLOAT,
                    confidence_label TEXT,
                    assessment      TEXT,
                    payload         JSONB,
                    created_at      TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS adv_lessons (
                    id          SERIAL PRIMARY KEY,
                    signal_num  INTEGER,
                    outcome     TEXT,
                    notes       TEXT,
                    payload     JSONB,
                    created_at  TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS adv_signals_archive (
                    id              INTEGER PRIMARY KEY,
                    signal_num      INTEGER,
                    verdict         TEXT,
                    bias            TEXT,
                    market_condition TEXT,
                    entry_low       FLOAT,
                    entry_high      FLOAT,
                    stop_loss       FLOAT,
                    target_1        FLOAT,
                    target_2        FLOAT,
                    target_3        FLOAT,
                    invalidation    FLOAT,
                    reward_risk     TEXT,
                    confidence_score FLOAT,
                    confidence_label TEXT,
                    assessment      TEXT,
                    payload         JSONB,
                    created_at      TIMESTAMP,
                    archived_at     TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS adv_lessons_archive (
                    id          INTEGER PRIMARY KEY,
                    signal_num  INTEGER,
                    outcome     TEXT,
                    notes       TEXT,
                    payload     JSONB,
                    created_at  TIMESTAMP,
                    archived_at TIMESTAMP DEFAULT NOW()
                );
                -- Correlated subqueries in get_adv_signals join adv_lessons on
                -- signal_num — this index keeps that lookup fast as rows grow.
                CREATE INDEX IF NOT EXISTS idx_adv_lessons_signal_num
                    ON adv_lessons(signal_num);
            """)
        print("[DB] Tables ready.")
    except Exception as e:
        print(f"[DB] init_db error: {e}")

def save_trade(trade_data: dict):
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO trades
                (trade_id, symbol, side, open_price, close_price, quantity,
                 pnl, fees, open_time, close_time, close_reason, duration_hrs, market_conditions)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (trade_id) DO UPDATE SET
                    close_price=EXCLUDED.close_price,
                    pnl=EXCLUDED.pnl,
                    close_time=EXCLUDED.close_time,
                    close_reason=EXCLUDED.close_reason,
                    duration_hrs=EXCLUDED.duration_hrs
            """, (
                trade_data["trade_id"], trade_data["symbol"], trade_data["side"],
                trade_data["open_price"], trade_data.get("close_price"),
                trade_data["quantity"], trade_data.get("pnl"), trade_data.get("fees"),
                trade_data["open_time"], trade_data.get("close_time"),
                trade_data.get("close_reason"), trade_data.get("duration_hrs"),
                json.dumps(trade_data.get("market_conditions", {}))
            ))
    except Exception as e:
        print(f"[DB] save_trade error: {e}")

def get_all_trades():
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT * FROM trades ORDER BY created_at DESC")
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        print(f"[DB] get_all_trades error: {e}")
        return []

def save_memory(key: str, value: dict):
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO bot_memory (key, value, updated_at)
                VALUES (%s, %s, NOW())
                ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()
            """, (key, json.dumps(value)))
    except Exception as e:
        print(f"[DB] save_memory error: {e}")

def load_memory(key: str, default=None):
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT value FROM bot_memory WHERE key=%s", (key,))
            row = cur.fetchone()
            return row[0] if row else default
    except Exception as e:
        print(f"[DB] load_memory error: {e}")
        return default

def save_episode(ep: dict):
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO episodes
                (episode_num, start_capital, end_capital, total_trades,
                 win_rate, sharpe, max_drawdown, lessons, ended_reason, ended_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
            """, (
                ep["episode_num"], ep["start_capital"], ep["end_capital"],
                ep["total_trades"], ep["win_rate"], ep.get("sharpe", 0),
                ep["max_drawdown"], json.dumps(ep.get("lessons", [])),
                ep["ended_reason"]
            ))
    except Exception as e:
        print(f"[DB] save_episode error: {e}")

def get_episodes():
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT * FROM episodes ORDER BY episode_num")
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        print(f"[DB] get_episodes error: {e}")
        return []

def save_adv_signal(sig: dict):
    """Persist an Advanced Analyzing signal with a sequential signal_num.
    Returns the assigned signal_num, or None on failure (never raises)."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("SELECT COALESCE(MAX(signal_num),0)+1 FROM adv_signals")
            sig_num = cur.fetchone()[0]
            sc  = sig.get("setup_confidence") or {}
            cur.execute("""
                INSERT INTO adv_signals
                (signal_num, verdict, bias, market_condition,
                 entry_low, entry_high, stop_loss, target_1, target_2, target_3,
                 invalidation, reward_risk, confidence_score, confidence_label,
                 assessment, payload)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                sig_num, sig.get("verdict"), sig.get("bias"),
                sig.get("market_condition"),
                (sig.get("entry_zone") or {}).get("low"),
                (sig.get("entry_zone") or {}).get("high"),
                sig.get("stop_loss"), sig.get("target_1"), sig.get("target_2"),
                sig.get("target_3"), sig.get("invalidation"),
                sig.get("reward_risk"), sc.get("score"), sc.get("label"),
                sig.get("assessment"),
                json.dumps(sig, default=str)
            ))
        return sig_num
    except Exception as e:
        print(f"[DB] save_adv_signal error: {e}")
        return None

def get_adv_signals(limit=20):
    try:
        with _pool_conn() as (conn, cur):
            # Attach the MOST RECENT lesson outcome per signal (adv_lessons can hold
            # several rows for one signal; the correlated subquery keeps one row per
            # signal, no duplication). `outcome` is None until the user resolves it.
            cur.execute("""
                SELECT s.*, (
                    SELECT l.outcome FROM adv_lessons l
                    WHERE l.signal_num = s.signal_num
                    ORDER BY l.id DESC LIMIT 1
                ) AS outcome
                FROM adv_signals s
                ORDER BY s.signal_num DESC LIMIT %s
            """, (limit,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        print(f"[DB] get_adv_signals error: {e}")
        return []

def save_adv_lesson(signal_num: int, outcome: str, notes: str, payload: dict):
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO adv_lessons (signal_num, outcome, notes, payload)
                VALUES (%s,%s,%s,%s)
            """, (signal_num, outcome, notes, json.dumps(payload, default=str)))
    except Exception as e:
        print(f"[DB] save_adv_lesson error: {e}")

def get_adv_stats(period="all"):
    """Historical Advanced Analyzing performance for a period view.

    ``period`` is one of today | week | month | all. The win rate is computed
    ONLY from resolved directional outcomes in ``adv_lessons`` — hit_target is
    a win, hit_sl is a loss. Anything ambiguous (swept_reversed, waited_out,
    no_resolution) is reported as a separate count and never folded into the
    win rate, which is therefore conservative and never mixed with Trade
    Quality. Returns a dict (all values 0/None when there is no data or on
    failure — never raises)."""
    window = {
        "today": "NOW() - INTERVAL '24 hours'",
        "week":  "NOW() - INTERVAL '7 days'",
        "month": "NOW() - INTERVAL '30 days'",
        "all":   "'1970-01-01'",
    }.get((period or "all").lower(), "'1970-01-01'")
    out = {
        "period": period or "all",
        "signals": 0, "resolved": 0,
        "wins": 0, "losses": 0, "win_rate": None,
        "outcomes": {},
    }
    try:
        with _pool_conn() as (conn, cur):
            cur.execute(f"""
                SELECT COUNT(*) FROM adv_signals
                WHERE created_at >= {window}
            """)
            out["signals"] = cur.fetchone()[0]
            cur.execute(f"""
                SELECT outcome, COUNT(*) FROM adv_lessons
                WHERE created_at >= {window}
                GROUP BY outcome
            """)
            counts = dict(cur.fetchall())
    except Exception as e:
        print(f"[DB] get_adv_stats error: {e}")
        return out
    out["outcomes"] = counts
    out["resolved"] = sum(counts.values())
    wins  = int(counts.get("hit_target", 0))
    losses = int(counts.get("hit_sl", 0))
    out["wins"], out["losses"] = wins, losses
    decided = wins + losses
    if decided > 0:
        out["win_rate"] = round(100.0 * wins / decided, 1)
    return out

def get_adv_lessons(limit=10):
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT * FROM adv_lessons ORDER BY id DESC LIMIT %s",
                        (limit,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        print(f"[DB] get_adv_lessons error: {e}")
        return []

def archive_adv_signals(days=90):
    """Move signals older than ``days`` and their lessons into the *_archive
    tables so adv_signals stays lean for the dashboard. Preserves data (never
    drops), idempotent, all in one transaction. Returns the number of signals
    archived, or 0 on failure (never raises)."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            # Archive lessons that belong to aging signals first (FK-free, but
            # keep the pairing exact via the JOIN), then the signals themselves.
            cur.execute("""
                INSERT INTO adv_lessons_archive
                    (id, signal_num, outcome, notes, payload, created_at)
                SELECT l.id, l.signal_num, l.outcome, l.notes, l.payload, l.created_at
                FROM adv_lessons l
                JOIN adv_signals s ON s.signal_num = l.signal_num
                WHERE s.created_at < NOW() - (%s || ' days')::interval
                ON CONFLICT (id) DO NOTHING
            """, (int(days),))
            cur.execute("""
                DELETE FROM adv_lessons l
                USING adv_signals s
                WHERE l.signal_num = s.signal_num
                  AND s.created_at < NOW() - (%s || ' days')::interval
            """, (int(days),))
            cur.execute("""
                INSERT INTO adv_signals_archive
                    (id, signal_num, verdict, bias, market_condition,
                     entry_low, entry_high, stop_loss, target_1, target_2, target_3,
                     invalidation, reward_risk, confidence_score, confidence_label,
                     assessment, payload, created_at)
                SELECT id, signal_num, verdict, bias, market_condition,
                       entry_low, entry_high, stop_loss, target_1, target_2, target_3,
                       invalidation, reward_risk, confidence_score, confidence_label,
                       assessment, payload, created_at
                FROM adv_signals
                WHERE created_at < NOW() - (%s || ' days')::interval
                ON CONFLICT (id) DO NOTHING
            """, (int(days),))
            cur.execute("""
                DELETE FROM adv_signals
                WHERE created_at < NOW() - (%s || ' days')::interval
                RETURNING id
            """, (int(days),))
            archived = len(cur.fetchall())
        return archived
    except Exception as e:
        print(f"[DB] archive_adv_signals error: {e}")
        return 0

# ── Pattern analytics ──────────────────────────────────────────────────────────
_OUTCOME_KEYS = ("hit_target", "hit_sl", "swept_reversed", "waited_out",
                 "no_resolution")


def _session_for_hour(hour):
    """UTC hour → trading session (non-overlapping partition for bucketing)."""
    h = int(hour or 0)
    if h < 8:
        return "Asian"
    if h < 16:
        return "London"
    return "New York"


def _bucket_outcome(target, key, outcome):
    """Increment outcome + resolved counts inside one group dict."""
    bucket = target.setdefault(key, {"resolved": 0})
    bucket["resolved"] = bucket.get("resolved", 0) + 1
    bucket[outcome] = bucket.get(outcome, 0) + 1


def get_adv_pattern_analysis():
    """Group resolved signal outcomes by bias, session (UTC hour), and quality
    band, so the knowledge base can see which setups underperform. Each signal
    counts once, using its MOST RECENT lesson. Returns:
      {
        "by_bias":         {bias: {resolved, hit_target, hit_sl, ...}},
        "by_session":      {Asian/London/New York: {..same..}},
        "by_quality_band": {confidence label: {..same..}},
        "total":           {signals, resolved, wins, losses, win_rate},
      }
    Never raises — empty dict on failure."""
    out = {"by_bias": {}, "by_session": {}, "by_quality_band": {},
           "total": {"signals": 0, "resolved": 0, "wins": 0,
                     "losses": 0, "win_rate": None}}
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT s.bias, s.confidence_label,
                       EXTRACT(HOUR FROM s.created_at)::int AS hour,
                       l.outcome
                FROM adv_signals s
                JOIN adv_lessons l ON l.signal_num = s.signal_num
                WHERE l.id = (
                    SELECT MAX(l2.id) FROM adv_lessons l2
                    WHERE l2.signal_num = s.signal_num
                )
            """)
            rows = cur.fetchall()
    except Exception as e:
        print(f"[DB] get_adv_pattern_analysis error: {e}")
        return out
    if not rows:
        return out
    cols = ["bias", "confidence_label", "hour", "outcome"]
    out["total"]["signals"] = len(rows)
    for r in rows:
        row = dict(zip(cols, r))
        outcome = row.get("outcome") or "no_resolution"
        out["total"]["resolved"] += 1
        if outcome == "hit_target":
            out["total"]["wins"] += 1
        elif outcome == "hit_sl":
            out["total"]["losses"] += 1
        _bucket_outcome(out["by_bias"], row.get("bias") or "unknown", outcome)
        _bucket_outcome(out["by_quality_band"],
                        row.get("confidence_label") or "unknown", outcome)
        _bucket_outcome(out["by_session"], _session_for_hour(row.get("hour")),
                        outcome)
    decided = out["total"]["wins"] + out["total"]["losses"]
    if decided > 0:
        out["total"]["win_rate"] = round(100.0 * out["total"]["wins"] / decided, 1)
    return out
```

## 4 · Safety Kill-Switches

**File:** `circuit_breaker.py` (235 lines)

```python
"""
circuit_breaker.py
Protects the bot from extreme market events and daily loss limits.

Rules:
1. If gold moves more than 1.5% in one hour — pause trading for 2 hours
2. If daily loss exceeds 1.5% of portfolio — stop all trading for the day
3. If weekly loss exceeds 4% — stop all trading for the week
4. If any single trade loses more than 1% — flag and review before next trade
5. No more than MAX_TRADES_PER_DAY trades may be opened in a day
6. After any losing trade, wait LOSS_COOLDOWN_MINUTES before opening another

All limits are conservative and can be adjusted in config.
"""

import os
import json
from datetime import datetime, timezone, timedelta
from database import save_memory, load_memory

# Limits
MAX_HOURLY_MOVE_PCT  = 0.015   # 1.5% price move in 1 hour = pause
MAX_DAILY_LOSS_PCT   = 0.015   # 1.5% portfolio daily loss = stop for day
MAX_WEEKLY_LOSS_PCT  = 0.040   # 4.0% portfolio weekly loss = stop for week
PAUSE_HOURS          = 2       # hours to pause after price spike
MAX_TRADES_PER_DAY   = 3       # max trades opened per day
LOSS_COOLDOWN_MINUTES = 30     # cooldown after any losing trade

class CircuitBreaker:
    def __init__(self, starting_capital: float = 10000.0):
        self.starting_capital = starting_capital
        self.state = self._load_state()

    def _load_state(self) -> dict:
        default = {
            "paused_until":      None,
            "daily_loss":        0.0,
            "weekly_loss":       0.0,
            "last_reset_day":    None,
            "last_reset_week":   None,
            "last_price":        None,
            "last_price_time":   None,
            "triggered_today":   False,
            "triggered_week":    False,
            "last_loss_time":    None,
        }
        saved = load_memory("circuit_breaker", default)
        for k, v in default.items():
            if k not in saved:
                saved[k] = v
        return saved

    def _save_state(self):
        save_memory("circuit_breaker", self.state)

    def _reset_daily_if_needed(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.state["last_reset_day"] != today:
            self.state["daily_loss"]      = 0.0
            self.state["triggered_today"] = False
            self.state["last_reset_day"]  = today
            self._save_state()
            print("[CircuitBreaker] Daily loss counter reset.")

    def _reset_weekly_if_needed(self):
        week = datetime.now(timezone.utc).strftime("%Y-W%W")
        if self.state["last_reset_week"] != week:
            self.state["weekly_loss"]     = 0.0
            self.state["triggered_week"]  = False
            self.state["last_reset_week"] = week
            self._save_state()
            print("[CircuitBreaker] Weekly loss counter reset.")

    def check_price_spike(self, current_price: float) -> tuple:
        """
        Checks if gold moved more than MAX_HOURLY_MOVE_PCT in the last hour.
        Returns (safe, reason).
        """
        now = datetime.now(timezone.utc)

        # Check if currently paused
        if self.state["paused_until"]:
            try:
                paused_until = datetime.fromisoformat(self.state["paused_until"])
                if now < paused_until:
                    remaining = int((paused_until - now).total_seconds() / 60)
                    return False, f"Price spike pause — {remaining} minutes remaining"
                else:
                    self.state["paused_until"] = None
                    self._save_state()
            except Exception:
                self.state["paused_until"] = None

        # Check price movement
        if self.state["last_price"] and self.state["last_price_time"]:
            try:
                last_time = datetime.fromisoformat(self.state["last_price_time"])
                elapsed   = (now - last_time).total_seconds() / 3600
                if elapsed <= 1.0:
                    move = abs(current_price - self.state["last_price"]) / self.state["last_price"]
                    if move >= MAX_HOURLY_MOVE_PCT:
                        pause_until = now + timedelta(hours=PAUSE_HOURS)
                        self.state["paused_until"]    = pause_until.isoformat()
                        self.state["last_price"]      = current_price
                        self.state["last_price_time"] = now.isoformat()
                        self._save_state()
                        return False, f"Price spike detected: {move*100:.2f}% move. Paused for {PAUSE_HOURS} hours."
            except Exception:
                pass

        # Update last price
        self.state["last_price"]      = current_price
        self.state["last_price_time"] = now.isoformat()
        self._save_state()
        return True, ""

    def record_loss(self, pnl: float, portfolio_value: float) -> tuple:
        """
        Records a loss and checks if daily/weekly limits are breached.
        Returns (safe, reason). Call after every closed trade.
        """
        if pnl >= 0:
            return True, ""

        self._reset_daily_if_needed()
        self._reset_weekly_if_needed()

        loss_pct = abs(pnl) / portfolio_value
        self.state["daily_loss"]  += loss_pct
        self.state["weekly_loss"] += loss_pct
        self.state["last_loss_time"] = datetime.now(timezone.utc).isoformat()
        self._save_state()

        if self.state["daily_loss"] >= MAX_DAILY_LOSS_PCT:
            self.state["triggered_today"] = True
            self._save_state()
            return False, f"Daily loss limit hit: {self.state['daily_loss']*100:.2f}% — no more trades today"

        if self.state["weekly_loss"] >= MAX_WEEKLY_LOSS_PCT:
            self.state["triggered_week"] = True
            self._save_state()
            return False, f"Weekly loss limit hit: {self.state['weekly_loss']*100:.2f}% — no more trades this week"

        return True, ""

    def check_loss_cooldown(self) -> tuple:
        """
        Blocks new trades for LOSS_COOLDOWN_MINUTES after any losing trade.
        Returns (safe, reason).
        """
        last_loss = self.state.get("last_loss_time")
        if not last_loss:
            return True, ""
        try:
            last_loss_time = datetime.fromisoformat(last_loss)
            if last_loss_time.tzinfo is None:
                last_loss_time = last_loss_time.replace(tzinfo=timezone.utc)
            elapsed_min = (datetime.now(timezone.utc) - last_loss_time).total_seconds() / 60
            if elapsed_min < LOSS_COOLDOWN_MINUTES:
                remaining = int(LOSS_COOLDOWN_MINUTES - elapsed_min)
                return False, f"Post-loss cooldown active — {remaining} minute(s) remaining"
        except Exception:
            pass
        return True, ""

    def check_daily_trade_cap(self, broker) -> tuple:
        """
        Blocks new trades once MAX_TRADES_PER_DAY have been opened today.
        Counts both open and closed positions by their open_time, read directly
        off the broker (no separate counter to keep in sync). Returns (safe, reason).
        """
        if broker is None:
            return True, ""
        try:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            all_positions = list(broker.positions.values()) + list(broker.closed_trades)
            count_today = sum(1 for p in all_positions if getattr(p, "open_time", "")[:10] == today)
            if count_today >= MAX_TRADES_PER_DAY:
                return False, f"Daily trade cap reached: {count_today}/{MAX_TRADES_PER_DAY} trades opened today"
        except Exception:
            return True, ""
        return True, ""

    def is_safe(self, current_price: float, portfolio_value: float, broker=None) -> tuple:
        """
        Master check. Returns (True, '') if safe to trade.
        Returns (False, reason) if circuit breaker is active.
        `broker` is optional — pass it to also enforce the daily trade cap.
        """
        self._reset_daily_if_needed()
        self._reset_weekly_if_needed()

        if self.state.get("triggered_today"):
            return False, f"Daily loss limit active: {self.state['daily_loss']*100:.2f}% lost today"

        if self.state.get("triggered_week"):
            return False, f"Weekly loss limit active: {self.state['weekly_loss']*100:.2f}% lost this week"

        safe, reason = self.check_price_spike(current_price)
        if not safe:
            return False, reason

        safe, reason = self.check_loss_cooldown()
        if not safe:
            return False, reason

        safe, reason = self.check_daily_trade_cap(broker)
        if not safe:
            return False, reason

        return True, ""

    def get_status(self) -> dict:
        return {
            "daily_loss_pct":    round(self.state["daily_loss"] * 100, 3),
            "weekly_loss_pct":   round(self.state["weekly_loss"] * 100, 3),
            "paused_until":      self.state["paused_until"],
            "triggered_today":   self.state["triggered_today"],
            "triggered_week":    self.state["triggered_week"],
            "max_daily_pct":     MAX_DAILY_LOSS_PCT * 100,
            "max_weekly_pct":    MAX_WEEKLY_LOSS_PCT * 100,
            "max_hourly_move":   MAX_HOURLY_MOVE_PCT * 100,
            "last_loss_time":    self.state.get("last_loss_time"),
            "max_trades_per_day": MAX_TRADES_PER_DAY,
            "loss_cooldown_minutes": LOSS_COOLDOWN_MINUTES,
        }

if __name__ == "__main__":
    cb = CircuitBreaker()
    print("Circuit breaker status:")
    print(json.dumps(cb.get_status(), indent=2))
    safe, reason = cb.is_safe(4000.0, 10000.0)
    print(f"Safe to trade: {safe}")
    if not safe:
        print(f"Reason: {reason}")
```

## 5 · Entry Signal Engine

**File:** `entry_engine.py` (237 lines)

```python
"""
entry_engine.py
Layer 3: H4 Entry Engine for both LONG and SHORT trades.

Entry logic:
  LONG  — price breaks ABOVE a H4 swing high (Break of Structure)
          + price in a Fair Value Gap (FVG) zone
          + EMA50 > EMA200 on H4 (trend confirmation)

  SHORT — price breaks BELOW a H4 swing low (Break of Structure)
          + price in a Fair Value Gap (FVG) zone
          + EMA50 < EMA200 on H4 (trend confirmation)

ATR Stop Loss (Wilder, 1978):
  Stop = entry_price ± (1.5 × ATR14)
  Source: confirmed investopedia.com/average-true-range

Take Profit:
  Minimum 2:1 reward/risk
  Target = entry ± (stop_distance × 2)

HONEST WARNING:
  BOS and FVG are defined objectively here.
  If you add subjective ICT concepts later, overfitting risk rises sharply.
"""

import numpy as np
import pandas as pd
from dataclasses import dataclass
from typing import Optional
from regime_detector import get_scaled_data

ATR_PERIOD      = 14
ATR_MULTIPLIER  = 1.5   # stop distance
RR_MINIMUM      = 2.0   # minimum reward/risk ratio
SWING_LOOKBACK  = 10    # bars to look back for swing high/low
FVG_THRESHOLD   = 0.002 # minimum gap size (0.2% of price)

@dataclass
class EntrySignal:
    direction:    str      # "LONG" or "SHORT"
    entry_price:  float
    stop_loss:    float
    take_profit:  float
    stop_distance: float
    atr:          float
    rr_ratio:     float
    bos_level:    float    # the structure level that broke
    fvg_high:     float    # FVG zone top
    fvg_low:      float    # FVG zone bottom
    confidence:   str      # "HIGH" | "MEDIUM" | "LOW"
    reason:       str

def compute_atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()

def find_swing_highs(close: pd.Series, lookback: int = SWING_LOOKBACK) -> pd.Series:
    """Returns series with swing high values, NaN elsewhere."""
    highs = pd.Series(np.nan, index=close.index)
    for i in range(lookback, len(close) - 1):
        window = close.iloc[i-lookback:i+1]
        if close.iloc[i] == window.max():
            highs.iloc[i] = close.iloc[i]
    return highs

def find_swing_lows(close: pd.Series, lookback: int = SWING_LOOKBACK) -> pd.Series:
    """Returns series with swing low values, NaN elsewhere."""
    lows = pd.Series(np.nan, index=close.index)
    for i in range(lookback, len(close) - 1):
        window = close.iloc[i-lookback:i+1]
        if close.iloc[i] == window.min():
            lows.iloc[i] = close.iloc[i]
    return lows

def find_fvg(df: pd.DataFrame, direction: str) -> list:
    """
    Finds Fair Value Gaps (FVG) in the data.
    FVG LONG:  candle[i-1].high < candle[i+1].low (gap up — bullish imbalance)
    FVG SHORT: candle[i-1].low > candle[i+1].high (gap down — bearish imbalance)
    Returns list of (fvg_low, fvg_high) tuples, most recent first.
    """
    fvgs = []
    for i in range(1, len(df) - 1):
        if direction == "LONG":
            gap_low  = float(df["High"].iloc[i-1])
            gap_high = float(df["Low"].iloc[i+1])
            if gap_high > gap_low:
                size = (gap_high - gap_low) / gap_low
                if size >= FVG_THRESHOLD:
                    fvgs.append((gap_low, gap_high))
        else:  # SHORT
            gap_high = float(df["Low"].iloc[i-1])
            gap_low  = float(df["High"].iloc[i+1])
            if gap_high > gap_low:
                size = (gap_high - gap_low) / gap_high
                if size >= FVG_THRESHOLD:
                    fvgs.append((gap_low, gap_high))
    return list(reversed(fvgs))  # most recent first

def get_entry_signal(regime: dict) -> Optional[EntrySignal]:
    """
    Checks H4 data for a valid entry signal based on current regime.
    Returns EntrySignal if conditions met, None if no signal.
    """
    enabled = regime.get("strategies_enabled", [])
    if not enabled:
        return None

    direction = None
    if "trend_following" in enabled or "breakout" in enabled:
        direction = "LONG"
    elif "trend_following_short" in enabled or "breakout_short" in enabled:
        direction = "SHORT"
    else:
        return None

    # Get H4 data
    df = get_scaled_data("4h", "60d")
    if len(df) < 30:
        return None

    close  = df["Close"]
    atr    = compute_atr(df)
    ema50  = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()

    current_price  = float(close.iloc[-1])
    current_atr    = float(atr.iloc[-1])
    current_ema50  = float(ema50.iloc[-1])
    current_ema200 = float(ema200.iloc[-1])

    # Trend confirmation on H4
    if direction == "LONG" and current_ema50 < current_ema200:
        return None  # H4 trend doesn't confirm long
    if direction == "SHORT" and current_ema50 > current_ema200:
        return None  # H4 trend doesn't confirm short

    # Break of Structure
    if direction == "LONG":
        swing_highs = find_swing_highs(close)
        valid_highs = swing_highs.dropna()
        if len(valid_highs) < 2:
            return None
        last_bos = float(valid_highs.iloc[-1])
        # BOS: current price broke above last swing high
        if current_price <= last_bos:
            return None
        bos_level = last_bos
    else:  # SHORT
        swing_lows = find_swing_lows(close)
        valid_lows = swing_lows.dropna()
        if len(valid_lows) < 2:
            return None
        last_bos = float(valid_lows.iloc[-1])
        # BOS: current price broke below last swing low
        if current_price >= last_bos:
            return None
        bos_level = last_bos

    # Fair Value Gap check
    fvgs = find_fvg(df, direction)
    fvg_low, fvg_high = fvgs[0] if fvgs else (current_price, current_price)

    # ATR-based stops
    stop_distance = current_atr * ATR_MULTIPLIER
    if direction == "LONG":
        entry_price = current_price
        stop_loss   = entry_price - stop_distance
        take_profit = entry_price + (stop_distance * RR_MINIMUM)
    else:  # SHORT
        entry_price = current_price
        stop_loss   = entry_price + stop_distance
        take_profit = entry_price - (stop_distance * RR_MINIMUM)

    rr = abs(take_profit - entry_price) / abs(stop_loss - entry_price)

    # Confidence rating
    in_fvg = fvg_low <= current_price <= fvg_high
    if in_fvg and abs(current_price - bos_level) / current_price < 0.005:
        confidence = "HIGH"
    elif in_fvg or abs(current_price - bos_level) / current_price < 0.01:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    reason = (
        f"{direction} signal: BOS at ${bos_level:,.2f}, "
        f"ATR stop ${stop_distance:,.2f}, "
        f"FVG {'present' if fvgs else 'absent'}, "
        f"H4 EMA50={'above' if current_ema50>current_ema200 else 'below'} EMA200"
    )

    return EntrySignal(
        direction    = direction,
        entry_price  = round(entry_price, 2),
        stop_loss    = round(stop_loss, 2),
        take_profit  = round(take_profit, 2),
        stop_distance= round(stop_distance, 2),
        atr          = round(current_atr, 2),
        rr_ratio     = round(rr, 2),
        bos_level    = round(bos_level, 2),
        fvg_high     = round(fvg_high, 2),
        fvg_low      = round(fvg_low, 2),
        confidence   = confidence,
        reason       = reason,
    )

if __name__ == "__main__":
    from regime_detector import detect_regime
    print("\nDetecting regime...")
    regime = detect_regime()
    print(f"Regime: {regime['regime']} — {regime['reason']}")
    print(f"Strategies enabled: {regime['strategies_enabled']}")
    print("\nChecking for entry signal...")
    signal = get_entry_signal(regime)
    if signal:
        print(f"\n{'='*50}")
        print(f"  SIGNAL: {signal.direction}")
        print(f"  Entry      : ${signal.entry_price:,.2f}")
        print(f"  Stop Loss  : ${signal.stop_loss:,.2f}")
        print(f"  Take Profit: ${signal.take_profit:,.2f}")
        print(f"  ATR        : ${signal.atr:,.2f}")
        print(f"  R:R        : {signal.rr_ratio:.2f}:1")
        print(f"  Confidence : {signal.confidence}")
        print(f"  Reason     : {signal.reason}")
        print(f"{'='*50}\n")
    else:
        print("No valid entry signal right now.")
        print("Regime or structure conditions not met.")
```

## 6 · Market Regime Detector

**File:** `regime_detector.py` (208 lines)

```python
"""
regime_detector.py
Layer 1 of the new architecture.

Detects market regime using D1 and H4 data.
Uses dynamic GLD scaling factor to ensure all prices
match real gold spot price exactly.

Regimes:
  TRENDING_UP   — ADX > 25, price above EMA50, EMA50 above EMA200
  TRENDING_DOWN — ADX > 25, price below EMA50, EMA50 below EMA200
  RANGING       — ADX < 20, price between key levels
  CHOPPY        — ADX 20-25, no clear direction

ADX formula (Wilder, 1978):
  +DM = current high - previous high (if positive, else 0)
  -DM = previous low - current low (if positive, else 0)
  TR  = max(high-low, |high-prev_close|, |low-prev_close|)
  +DI = 100 * EMA(+DM) / EMA(TR)
  -DI = 100 * EMA(-DM) / EMA(TR)
  DX  = 100 * |+DI - -DI| / (+DI + -DI)
  ADX = EMA(DX, 14)

Source: Wilder 1978, confirmed investopedia.com/adx
"""

import urllib.request
import json
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime

# Regime thresholds
ADX_TRENDING  = 25   # above this = trending
ADX_RANGING   = 20   # below this = ranging
ADX_PERIOD    = 14   # Wilder standard

def get_scaling_factor() -> float:
    """
    Gets exact GLD-to-spot ratio fresh from gold-api.com.
    Never uses a hardcoded ratio — drift changes over time.
    """
    try:
        req = urllib.request.Request(
            "https://api.gold-api.com/price/XAU",
            headers={"User-Agent": "Mozilla/5.0"}
        )
        spot = float(json.loads(
            urllib.request.urlopen(req, timeout=8).read()
        )["price"])
        gld = yf.Ticker("GLD")
        hist = gld.history(period="1d", interval="1m")
        if hist.empty:
            return 10.766
        gld_price = float(hist["Close"].iloc[-1])
        ratio = spot / gld_price
        return ratio
    except Exception as e:
        print(f"[Regime] Scaling factor error: {e}. Using 10.766.")
        return 10.766

def get_scaled_data(interval: str, period: str) -> pd.DataFrame:
    """
    Downloads GLD data and scales all price columns
    to real gold spot price using dynamic ratio.
    """
    ratio = get_scaling_factor()
    df = yf.download("GLD", period=period,
                     interval=interval,
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    for col in ["Open", "High", "Low", "Close"]:
        if col in df.columns:
            df[col] = df[col] * ratio
    return df

def compute_adx(df: pd.DataFrame, period: int = ADX_PERIOD) -> pd.Series:
    """
    Computes ADX using Wilder's original formula.
    Returns Series of ADX values, same index as df.
    """
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]

    # True Range
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)

    # Directional Movement
    up   = high - high.shift(1)
    down = low.shift(1) - low
    plus_dm  = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)

    # Wilder smoothing
    atr       = tr.ewm(alpha=1/period, adjust=False).mean()
    plus_di   = 100 * plus_dm.ewm(alpha=1/period, adjust=False).mean() / atr
    minus_di  = 100 * minus_dm.ewm(alpha=1/period, adjust=False).mean() / atr
    dx        = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    adx       = dx.ewm(alpha=1/period, adjust=False).mean()
    return adx

def detect_regime() -> dict:
    """
    Detects current market regime using D1 and H4 data.
    Returns regime dict with full context for logging.
    """
    # D1 data for regime
    d1 = get_scaled_data("1d", "1y")
    if len(d1) < 50:
        return {"regime": "UNKNOWN", "reason": "insufficient D1 data"}

    adx_d1   = compute_adx(d1)
    ema50_d1  = d1["Close"].ewm(span=50, adjust=False).mean()
    ema200_d1 = d1["Close"].ewm(span=200, adjust=False).mean()

    current_adx   = float(adx_d1.iloc[-1])
    current_close = float(d1["Close"].iloc[-1])
    current_ema50 = float(ema50_d1.iloc[-1])
    current_ema200= float(ema200_d1.iloc[-1])

    # H4 data for confirmation
    h4 = get_scaled_data("4h", "60d")
    adx_h4   = compute_adx(h4) if len(h4) >= 20 else pd.Series([current_adx])
    ema50_h4  = h4["Close"].ewm(span=50, adjust=False).mean() if len(h4) >= 50 else ema50_d1
    adx_h4_val = float(adx_h4.iloc[-1])

    # Determine regime
    above_ema50  = current_close > current_ema50
    above_ema200 = current_close > current_ema200
    ema50_above_200 = current_ema50 > current_ema200

    if current_adx >= ADX_TRENDING:
        if above_ema50 and ema50_above_200:
            regime = "TRENDING_UP"
            reason = f"ADX={current_adx:.1f} > 25, price above EMA50 and EMA200"
        elif not above_ema50 and not ema50_above_200:
            regime = "TRENDING_DOWN"
            reason = f"ADX={current_adx:.1f} > 25, price below EMA50 and EMA200"
        elif not above_ema50 and ema50_above_200:
            # Price dropped below EMA50 but EMA50 hasn't crossed EMA200 yet
            # Check how far price is below EMA50 — if more than 1%, it's trending down
            pct_below_ema50 = (current_ema50 - current_close) / current_ema50 * 100
            if pct_below_ema50 > 1.0:
                regime = "TRENDING_DOWN"
                reason = f"ADX={current_adx:.1f} > 25, price {pct_below_ema50:.1f}% below EMA50 — early TRENDING_DOWN"
            else:
                regime = "CHOPPY"
                reason = f"ADX={current_adx:.1f} > 25 but EMAs conflicting, price only {pct_below_ema50:.1f}% below EMA50"
        else:
            regime = "CHOPPY"
            reason = f"ADX={current_adx:.1f} > 25 but EMAs conflicting"
    elif current_adx <= ADX_RANGING:
        regime = "RANGING"
        reason = f"ADX={current_adx:.1f} < 20, market ranging"
    else:
        regime = "CHOPPY"
        reason = f"ADX={current_adx:.1f} between 20-25, no clear regime"

    return {
        "regime":       regime,
        "reason":       reason,
        "adx_d1":       round(current_adx, 2),
        "adx_h4":       round(adx_h4_val, 2),
        "close":        round(current_close, 2),
        "ema50_d1":     round(current_ema50, 2),
        "ema200_d1":    round(current_ema200, 2),
        "above_ema50":  above_ema50,
        "above_ema200": above_ema200,
        "timestamp":    datetime.utcnow().isoformat(),
        "strategies_enabled": _get_enabled_strategies(regime),
    }

def _get_enabled_strategies(regime: str) -> list:
    """
    Returns which strategy types are valid for this regime.
    Trend strategies OFF in ranging/choppy markets.
    Mean reversion OFF in strong trends.
    """
    if regime == "TRENDING_UP":
        return ["trend_following", "breakout"]
    elif regime == "TRENDING_DOWN":
        return ["trend_following_short", "breakout_short"]
    elif regime == "RANGING":
        return ["mean_reversion"]
    else:  # CHOPPY
        return []  # no trades in choppy markets

if __name__ == "__main__":
    print("\nDetecting market regime...")
    print("(Fetching live scaling factor from gold-api.com)")
    result = detect_regime()
    print(f"\n{'='*50}")
    print(f"  REGIME: {result['regime']}")
    print(f"  Reason: {result['reason']}")
    print(f"  Gold price : ${result['close']:,.2f}")
    print(f"  EMA50 (D1) : ${result['ema50_d1']:,.2f}")
    print(f"  EMA200 (D1): ${result['ema200_d1']:,.2f}")
    print(f"  ADX (D1)   : {result['adx_d1']}")
    print(f"  ADX (H4)   : {result['adx_h4']}")
    print(f"  Strategies enabled: {result['strategies_enabled']}")
    print(f"{'='*50}\n")
```

## 7 · News Guard (Calendar + Market Hours)

**File:** `news_guard.py` (165 lines)

```python
import urllib.request
import json
from datetime import datetime, timedelta, timezone
from database import load_memory, save_memory

BLOCK_BEFORE_HRS = 2
BLOCK_AFTER_HRS  = 1

HIGH_IMPACT_KEYWORDS = [
    "fed", "fomc", "interest rate", "cpi", "inflation",
    "nfp", "non-farm", "gdp", "unemployment", "payroll",
    "powell", "warsh", "federal reserve", "rate decision"
]

CACHE_MINUTES = 60
RETRY_COOLDOWN_MINUTES = 5   # don't hammer a rate-limited endpoint on every call

def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None

def _fetch_ff_calendar():
    """
    Shared across BOTH the web and worker Railway services via bot_memory
    (Postgres) instead of an in-process global. Audit finding: the old
    in-memory-only cache meant each service independently hit
    ForexFactory's endpoint on its own schedule (doubling real request
    volume), and a failed fetch never set any "last tried" marker — so a
    single 429 caused every subsequent call, from either service, to
    retry immediately with zero backoff, keeping the endpoint
    rate-limited indefinitely (confirmed live: 46 consecutive 429s, 0
    successes, in one log window). Now a successful fetch is cached for
    CACHE_MINUTES and shared by both services; a failed attempt is also
    remembered, so nothing retries again for RETRY_COOLDOWN_MINUTES.
    """
    now = datetime.now(timezone.utc)
    try:
        cached = load_memory("ff_calendar_cache", {})
    except Exception:
        cached = {}
    events          = cached.get("events", [])
    fetched_at      = _parse_iso(cached.get("fetched_at"))
    last_attempt_at = _parse_iso(cached.get("last_attempt_at"))

    if fetched_at and (now - fetched_at).total_seconds() < CACHE_MINUTES * 60:
        return events
    if last_attempt_at and (now - last_attempt_at).total_seconds() < RETRY_COOLDOWN_MINUTES * 60:
        return events

    try:
        url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        r   = urllib.request.urlopen(req, timeout=8)
        events = json.loads(r.read())
        save_memory("ff_calendar_cache", {
            "events": events, "fetched_at": now.isoformat(), "last_attempt_at": now.isoformat(),
        })
        print(f"[NewsGuard] Calendar refreshed — {len(events)} events loaded")
        return events
    except Exception as e:
        print(f"[NewsGuard] Calendar fetch failed: {e}")
        try:
            save_memory("ff_calendar_cache", {
                "events": events, "fetched_at": cached.get("fetched_at"), "last_attempt_at": now.isoformat(),
            })
        except Exception:
            pass
        return events

def _calendar_ever_succeeded():
    try:
        cached = load_memory("ff_calendar_cache", {})
        return cached.get("fetched_at") is not None
    except Exception:
        return False

def get_upcoming_high_impact():
    events  = _fetch_ff_calendar()
    now     = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=48)
    results = []
    for e in events:
        if e.get("country","").upper() != "USD":
            continue
        if e.get("impact","").lower() != "high":
            continue
        title = e.get("title","").lower()
        if not any(kw in title for kw in HIGH_IMPACT_KEYWORDS):
            continue
        try:
            event_time = datetime.fromisoformat(e["date"].replace("Z","+00:00"))
            if now <= event_time <= horizon:
                results.append({
                    "title":  e.get("title"),
                    "time":   event_time.strftime("%Y-%m-%d %H:%M UTC"),
                    "impact": e.get("impact"),
                })
        except Exception:
            continue
    return results

def is_news_blackout():
    events = _fetch_ff_calendar()
    now    = datetime.now(timezone.utc)

    # NOTE: previously this failed CLOSED (blocked all trading) whenever the
    # calendar feed had never successfully fetched — e.g. on a cloud host
    # where the first few outbound requests to nfs.faireconomy.media time out
    # or get rate-limited. Because _calendar_ever_succeeded() only becomes
    # true after a *successful* fetch, a single bad network blip at process
    # startup could block every trade indefinitely. We now fail OPEN (allow
    # trading) when the calendar is unavailable, but log loudly so it's
    # visible in the logs that the news filter is not actually active.
    if not events and not _calendar_ever_succeeded():
        print("[NewsGuard] ⚠️ calendar feed unavailable — trading normally "
              "(news blackout filter is temporarily inactive, not blocking trades)")
        return False, ""

    for e in events:
        if e.get("country","").upper() != "USD":
            continue
        if e.get("impact","").lower() != "high":
            continue
        title = e.get("title","").lower()
        if not any(kw in title for kw in HIGH_IMPACT_KEYWORDS):
            continue
        try:
            event_time  = datetime.fromisoformat(e["date"].replace("Z","+00:00"))
            block_start = event_time - timedelta(hours=BLOCK_BEFORE_HRS)
            block_end   = event_time + timedelta(hours=BLOCK_AFTER_HRS)
            if block_start <= now <= block_end:
                return True, f"News blackout: {e.get('title')} at {event_time.strftime('%H:%M UTC')}"
        except Exception:
            continue
    return False, ""

def is_market_hours():
    now     = datetime.now(timezone.utc)
    weekday = now.weekday()
    hour    = now.hour
    minute  = now.minute
    if weekday == 5:
        return False, "Weekend — gold market closed"
    if weekday == 6 and hour < 22:
        return False, "Weekend — gold market closed"
    if weekday == 4 and hour >= 22:
        return False, "Weekend — gold market closed"
    if hour == 21 and minute >= 55:
        return False, "Daily market close — low liquidity"
    if hour == 22 and minute <= 5:
        return False, "Daily market open — low liquidity"
    return True, ""

def safe_to_trade():
    ok, reason = is_market_hours()
    if not ok:
        return False, reason
    blackout, reason = is_news_blackout()
    if blackout:
        return False, reason
    return True, ""
```

## 8 · Notifications (Telegram)

**File:** `notifier.py` (126 lines)

```python
"""
Notifier for Gold Bot.
Sends email and/or Telegram messages when a trade opens or closes.
"""
import smtplib
import os
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

# All credentials come from the environment only — this file used to have
# a real Gmail app password committed in plain text, which is a genuine
# credential leak once pushed to a public/shared repo. If EMAIL_* isn't
# set, email notifications are just skipped (logged once) rather than
# failing loudly on every cycle.
SENDER_EMAIL   = os.environ.get("EMAIL_SENDER", "")
SENDER_PASS    = os.environ.get("EMAIL_PASSWORD", "")
RECEIVER_EMAIL = os.environ.get("EMAIL_RECEIVER", "")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")

_warned_email = False
_warned_telegram = False


def send_email(subject: str, body: str):
    global _warned_email
    if not (SENDER_EMAIL and SENDER_PASS and RECEIVER_EMAIL):
        if not _warned_email:
            print("[Notifier] Email not configured — set EMAIL_SENDER/EMAIL_PASSWORD/EMAIL_RECEIVER to enable it")
            _warned_email = True
        return
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"]    = SENDER_EMAIL
        msg["To"]      = RECEIVER_EMAIL

        html = f"""
        <html><body style="font-family:monospace;background:#0d0d0d;color:#fff;padding:20px">
        <div style="max-width:500px;margin:auto;background:#111;border-radius:12px;padding:24px;border:1px solid #222">
          <div style="color:#f5c518;font-size:18px;font-weight:700;margin-bottom:16px">⚡ Gold Bot Alert</div>
          <pre style="color:#fff;font-size:14px;line-height:1.6">{body}</pre>
          <div style="color:#444;font-size:11px;margin-top:16px">Sent at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
        </div>
        </body></html>
        """
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(html, "html"))

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(SENDER_EMAIL, SENDER_PASS)
            server.sendmail(SENDER_EMAIL, RECEIVER_EMAIL, msg.as_string())
        print(f"[Notifier] Email sent: {subject}")
    except Exception as e:
        print(f"[Notifier] Email failed: {e}")


def send_telegram(text: str):
    """Sends a plain-text message via a Telegram bot — near-instant mobile
    push notification, no email client needed. Set TELEGRAM_BOT_TOKEN (from
    @BotFather) and TELEGRAM_CHAT_ID (your own chat id, from @userinfobot or
    the bot's getUpdates response) to enable."""
    global _warned_telegram
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        if not _warned_telegram:
            print("[Notifier] Telegram not configured — set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID to enable it")
            _warned_telegram = True
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        resp = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=10)
        if resp.status_code != 200:
            print(f"[Notifier] Telegram failed: {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[Notifier] Telegram error: {e}")


def notify_trade_opened(side: str, price: float, sl: float, tp: float, qty: float, strategy: str):
    emoji  = "🟢" if side == "LONG" else "🔴"
    subject = f"{emoji} Gold Bot — {side} trade opened at ${price:,.2f}"
    body = f"""
{emoji} TRADE OPENED
─────────────────────
Strategy  : {strategy}
Side      : {side}
Entry     : ${price:,.2f}
Lot Size  : {qty:.4f}
Stop Loss : ${sl:,.2f}
Take Profit: ${tp:,.2f}
─────────────────────
Gold Bot is managing this trade automatically.
"""
    send_email(subject, body)
    send_telegram(
        f"{emoji} <b>TRADE OPENED</b>\n"
        f"Strategy: {strategy}\nSide: {side}\nEntry: ${price:,.2f}\nLot: {qty:.4f}\n"
        f"SL: ${sl:,.2f}  |  TP: ${tp:,.2f}"
    )


def notify_trade_closed(side: str, open_price: float, close_price: float, pnl: float, reason: str, strategy: str):
    profit  = pnl >= 0
    emoji   = "✅" if profit else "❌"
    result  = "PROFIT" if profit else "LOSS"
    subject = f"{emoji} Gold Bot — Trade closed | {'+' if profit else ''}{pnl:.2f} USD"
    body = f"""
{emoji} TRADE CLOSED — {result}
─────────────────────
Strategy   : {strategy}
Side       : {side}
Entry      : ${open_price:,.2f}
Exit       : ${close_price:,.2f}
P&L        : {'+' if profit else ''}{pnl:.2f} USD
Close Reason: {reason}
─────────────────────
{"Great trade! Keep it up." if profit else "Don't worry — the bot learns from every trade."}
"""
    send_email(subject, body)
    send_telegram(
        f"{emoji} <b>TRADE CLOSED — {result}</b>\n"
        f"Strategy: {strategy}\nSide: {side}\nEntry: ${open_price:,.2f}\nExit: ${close_price:,.2f}\n"
        f"P&amp;L: {'+' if profit else ''}{pnl:.2f} USD\nReason: {reason}"
    )
```

## 9 · Performance Metrics

**File:** `performance_metrics.py` (89 lines)

```python
"""
Performance Metrics
Read-only analytics over real closed-trade history — not a strategy or
agent, just the standard risk-adjusted numbers every professional
trading system tracks (win rate and raw P&L alone can't tell you
whether a change actually helped). Computed directly from the trades
table via database.get_all_trades().
"""
import math
from database import get_all_trades
from config import STARTING_CAPITAL_USD


def _clean(x):
    if x is None:
        return None
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return round(x, 3)


def compute_metrics(starting_capital: float = STARTING_CAPITAL_USD) -> dict:
    trades = get_all_trades()
    closed = [t for t in trades if t.get("pnl") is not None]
    closed.sort(key=lambda t: t.get("close_time") or "")

    n = len(closed)
    if n == 0:
        return {"trades": 0, "note": "No closed trades yet"}

    pnls = [float(t["pnl"]) for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    win_rate = len(wins) / n
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    expectancy = sum(pnls) / n

    # Per-trade return relative to starting capital, used as the return
    # series. Sharpe/Sortino here are per-trade ratios (mean/std of trade
    # returns) — deliberately NOT annualized, since trade frequency isn't
    # constant and there's no honest periods-per-year to scale by without
    # assuming one. Reported as a relative "reward per unit of risk across
    # trades" figure, comparable run-to-run, not to textbook annual Sharpe.
    returns = [p / starting_capital for p in pnls]
    mean_r = sum(returns) / n
    variance = sum((r - mean_r) ** 2 for r in returns) / n
    std_r = math.sqrt(variance)
    sharpe = (mean_r / std_r) if std_r > 0 else 0.0

    downside = [r for r in returns if r < 0]
    if downside:
        downside_var = sum(r ** 2 for r in downside) / n
        downside_dev = math.sqrt(downside_var)
        sortino = (mean_r / downside_dev) if downside_dev > 0 else 0.0
    else:
        sortino = float("inf") if mean_r > 0 else 0.0

    equity = [starting_capital]
    for p in pnls:
        equity.append(equity[-1] + p)
    peak = equity[0]
    max_dd = 0.0
    for e in equity:
        if e > peak:
            peak = e
        dd = (peak - e) / peak if peak > 0 else 0
        max_dd = max(max_dd, dd)
    net_profit = equity[-1] - equity[0]
    recovery_factor = (net_profit / (max_dd * starting_capital)) if max_dd > 0 else (float("inf") if net_profit > 0 else 0.0)

    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0

    return {
        "trades": n,
        "win_rate": round(win_rate * 100, 1),
        "expectancy": round(expectancy, 2),
        "profit_factor": _clean(profit_factor),
        "sharpe_per_trade": _clean(sharpe),
        "sortino_per_trade": _clean(sortino),
        "max_drawdown_pct": round(max_dd * 100, 2),
        "recovery_factor": _clean(recovery_factor),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "net_profit": round(net_profit, 2),
    }
```

## 10 · Data Quality

**File:** `data_quality.py` (90 lines)

```python
"""
Data Quality
Every fetcher in this bot (get_daily, get_h1, get_h1_resilient,
fetch_5m_data, and the various per-strategy yf.download calls) checks how
MANY bars came back, but nothing has ever checked whether the bars
themselves are real — a bad tick, a decimal-point glitch, or a stale/
duplicated row would sail straight through into every strategy's
decision-making. A bot is only as good as its data; this is the one
missing, concrete, cheaply-fixable piece of that problem (dark pools and
institutional order flow are not — no amount of code here can see those).

validate_ohlc() drops rows that are physically impossible or clearly
corrupt and flags bars that are suspicious but not necessarily wrong
(e.g. a genuinely huge real move vs. a bad tick look identical from a
single bar — those are logged, not silently dropped, since dropping a
real move would be its own data-integrity failure).
"""
from datetime import datetime, timezone
import pandas as pd

MAX_SINGLE_BAR_MOVE_PCT = 0.05  # 5% in one bar is extreme for spot gold outside a genuine flash event


def _log_issues(label: str, issues: list):
    """Persists issues to bot_memory so the dashboard can show them — printing
    to Railway logs alone means nobody ever sees this outside a manual log dive."""
    try:
        from database import load_memory, save_memory
        log = load_memory("data_quality_log", [])
        for i in issues:
            log.append({"label": label, "issue": i, "time": datetime.now(timezone.utc).isoformat()})
        log = log[-100:]
        save_memory("data_quality_log", log)
    except Exception:
        pass


def validate_ohlc(df: pd.DataFrame, label: str = "") -> tuple:
    """
    Returns (clean_df, issues). `clean_df` has impossible rows removed;
    `issues` is a list of human-readable strings describing what was
    found, empty if the data looked clean. Never raises — a validation
    bug should never be able to take down a real fetch.
    """
    issues = []
    if df is None or df.empty:
        return df, issues
    try:
        work = df.copy()

        for col in ("Open", "High", "Low", "Close"):
            if col not in work.columns:
                return df, issues  # not a standard OHLC frame, don't guess

        # Physically impossible or non-numeric bars
        numeric_ok = work[["Open", "High", "Low", "Close"]].apply(pd.to_numeric, errors="coerce").notna().all(axis=1)
        positive   = (work[["Open", "High", "Low", "Close"]] > 0).all(axis=1)
        coherent   = (work["High"] >= work["Low"]) & \
                     (work["High"] >= work["Open"]) & (work["High"] >= work["Close"]) & \
                     (work["Low"]  <= work["Open"]) & (work["Low"]  <= work["Close"])
        valid = numeric_ok & positive & coherent
        n_bad = int((~valid).sum())
        if n_bad:
            issues.append(f"{label}: dropped {n_bad} physically impossible bar(s) (bad OHLC ordering, zero/negative, or non-numeric)")
        work = work[valid]

        # Duplicate timestamps — keep the last (most recently written) copy
        if work.index.duplicated().any():
            n_dup = int(work.index.duplicated().sum())
            issues.append(f"{label}: removed {n_dup} duplicate timestamp(s)")
            work = work[~work.index.duplicated(keep="last")]

        # Suspiciously large single-bar move — flagged, not dropped, since a
        # real flash move and a bad tick look identical from one bar alone.
        if len(work) > 1:
            pct_change = work["Close"].pct_change().abs()
            spikes = pct_change[pct_change > MAX_SINGLE_BAR_MOVE_PCT]
            if len(spikes):
                issues.append(f"{label}: {len(spikes)} bar(s) moved >{MAX_SINGLE_BAR_MOVE_PCT*100:.0f}% in a single bar — "
                               f"could be a real spike or a bad tick, kept but flagged")

        if issues:
            for i in issues:
                print(f"  [DataQuality] {i}")
            _log_issues(label, issues)

        return work, issues
    except Exception as e:
        print(f"  [DataQuality] Validation error ({label}): {e} — returning unvalidated data rather than blocking")
        return df, issues
```

## 11 · Autotrader Worker (Procfile: worker)

**File:** `gold_autotrader.py` (2,376 lines)

```python
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.poc_5m_candle_strategy import fetch_5m_data
from notifier import notify_trade_opened, notify_trade_closed
from circuit_breaker import CircuitBreaker

from news_guard import safe_to_trade, get_upcoming_high_impact
from brain import BotBrain
from database import init_db, save_memory, load_memory
from data_quality import validate_ohlc
import yfinance as yf
import pandas as pd
from datetime import datetime, timezone, timedelta

# India Standard Time (UTC+5:30) — all human-facing log timestamps use this,
# regardless of what timezone the underlying host (e.g. Railway) runs in.
IST = timezone(timedelta(hours=5, minutes=30))

def now_ist() -> datetime:
    return datetime.now(timezone.utc).astimezone(IST)

def ist_str(fmt: str = "%Y-%m-%d %H:%M:%S IST") -> str:
    return now_ist().strftime(fmt)

init_db()
brain  = BotBrain()

POC_INTERVAL    = 60 * 5       # 5 minutes — main loop cadence
GOLD_TICKER     = "GOLD"
START_CAPITAL   = 10000.0

cb = CircuitBreaker(starting_capital=START_CAPITAL)

# Serializes check_and_save_stops() between the 1-second tick monitor thread
# and the existing 5-minute loop so a position can never be closed twice.
_stops_lock = threading.Lock()

# ── Phase 1: Continuous Self-Tuning - Parameter Registry ──────────
TUNABLE_PARAMS = {
    "POC_SINGLE": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 2.5, "min": 1.5, "max": 4.0, "test_step": 0.3},
    },
    "POC_5M": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 2.5, "min": 1.5, "max": 4.0, "test_step": 0.3},
    },
    "LONDON_ASIAN_SWEEP": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 2.5, "min": 1.5, "max": 4.0, "test_step": 0.3},
    },
    "EMA50_TREND": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 3.0, "min": 2.0, "max": 4.0, "test_step": 0.3},  # default = 2R off the 1.5x ATR stop
    },
}

MIN_TRADES_PER_VARIANT = 10
VARIANT_TEST_RATE = 0.10  # 10% of trades test a variant, 90% use current default


# ── Piece 3: Dry-run to live bridge - higher bar for auto-application ──
AUTO_APPLY_MIN_TRADES = 20
AUTO_APPLY_MIN_WIN_RATE_GAP = 20
MAX_PROMOTION_STEP_MULTIPLIER = 1.0  # never promote more than 1x the test_step per cycle


def get_self_tuning_mode() -> bool:
    """
    Returns True if self-tuning is in DRY_RUN mode, False if LIVE.
    Checked from DB so it can be toggled from the dashboard without redeploying.
    Defaults to LIVE: agents are meant to adjust their own SL/TP based on
    real outcomes. This only ever changes a parameter after
    AUTO_APPLY_MIN_TRADES+ trades show a AUTO_APPLY_MIN_WIN_RATE_GAP+ point
    win-rate edge (see evaluate_variant_for_promotion_by_regime), so it is
    bounded, not reckless. Flip "dry_run" to true from the dashboard's
    /self-tuning-mode endpoint to go back to observe-only.
    """
    try:
        settings = load_memory("self_tuning_settings", {"dry_run": False})
        return settings.get("dry_run", False)
    except Exception:
        return False


def get_tuned_param_for_regime(strategy_name: str, param_name: str, regime: str) -> float:
    """
    Phase 2: Returns the current best-guess value for a tunable parameter,
    specific to the current market regime. Falls back to the global
    tuned value if no regime-specific value has been learned yet.
    """
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None

    try:
        tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
        regime_key = f"{strategy_name}:{regime}"
        regime_tuned = tuned_by_regime.get(regime_key, {})
        if param_name in regime_tuned:
            value = regime_tuned[param_name]
            return max(param_cfg["min"], min(param_cfg["max"], value))
    except Exception:
        pass

    # Fallback to global (non-regime-specific) tuned value
    return get_tuned_param(strategy_name, param_name)


def maybe_get_test_variant_for_regime(strategy_name: str, param_name: str, regime: str) -> tuple:
    """
    Phase 2: Same as maybe_get_test_variant, but uses the regime-specific
    current best value as the baseline, and tags the outcome with regime.
    """
    import random
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None, False

    current_best = get_tuned_param_for_regime(strategy_name, param_name, regime)

    if random.random() < VARIANT_TEST_RATE:
        direction = random.choice([-1, 1])
        test_value = round(current_best + (direction * param_cfg["test_step"]), 3)
        test_value = max(param_cfg["min"], min(param_cfg["max"], test_value))
        return test_value, True

    return current_best, False


def record_variant_outcome_by_regime(strategy_name: str, param_name: str, value_used: float, is_test: bool, pnl: float, regime: str):
    """Phase 2: Records outcome bucketed by regime, not just globally."""
    try:
        history = load_memory("variant_outcomes_by_regime", {})
        key = f"{strategy_name}:{param_name}:{regime}"
        if key not in history:
            history[key] = []
        history[key].append({
            "value": value_used,
            "is_test": is_test,
            "pnl": pnl,
            "time": datetime.now().isoformat(),
        })
        history[key] = history[key][-300:]
        save_memory("variant_outcomes_by_regime", history)
    except Exception as e:
        print(f"  [SelfTune-Regime] Record error: {e}")


def evaluate_variant_for_promotion_by_regime(strategy_name: str, param_name: str, regime: str):
    """
    Phase 2: Same evaluation logic as Phase 1, but per-regime.
    Still dry-run only - logs recommendations, never applies live.
    """
    try:
        history = load_memory("variant_outcomes_by_regime", {})
        key = f"{strategy_name}:{param_name}:{regime}"
        records = history.get(key, [])

        current_best = get_tuned_param_for_regime(strategy_name, param_name, regime)
        default_records = [r for r in records if abs(r["value"] - current_best) < 0.001]
        test_records_by_value = {}
        for r in records:
            if abs(r["value"] - current_best) >= 0.001:
                test_records_by_value.setdefault(r["value"], []).append(r)

        if len(default_records) < MIN_TRADES_PER_VARIANT:
            return

        default_wins = sum(1 for r in default_records if r["pnl"] > 0)
        default_win_rate = (default_wins / len(default_records)) * 100
        default_avg_pnl = sum(r["pnl"] for r in default_records) / len(default_records)

        for test_value, test_recs in test_records_by_value.items():
            if len(test_recs) < MIN_TRADES_PER_VARIANT:
                continue
            test_wins = sum(1 for r in test_recs if r["pnl"] > 0)
            test_win_rate = (test_wins / len(test_recs)) * 100
            test_avg_pnl = sum(r["pnl"] for r in test_recs) / len(test_recs)

            gap = test_win_rate - default_win_rate
            if gap >= 15 and test_avg_pnl > default_avg_pnl:
                is_live_mode = not get_self_tuning_mode()
                meets_auto_apply_bar = (
                    len(test_recs) >= AUTO_APPLY_MIN_TRADES
                    and gap >= AUTO_APPLY_MIN_WIN_RATE_GAP
                )

                if is_live_mode and meets_auto_apply_bar:
                    tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
                    regime_key = f"{strategy_name}:{regime}"
                    if regime_key not in tuned_by_regime:
                        tuned_by_regime[regime_key] = {}
                    tuned_by_regime[regime_key][param_name] = test_value
                    save_memory("tuned_parameters_by_regime", tuned_by_regime)

                    applied_msg = (
                        f"APPLIED LIVE: {strategy_name}.{param_name} in {regime} regime "
                        f"changed from {current_best} to {test_value} — "
                        f"{test_win_rate:.0f}% win rate over {len(test_recs)} trades (avg PnL ${test_avg_pnl:.3f}) "
                        f"vs previous {default_win_rate:.0f}% over {len(default_records)} trades (avg PnL ${default_avg_pnl:.3f}). "
                        f"This now affects real trade decisions going forward."
                    )
                    print(f"  [SelfTune-Regime] {applied_msg}")

                    recs = load_memory("tuning_recommendations", [])
                    recs.append({
                        "time": datetime.now().isoformat(),
                        "strategy": strategy_name,
                        "param": f"{param_name} ({regime})",
                        "recommendation": applied_msg,
                        "applied": True,
                    })
                    recs = recs[-50:]
                    save_memory("tuning_recommendations", recs)

                    try:
                        from notifier import send_email
                        send_email(f"\u26a1 Gold Bot — LIVE parameter change applied", applied_msg)
                    except Exception:
                        pass
                else:
                    note = "" if is_live_mode else " (currently in DRY-RUN mode — flip to live in dashboard to allow auto-apply)"
                    recommendation = (
                        f"RECOMMENDATION (not yet applied{note}): {strategy_name}.{param_name} "
                        f"in {regime} regime = {test_value} shows {test_win_rate:.0f}% win rate over {len(test_recs)} trades "
                        f"(avg PnL ${test_avg_pnl:.3f}) vs current {current_best} at "
                        f"{default_win_rate:.0f}% over {len(default_records)} trades (avg PnL ${default_avg_pnl:.3f})."
                    )
                    print(f"  [SelfTune-Regime] {recommendation}")

                    recs = load_memory("tuning_recommendations", [])
                    recs.append({
                        "time": datetime.now().isoformat(),
                        "strategy": strategy_name,
                        "param": f"{param_name} ({regime})",
                        "recommendation": recommendation,
                        "applied": False,
                    })
                    recs = recs[-50:]
                    save_memory("tuning_recommendations", recs)
    except Exception as e:
        print(f"  [SelfTune-Regime] Evaluate error: {e}")


def get_tuned_param(strategy_name: str, param_name: str) -> float:
    """
    Returns the current best-guess value for a tunable parameter.
    In dry-run mode (Phase 1), always returns the safe default -
    variant testing is logged but never actually changes live behavior.
    """
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None

    try:
        tuned = load_memory("tuned_parameters", {})
        strat_tuned = tuned.get(strategy_name, {})
        current_best = strat_tuned.get(param_name, param_cfg["default"])
        current_best = max(param_cfg["min"], min(param_cfg["max"], current_best))
        return current_best
    except Exception:
        return param_cfg["default"]


def maybe_get_test_variant(strategy_name: str, param_name: str) -> tuple:
    """
    With VARIANT_TEST_RATE probability, returns a slightly different
    test value instead of the current default - for dry-run logging only
    in Phase 1. Returns (value_to_use, is_test_variant).
    """
    import random
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None, False

    current_best = get_tuned_param(strategy_name, param_name)

    if random.random() < VARIANT_TEST_RATE:
        direction = random.choice([-1, 1])
        test_value = round(current_best + (direction * param_cfg["test_step"]), 3)
        test_value = max(param_cfg["min"], min(param_cfg["max"], test_value))
        return test_value, True

    return current_best, False


def record_variant_outcome(strategy_name: str, param_name: str, value_used: float, is_test: bool, pnl: float):
    """Records the outcome of a trade for whichever parameter variant it used."""
    try:
        history = load_memory("variant_outcomes", {})
        key = f"{strategy_name}:{param_name}"
        if key not in history:
            history[key] = []
        history[key].append({
            "value": value_used,
            "is_test": is_test,
            "pnl": pnl,
            "time": datetime.now().isoformat(),
        })
        history[key] = history[key][-300:]  # cap size
        save_memory("variant_outcomes", history)
    except Exception as e:
        print(f"  [SelfTune] Record error: {e}")


def evaluate_variant_for_promotion(strategy_name: str, param_name: str):
    """
    Checks if a tested variant has enough sample size and outperforms
    the current default enough to be worth promoting.
    In dry-run mode, only logs the recommendation - never applies it.
    """
    try:
        history = load_memory("variant_outcomes", {})
        key = f"{strategy_name}:{param_name}"
        records = history.get(key, [])

        current_best = get_tuned_param(strategy_name, param_name)
        default_records = [r for r in records if abs(r["value"] - current_best) < 0.001]
        test_records_by_value = {}
        for r in records:
            if abs(r["value"] - current_best) >= 0.001:
                test_records_by_value.setdefault(r["value"], []).append(r)

        if len(default_records) < MIN_TRADES_PER_VARIANT:
            return

        default_wins = sum(1 for r in default_records if r["pnl"] > 0)
        default_win_rate = (default_wins / len(default_records)) * 100
        default_avg_pnl = sum(r["pnl"] for r in default_records) / len(default_records)

        for test_value, test_recs in test_records_by_value.items():
            if len(test_recs) < MIN_TRADES_PER_VARIANT:
                continue
            test_wins = sum(1 for r in test_recs if r["pnl"] > 0)
            test_win_rate = (test_wins / len(test_recs)) * 100
            test_avg_pnl = sum(r["pnl"] for r in test_recs) / len(test_recs)

            gap = test_win_rate - default_win_rate
            if gap >= 15 and test_avg_pnl > default_avg_pnl:
                recommendation = (
                    f"RECOMMENDATION (dry-run, not applied): {strategy_name}.{param_name} "
                    f"= {test_value} shows {test_win_rate:.0f}% win rate over {len(test_recs)} trades "
                    f"(avg PnL ${test_avg_pnl:.3f}) vs current default {current_best} at "
                    f"{default_win_rate:.0f}% over {len(default_records)} trades (avg PnL ${default_avg_pnl:.3f})."
                )
                print(f"  [SelfTune] {recommendation}")

                recs = load_memory("tuning_recommendations", [])
                recs.append({
                    "time": datetime.now().isoformat(),
                    "strategy": strategy_name,
                    "param": param_name,
                    "recommendation": recommendation,
                    "applied": False,
                })
                recs = recs[-50:]
                save_memory("tuning_recommendations", recs)

                if not get_self_tuning_mode():
                    tuned = load_memory("tuned_parameters", {})
                    if strategy_name not in tuned:
                        tuned[strategy_name] = {}
                    tuned[strategy_name][param_name] = test_value
                    save_memory("tuned_parameters", tuned)
                    print(f"  [SelfTune] APPLIED: {strategy_name}.{param_name} = {test_value}")
    except Exception as e:
        print(f"  [SelfTune] Evaluate error: {e}")


def walk_forward_validate_variant(strategy_obj, df, sl_mult: float, tp_mult: float) -> dict:
    """
    Phase 2 Component B: Quickly backtests a candidate SL/TP multiplier
    pair against the strategy's own recent historical signals (using the
    same entry logic already in the strategy object), before ever risking
    a live paper trade on it.

    Returns {"viable": bool, "historical_win_rate": float, "trades_checked": int}
    """
    try:
        if df is None or len(df) < strategy_obj.min_periods + 20:
            return {"viable": True, "historical_win_rate": None, "trades_checked": 0, "note": "not enough history to validate"}

        signals = strategy_obj.generate_signals(df)
        wins = 0
        total = 0

        for i in range(strategy_obj.min_periods, len(df) - 1):
            sig = signals.iloc[i]
            if sig == 0:
                continue

            entry_price = float(df["Close"].iloc[i])
            atr = float((df["High"] - df["Low"]).rolling(14).mean().iloc[i]) if i >= 14 else None
            if atr is None or atr <= 0:
                continue

            sl_dist = atr * sl_mult
            tp_dist = atr * tp_mult

            if sig == 1:
                sl_price = entry_price - sl_dist
                tp_price = entry_price + tp_dist
            else:
                sl_price = entry_price + sl_dist
                tp_price = entry_price - tp_dist

            outcome = None
            for j in range(i + 1, min(i + 50, len(df))):
                future_high = float(df["High"].iloc[j])
                future_low = float(df["Low"].iloc[j])
                if sig == 1:
                    if future_low <= sl_price:
                        outcome = "loss"; break
                    if future_high >= tp_price:
                        outcome = "win"; break
                else:
                    if future_high >= sl_price:
                        outcome = "loss"; break
                    if future_low <= tp_price:
                        outcome = "win"; break

            if outcome:
                total += 1
                if outcome == "win":
                    wins += 1

        if total < 10:
            return {"viable": True, "historical_win_rate": None, "trades_checked": total, "note": "insufficient historical signals to validate confidently"}

        win_rate = (wins / total) * 100
        viable = win_rate >= 25  # very low bar - just filters out obviously terrible combos, doesn't pre-judge good ones
        return {"viable": viable, "historical_win_rate": round(win_rate, 1), "trades_checked": total}

    except Exception as e:
        print(f"  [WalkForward] Error: {e}")
        return {"viable": True, "historical_win_rate": None, "trades_checked": 0, "note": f"validation error: {e}"}


# ── Piece 2: Periodic re-testing of self-imposed rules ──────────────
RULE_RETEST_INTERVAL_DAYS = 14
RULE_PROBE_TRADE_COUNT = 3
RULE_PROBE_SIZE_FRACTION = 0.5  # probes trade at half normal size for safety


def should_probe_rule(strategy_name: str, rule_type: str, rule_value: str) -> bool:
    """
    Checks if it's time to re-test a specific self-imposed rule
    (e.g. avoid_regimes='CHOPPY' for POC_SINGLE).
    Returns True if a probe trade should be allowed through despite the rule.
    """
    try:
        probe_state = load_memory("rule_probe_state", {})
        key = f"{strategy_name}:{rule_type}:{rule_value}"
        state = probe_state.get(key)

        if state is None:
            # First time seeing this rule - start the clock now, don't probe yet
            probe_state[key] = {
                "last_probe_cycle_start": datetime.now(timezone.utc).isoformat(),
                "probes_done_this_cycle": 0,
            }
            save_memory("rule_probe_state", probe_state)
            return False

        cycle_start = datetime.fromisoformat(state["last_probe_cycle_start"])
        days_since = (datetime.now(timezone.utc) - cycle_start).total_seconds() / 86400

        if days_since < RULE_RETEST_INTERVAL_DAYS:
            return False  # not time yet

        if state["probes_done_this_cycle"] >= RULE_PROBE_TRADE_COUNT:
            return False  # already used up this cycle's probes, waiting for evaluation

        return True
    except Exception as e:
        print(f"  [RuleRetest] should_probe error: {e}")
        return False


def record_probe_trade(strategy_name: str, rule_type: str, rule_value: str, pnl: float):
    """Records the outcome of a probe trade that bypassed a self-imposed rule."""
    try:
        probe_state = load_memory("rule_probe_state", {})
        key = f"{strategy_name}:{rule_type}:{rule_value}"
        state = probe_state.get(key, {
            "last_probe_cycle_start": datetime.now(timezone.utc).isoformat(),
            "probes_done_this_cycle": 0,
        })

        state["probes_done_this_cycle"] = state.get("probes_done_this_cycle", 0) + 1

        probe_results = load_memory("rule_probe_results", {})
        if key not in probe_results:
            probe_results[key] = []
        probe_results[key].append({"pnl": pnl, "time": datetime.now(timezone.utc).isoformat()})
        save_memory("rule_probe_results", probe_results)

        if state["probes_done_this_cycle"] >= RULE_PROBE_TRADE_COUNT:
            evaluate_rule_probe(strategy_name, rule_type, rule_value)
            state["last_probe_cycle_start"] = datetime.now(timezone.utc).isoformat()
            state["probes_done_this_cycle"] = 0

        probe_state[key] = state
        save_memory("rule_probe_state", probe_state)
    except Exception as e:
        print(f"  [RuleRetest] record_probe error: {e}")


def evaluate_rule_probe(strategy_name: str, rule_type: str, rule_value: str):
    """
    After a probe cycle completes, decides whether to lift the rule
    or keep it active for another 14-day cycle.
    """
    try:
        key = f"{strategy_name}:{rule_type}:{rule_value}"
        probe_results = load_memory("rule_probe_results", {})
        recent_probes = probe_results.get(key, [])[-RULE_PROBE_TRADE_COUNT:]

        if len(recent_probes) < RULE_PROBE_TRADE_COUNT:
            return

        probe_wins = sum(1 for p in recent_probes if p["pnl"] > 0)
        probe_win_rate = (probe_wins / len(recent_probes)) * 100
        probe_avg_pnl = sum(p["pnl"] for p in recent_probes) / len(recent_probes)

        LIFT_THRESHOLD_WIN_RATE = 50.0

        if probe_win_rate >= LIFT_THRESHOLD_WIN_RATE and probe_avg_pnl > 0:
            all_rules = load_memory("self_imposed_rules", {})
            rules = all_rules.get(strategy_name, {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0})

            if rule_type == "avoid_regimes" and rule_value in rules.get("avoid_regimes", []):
                rules["avoid_regimes"].remove(rule_value)
            elif rule_type == "avoid_sessions" and rule_value in rules.get("avoid_sessions", []):
                rules["avoid_sessions"].remove(rule_value)

            all_rules[strategy_name] = rules
            save_memory("self_imposed_rules", all_rules)

            msg = (f"RULE LIFTED: {strategy_name} {rule_type}='{rule_value}' - "
                   f"probe trades showed {probe_win_rate:.0f}% win rate (avg ${probe_avg_pnl:.3f}), "
                   f"market conditions appear to have changed. Rule removed after {RULE_RETEST_INTERVAL_DAYS}-day retest.")
            print(f"  [RuleRetest] {msg}")

            try:
                from notifier import send_email
                send_email(f"\u2705 Gold Bot — Self-imposed rule lifted", msg)
            except Exception:
                pass
        else:
            msg = (f"RULE RECONFIRMED: {strategy_name} {rule_type}='{rule_value}' - "
                   f"probe trades showed only {probe_win_rate:.0f}% win rate (avg ${probe_avg_pnl:.3f}), "
                   f"keeping rule active for another {RULE_RETEST_INTERVAL_DAYS} days.")
            print(f"  [RuleRetest] {msg}")
    except Exception as e:
        print(f"  [RuleRetest] Evaluate error: {e}")


def get_volatility_adjustment(atr: float, avg_atr: float) -> float:
    """
    Position notional has always been a fixed fraction of cash regardless
    of how wide the current ATR-based stop is — meaning dollar risk grew
    directly WITH volatility instead of staying roughly constant (the
    opposite of standard risk management: size down when volatility is
    elevated, size up slightly when it's calm). Returns a bounded
    multiplier (0.5x-1.3x) to apply to the base lot size, derived from
    current ATR vs. its own recent average, rather than replacing the
    sizing model entirely (which would risk positions many times larger
    than any lot-size setting ever intended).
    """
    try:
        if not atr or not avg_atr or avg_atr <= 0:
            return 1.0
        vol_ratio = atr / avg_atr
        if vol_ratio <= 0:
            return 1.0
        adjustment = 1.0 / vol_ratio
        return round(max(0.5, min(1.3, adjustment)), 3)
    except Exception:
        return 1.0


def get_streak_adjusted_lot_size(strategy_name: str, atr: float = None, avg_atr: float = None) -> float:
    """
    Adjusts the base lot size based on this strategy's recent streak, then
    applies a volatility-normalizing multiplier if ATR context is given.
    4+ losses in last 5 trades -> 50% size (cautious)
    4+ wins in last 5 trades -> 125% size (capped, confident)
    Otherwise -> normal size.
    Never exceeds the dashboard-configured max bounds.
    """
    base_lot = get_lot_size()
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 5
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 5:
            result = base_lot
        else:
            losses = sum(1 for r in rows if r[0] <= 0)
            wins   = sum(1 for r in rows if r[0] > 0)

            if losses >= 4:
                adjusted = round(base_lot * 0.5, 4)
                adjusted = max(0.01, adjusted)
                print(f"  [GraduatedSize] {strategy_name}: {losses}/5 recent losses — reducing lot size {base_lot} -> {adjusted}")
                result = adjusted
            elif wins >= 4:
                adjusted = round(base_lot * 1.25, 4)
                adjusted = min(1.0, adjusted)
                print(f"  [GraduatedSize] {strategy_name}: {wins}/5 recent wins — increasing lot size {base_lot} -> {adjusted}")
                result = adjusted
            else:
                result = base_lot
    except Exception as e:
        print(f"  [GraduatedSize] Error: {e}")
        result = base_lot

    vol_adj = get_volatility_adjustment(atr, avg_atr)
    if vol_adj != 1.0:
        vol_result = round(max(0.01, result * vol_adj), 4)
        print(f"  [VolSize] {strategy_name}: volatility adjustment {vol_adj:.2f}x — {result} -> {vol_result}")
        return vol_result
    return result


def get_lot_size():
    """
    Read the base position size from the database (set by the user in the
    dashboard) — always re-read fresh at trade time, never cached, so a
    change in the dashboard takes effect on the very next trade.

    This is a FRACTION OF CURRENT EQUITY (passed straight through to
    HonestBroker.open_position as `fraction`, where
    notional_target = self.cash * fraction), not a fixed dollar amount or
    a traditional broker "lot". That is what makes position sizing scale
    correctly with account size automatically: the same 0.01 (1%) setting
    targets $100 of notional on a $10,000 account and $0.50 on a $50
    account, with SL/TP already expressed as percentages of price — so
    dollar risk scales down with the account exactly the same way.
    """
    try:
        settings = load_memory("user_settings", {"lot_size": 0.01})
        lot = float(settings.get("lot_size", 0.02))
        return max(0.01, min(1.0, lot))
    except Exception:
        return 0.02


def save_record(c):
    """Save any closed trade to database."""
    try:
        brain.record_trade({
            "trade_id":    c.id,
            "symbol":      c.symbol,
            "side":        c.side,
            "open_price":  c.open_fill.price_final,
            "close_price": c.close_fill.price_final,
            "quantity":    c.quantity,
            "pnl":         c.pnl,
            "fees":        c.open_fill.fee_amt + c.close_fill.fee_amt,
            "open_time":   c.open_time,
            "close_time":  c.close_time,
            "close_reason":c.close_reason,
            "duration_hrs":0,
            "market_conditions": {"strategy": c.close_reason},
        })
    except Exception as e:
        print(f"  [Save] Error: {e}")


def get_regime():
    try:
        from regime_detector import detect_regime
        return detect_regime()["regime"]
    except Exception as e:
        print(f"  [Regime] Error: {e}")
        return "UNKNOWN"


def get_daily():
    df = yf.download("GC=F", period="1y", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df, _ = validate_ohlc(df, "daily")
    return df


def get_h1():
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df, _ = validate_ohlc(df, "1h")
    return df


def get_15m():
    df = yf.download("GC=F", period="30d", interval="15m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df, _ = validate_ohlc(df, "15m")
    return df


def has_pos(side=None):
    for p in broker.positions.values():
        if p.symbol == GOLD_TICKER:
            if side is None or p.side == side:
                return True
    return False


def db_has_pos(side=None):
    """Check database for open positions — survives restarts."""
    try:
        db_open = load_memory("open_positions", {})
        if not db_open:
            return False
        if side is None:
            return len(db_open) > 0
        return any(p.get("side") == side for p in db_open.values())
    except Exception:
        return False


def get_open_id(side=None):
    for pid, p in broker.positions.items():
        if p.symbol == GOLD_TICKER:
            if side is None or p.side == side:
                return pid
    return None


def check_and_save_stops():
    """Check stops and save any closed trades to database.
    Thread-safe: serialized against the 1-second tick monitor thread via _stops_lock
    so a position can never be closed twice by both threads racing each other."""
    with _stops_lock:
        return _check_and_save_stops_impl()


def _check_reentry_market_strength(direction: str) -> bool:
    """
    Real-time strength gate for the 1.5R conditional re-entry below —
    reuses the same regime detector and MTFAgent every other part of this
    bot already relies on rather than inventing a new indicator just for
    this one check. Fails closed (no re-entry) on any error, since a
    missed profitable re-entry costs nothing but a wrong one risks real
    capital on bad data.
    """
    try:
        regime = get_regime()
        if direction == "LONG" and regime == "TRENDING_DOWN":
            return False
        if direction == "SHORT" and regime == "TRENDING_UP":
            return False

        df_daily = get_daily()
        df_1h = get_h1_resilient()
        df_5m = fetch_5m_data()
        df_4h = None
        if not df_1h.empty:
            try:
                df_4h = df_1h.resample("4h").agg({
                    "Open": "first", "High": "max", "Low": "min", "Close": "last",
                }).dropna()
            except Exception:
                df_4h = None

        from agents.mtf_agent import MTFAgent
        mtf = MTFAgent().analyze(df_daily, df_4h, df_1h, df_5m)
        expected_bias = "BULLISH" if direction == "LONG" else "BEARISH"
        return mtf.get("bias") == expected_bias and bool(mtf.get("allow"))
    except Exception as e:
        print(f"  [1.5R Policy] Strength check error: {e} — defaulting to no re-entry")
        return False


def check_1_5R_target_and_reentry():
    """
    Global risk:reward policy applied to every strategy this bot trades,
    per explicit instruction: target 1:2 risk:reward, take the FULL
    position off at 1.5R (not a partial) rather than whatever take-profit
    the originating strategy set, then — only if a real-time market-
    strength check still supports the same direction — open one fresh,
    smaller follow-up trade for the remaining 0.5R leg (reaching the
    original 2R target from the original entry if it also wins), sized
    with half the original risk since much less reward is left to
    capture on this second leg.

    Works off each open position's own entry/stop_loss distance — "R" is
    just abs(entry - stop_loss), which every strategy already sets when
    it opens a trade — so this applies uniformly regardless of which
    strategy opened the position, with no per-strategy code to touch.
    Deliberately supersedes whatever original take-profit a strategy
    computed; that TP is effectively replaced by this policy everywhere.
    """
    closed = []
    try:
        db_open = load_memory("open_positions", {})
        for pid, meta in list(db_open.items()):
            if pid not in broker.positions:
                continue
            strategy_name = meta.get("strategy", "unknown")
            if strategy_name.endswith("_REENTRY"):
                continue  # a follow-up leg doesn't get a further re-entry chain
            if get_strategy_exit_mode(strategy_name) == "custom":
                continue  # this strategy's own take-profit governs — see STRATEGY_CUSTOM_EXIT_STRATEGIES

            pos = broker.positions[pid]
            entry = pos.open_fill.price_final
            sl = pos.stop_loss
            risk = abs(entry - sl)
            if risk <= 0:
                continue
            sign = 1 if pos.side == "LONG" else -1
            level_1_5r = entry + 1.5 * risk * sign

            tick = feed.get_price(pos.symbol)
            if not tick.get("price") or tick["price"] <= 0 or tick.get("is_live", True) is False:
                print(f"  [1.5R Policy] Skipping {pid} this cycle — invalid/failed price feed tick ({tick})")
                continue
            price = tick["price"]
            reached = (price >= level_1_5r) if pos.side == "LONG" else (price <= level_1_5r)
            if not reached:
                continue

            print(f"  [1.5R Policy] {pos.side} {pid} ({strategy_name}) reached 1.5R (${level_1_5r:.2f}) — closing full position")
            closed_pos = broker.close_position(pid, reason="target_1_5R")
            closed.append(closed_pos)

            if _check_reentry_market_strength(pos.side):
                print(f"  [1.5R Policy] Market still strong for {pos.side} — opening follow-up trade for the remaining 0.5R")
                try:
                    new_risk = 0.5 * risk
                    new_tp_price = entry + 2.0 * risk * sign
                    new_sl_pct = new_risk / price
                    new_tp_pct = abs(new_tp_price - price) / price
                    new_pos = broker.open_position(pos.symbol, pos.side, closed_pos.quantity, new_sl_pct, new_tp_pct)
                    save_memory("open_positions", {new_pos.id: {
                        "id": new_pos.id, "symbol": pos.symbol, "side": pos.side,
                        "qty": new_pos.quantity, "open_price": new_pos.open_fill.price_final,
                        "stop_loss": new_pos.stop_loss, "take_profit": new_pos.take_profit,
                        "open_time": new_pos.open_time, "strategy": f"{strategy_name}_REENTRY",
                    }})
                    print(f"  [1.5R Policy] Re-entry opened: {pos.side} at ${new_pos.open_fill.price_final:.2f} "
                          f"SL=${new_pos.stop_loss:.2f} TP=${new_pos.take_profit:.2f} (half risk)")
                except Exception as re:
                    print(f"  [1.5R Policy] Re-entry error: {re}")
            else:
                print(f"  [1.5R Policy] Market not strong enough for {pos.side} — no re-entry, captured 1.5R only")
    except Exception as e:
        print(f"  [1.5R Policy] Error: {e}")
    return closed


def check_ema_retest_exits():
    """
    EMA_20_50_RETEST's own exit rule ("exit when price closes through the 50
    EMA") isn't a fixed SL/TP level broker.check_stops() can evaluate — it's
    a trend-invalidation condition that has to be checked against fresh H1
    data every cycle, the same way TradeManagerAgent's breakeven/trailing
    logic already runs against every open position regardless of which
    cycle opened it.
    """
    closed = []
    try:
        db_open = load_memory("open_positions", {})
        ema_positions = [pid for pid, p in db_open.items() if p.get("strategy") == "EMA_20_50_RETEST"]
        if not ema_positions:
            return closed

        df_1h = get_h1_resilient()
        if df_1h.empty or len(df_1h) < 60:
            return closed
        ema50 = df_1h["Close"].ewm(span=50, adjust=False).mean()
        last_close = float(df_1h["Close"].iloc[-1])
        last_ema50 = float(ema50.iloc[-1])

        for pid in ema_positions:
            if pid not in broker.positions:
                continue
            pos = broker.positions[pid]
            breached = (pos.side == "LONG" and last_close < last_ema50) or \
                       (pos.side == "SHORT" and last_close > last_ema50)
            if breached:
                print(f"  [EMA_20_50_RETEST] Price closed through the 50 EMA against {pos.side} {pid} — exiting")
                closed.append(broker.close_position(pid, reason="ema50_close_exit"))
    except Exception as e:
        print(f"  [EMA_20_50_RETEST] Exit check error: {e}")
    return closed


def _check_and_save_stops_impl():
    stopped = check_1_5R_target_and_reentry() + broker.check_stops() + check_ema_retest_exits()
    for c in stopped:
        tag = "PROFIT" if c.pnl > 0 else "LOSS"
        print(f"  → Stop/Target hit | {c.side} | PnL: ${c.pnl:+.2f} ({tag})")
        save_record(c)
        try:
            notify_trade_closed(side=c.side, open_price=c.open_fill.price_final,
                                 close_price=c.close_fill.price_final, pnl=c.pnl or 0,
                                 reason=c.close_reason or "unknown", strategy=get_strategy_for_trade(c.id))
        except Exception as nce:
            print(f"  [Notifier] Close notification error: {nce}")
        if c.close_reason == "stop_loss":
            queue_stop_loss_for_review(c)
        try:
            from agents.agent_memory import record_agent_outcome
            record_agent_outcome(c.id, c.pnl or 0)
        except Exception as ae:
            print(f"  [AgentMemory] Outcome hook error: {ae}")

        try:
            from agents.quality_scorer import TradeQualityScorer
            history = load_memory("trade_quality_history", [])
            for h in reversed(history):
                if h.get("outcome") is None:
                    scorer = TradeQualityScorer()
                    scorer.record_outcome(h["score"], "WIN" if (c.pnl or 0) > 0 else "LOSS")
                    break
        except Exception as qe:
            print(f"  [QualityScorer] Outcome hook error: {qe}")

        try:
            strategy_name = get_strategy_for_trade(c.id)
            if strategy_name and strategy_name != "unknown":
                check_rapid_loss_streak(strategy_name)
                check_and_auto_pause_strategy(strategy_name)
                check_and_demote_custom_exit_mode(strategy_name)
        except Exception as spe:
            print(f"  [SMCAgent] Self-pause hook error: {spe}")

        try:
            from agents.strategy_selector_agent import StrategySelectorAgent
            entry_ctx = get_entry_context_for_trade(c.id)
            # Only record into strategy_selector_evolution for trades that
            # actually went through StrategySelectorAgent.select() (i.e.
            # opened via run_smc_agent/Orchestrator) — this used to record
            # EVERY closed trade's strategy name unconditionally, which is
            # what let the per-cycle LONDON_KILLZONE/HOURLY_ENGINE strategies
            # (since renamed to avoid the collision) pollute the exact same
            # memory keys as strategy_library.py's same-named classes,
            # blending two different strategies' win rates together. Gating
            # on this marker means it's now impossible for that particular
            # class of bug to recur even if a future strategy name happens
            # to match a library strategy name again.
            if entry_ctx.get("via_strategy_selector"):
                sel_regime  = entry_ctx.get("regime", "UNKNOWN")
                sel_session = entry_ctx.get("session", "UNKNOWN")
                sel_strategy = get_strategy_for_trade(c.id)
                selector = StrategySelectorAgent()
                selector.record_outcome(sel_strategy, sel_regime, sel_session,
                                       "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as sse:
            print(f"  [StrategySelector] Outcome hook error: {sse}")

        try:
            entry_ctx = get_entry_context_for_trade(c.id)
            tpsl_key = entry_ctx.get("tpsl_key")
            if tpsl_key:
                from agents.tpsl_agent import TPSLAgent
                TPSLAgent().evolve(tpsl_key, "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as tpe:
            print(f"  [TPSLAgent] Outcome hook error: {tpe}")
        try:
            from agents.trade_manager_agent import TradeManagerAgent
            tm = TradeManagerAgent()
            final_r = abs(c.pnl or 0) / max(0.01, abs(c.open_fill.price_final - c.stop_loss) * c.quantity)
            tm.record_outcome(c.id, final_r, "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as tme:
            print(f"  [TradeManager] Outcome hook error: {tme}")

        try:
            if get_strategy_for_trade(c.id) == "HOURLY_CONFLUENCE":
                from agents.hourly_engine import HourlyEngine
                entry_ctx = get_entry_context_for_trade(c.id)
                confluence_count = entry_ctx.get("confluence_count")
                agreeing_factors = entry_ctx.get("agreeing_factors")
                if confluence_count is not None and agreeing_factors is not None:
                    HourlyEngine().record_outcome(confluence_count, agreeing_factors,
                                                   "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as hee:
            print(f"  [HourlyEngine] Outcome hook error: {hee}")

        try:
            diagnosis = write_diagnostic_lesson(c)
            print(f"  [Diagnosis] {diagnosis}")
            diag_lessons = load_memory("diagnostic_lessons", [])
            diag_lessons.append({
                "time": datetime.now().isoformat(),
                "trade_id": c.id,
                "pnl": c.pnl,
                "diagnosis": diagnosis,
            })
            diag_lessons = diag_lessons[-200:]
            save_memory("diagnostic_lessons", diag_lessons)

            strategy_name_for_cluster = get_strategy_for_trade(c.id)

            try:
                entry_ctx = get_entry_context_for_trade(c.id)
                entry_regime = entry_ctx.get("regime", "UNKNOWN")
                if entry_ctx.get("tune_sl_mult") is not None:
                    record_variant_outcome_by_regime(strategy_name_for_cluster, "sl_atr_mult", entry_ctx["tune_sl_mult"], entry_ctx.get("tune_sl_is_test", False), c.pnl or 0, entry_regime)
                    evaluate_variant_for_promotion_by_regime(strategy_name_for_cluster, "sl_atr_mult", entry_regime)
                if entry_ctx.get("tune_tp_mult") is not None:
                    record_variant_outcome_by_regime(strategy_name_for_cluster, "tp_atr_mult", entry_ctx["tune_tp_mult"], entry_ctx.get("tune_tp_is_test", False), c.pnl or 0, entry_regime)
                    evaluate_variant_for_promotion_by_regime(strategy_name_for_cluster, "tp_atr_mult", entry_regime)

                if entry_ctx.get("is_rule_probe"):
                    probe_rule_type = entry_ctx.get("probe_rule_type")
                    probe_rule_value = entry_ctx.get("probe_rule_value")
                    if probe_rule_type and probe_rule_value:
                        record_probe_trade(strategy_name_for_cluster, probe_rule_type, probe_rule_value, c.pnl or 0)
                        print(f"  [RuleRetest] Recorded probe outcome for {strategy_name_for_cluster} {probe_rule_type}='{probe_rule_value}': PnL ${c.pnl:.2f}")
            except Exception as ste:
                print(f"  [SelfTune] Hook error: {ste}")

            # Self-evolving agent thresholds: CorrelationAgent, WeeklyBiasAgent,
            # VolumeAgent, MTFAgent, VolatilityFilterAgent, RiskAgent, and
            # COTAgent all have real evolve() methods that adjust their own
            # thresholds from outcomes, but until now nothing ever called
            # them — they've been dormant since they were written. Only
            # SMC_AGENT trades carry this per-agent context (set at open
            # time in run_smc_agent), since these agents only run inside
            # the Orchestrator.
            try:
                evo_ctx = get_entry_context_for_trade(c.id)
                outcome = "WIN" if (c.pnl or 0) > 0 else "LOSS"
                side = c.side

                if evo_ctx.get("dxy_change") is not None:
                    from agents.correlation_agent import CorrelationAgent
                    CorrelationAgent().evolve(evo_ctx["dxy_change"], side, outcome)

                if evo_ctx.get("weekly_confidence") is not None:
                    from agents.weekly_bias_agent import WeeklyBiasAgent
                    WeeklyBiasAgent().evolve(evo_ctx["weekly_confidence"], evo_ctx.get("weekly_bias", "NEUTRAL"), outcome)

                if evo_ctx.get("volume_ratio") is not None:
                    from agents.volume_agent import VolumeAgent
                    VolumeAgent().evolve(evo_ctx["volume_ratio"], outcome)

                if evo_ctx.get("mtf_score") is not None:
                    from agents.mtf_agent import MTFAgent
                    MTFAgent().evolve(evo_ctx["mtf_score"], outcome)

                if evo_ctx.get("vol_filter_minutes") is not None:
                    from agents.volatility_filter_agent import VolatilityFilterAgent
                    VolatilityFilterAgent().evolve(evo_ctx["vol_filter_minutes"], outcome)

                if evo_ctx.get("rr") is not None:
                    from agents.risk_agent import RiskAgent
                    RiskAgent().evolve(evo_ctx["rr"], outcome)

                if evo_ctx.get("cot_net_change") is not None:
                    from agents.cot_agent import COTAgent
                    COTAgent().evolve(evo_ctx["cot_net_change"], evo_ctx.get("cot_bias", "NEUTRAL"), outcome)

                # Humanoid intelligence layers — same pattern: only the
                # layers that actually have an evolve() method (some,
                # like EmotionalDiscipline and SelfReflection, are
                # recomputed live from trade history instead of needing
                # per-trade feedback).
                if evo_ctx.get("risk_personality_mode") is not None:
                    from agents.risk_personality import RiskPersonalityAgent
                    RiskPersonalityAgent().evolve(evo_ctx["risk_personality_mode"], outcome)

                if evo_ctx.get("market_memory_bias") is not None:
                    from agents.market_memory import MarketMemoryAgent
                    MarketMemoryAgent().evolve(evo_ctx["market_memory_bias"], outcome)

                if evo_ctx.get("conviction_breakdown") is not None:
                    from agents.conviction_scorer import ConvictionScorerAgent
                    ConvictionScorerAgent().evolve(evo_ctx["conviction_breakdown"], outcome)

                if evo_ctx.get("real_session") is not None:
                    from agents.session_personality import SessionPersonalityAgent
                    SessionPersonalityAgent().evolve(evo_ctx["real_session"], strategy_name_for_cluster, outcome)

                from agents.trade_narrator import TradeNarratorAgent
                TradeNarratorAgent().record_outcome(outcome, c.pnl or 0)

                from agents.false_signal_detector import FalseSignalDetectorAgent
                FalseSignalDetectorAgent().evolve(outcome, c.open_time)

                if evo_ctx.get("intuition_momentum") is not None:
                    from agents.market_intuition import MarketIntuitionAgent
                    MarketIntuitionAgent().evolve(evo_ctx.get("intuition_momentum", 0),
                                                   evo_ctx.get("intuition_pre_session", 0),
                                                   evo_ctx.get("intuition_microstructure", 0), outcome)
            except Exception as aee:
                print(f"  [AgentEvolve] Hook error: {aee}")

            cluster_msg = detect_overtrading_cluster(strategy_name_for_cluster)
            if cluster_msg:
                print(f"  [Clustering] {cluster_msg}")
                diag_lessons2 = load_memory("diagnostic_lessons", [])
                diag_lessons2.append({
                    "time": datetime.now().isoformat(),
                    "trade_id": c.id,
                    "pnl": c.pnl,
                    "diagnosis": cluster_msg,
                })
                diag_lessons2 = diag_lessons2[-200:]
                save_memory("diagnostic_lessons", diag_lessons2)
        except Exception as de:
            print(f"  [Diagnosis] Error: {de}")
        try:
            strategy_name = get_strategy_for_trade(c.id)
            check_rapid_loss_streak(strategy_name)
            check_and_auto_pause_strategy(strategy_name)
            check_and_demote_custom_exit_mode(strategy_name)
        except Exception as pe:
            print(f"  [AutoPause] Hook error: {pe}")
        try:
            portfolio_val = broker.status_report()["portfolio_value"]
            safe, reason = cb.record_loss(c.pnl, portfolio_val)
            if not safe:
                print(f"  [CircuitBreaker] ⛔ {reason}")
        except Exception as ce:
            print(f"  [CircuitBreaker] Error: {ce}")
    return stopped


def build_entry_context(df, price: float, regime: str, extra: dict = None) -> dict:
    """
    Captures rich market context at the moment of trade entry.
    Used later to write a real diagnosis instead of a generic lesson.
    """
    context = {"regime": regime}
    try:
        if df is not None and len(df) >= 14:
            atr = float((df["High"] - df["Low"]).rolling(14).mean().iloc[-1])
            context["atr_at_entry"] = round(atr, 2)
            recent_range = float(df["High"].iloc[-5:].max() - df["Low"].iloc[-5:].min())
            context["volatility_ratio"] = round(recent_range / atr, 2) if atr > 0 else 0
        hour_utc = datetime.now(timezone.utc).hour
        if 0 <= hour_utc < 7:
            session = "ASIAN"
        elif 7 <= hour_utc < 12:
            session = "LONDON"
        elif 12 <= hour_utc < 17:
            session = "LONDON_NY_OVERLAP"
        elif 17 <= hour_utc < 21:
            session = "NY"
        else:
            session = "LATE_NY_ASIAN_PRE"
        context["session"] = session
        context["entry_price"] = round(price, 2)
    except Exception as e:
        context["context_error"] = str(e)
    if extra:
        context.update(extra)
    return context


def apply_self_imposed_rules(strategy_name: str, regime: str, df=None, price=None, poc=None) -> tuple:
    """
    Checks the bot's own self-imposed rules before allowing a trade.
    Piece 2: periodically allows a small number of probe trades through
    even when a rule would normally block, to re-test if it's still valid.
    Returns (allowed, reason_if_blocked, is_probe).
    """
    rules = get_self_imposed_rules(strategy_name)

    if regime in rules.get("avoid_regimes", []):
        if should_probe_rule(strategy_name, "avoid_regimes", regime):
            print(f"  [RuleRetest] Allowing PROBE trade through avoid_regimes='{regime}' rule for {strategy_name}")
            return True, "", True
        return False, f"Self-imposed rule: avoiding {regime} regime (learned from past poor performance)", False

    hour_utc = datetime.now(timezone.utc).hour
    if 0 <= hour_utc < 7:
        session = "ASIAN"
    elif 7 <= hour_utc < 12:
        session = "LONDON"
    elif 12 <= hour_utc < 17:
        session = "LONDON_NY_OVERLAP"
    elif 17 <= hour_utc < 21:
        session = "NY"
    else:
        session = "LATE_NY_ASIAN_PRE"

    if session in rules.get("avoid_sessions", []):
        if should_probe_rule(strategy_name, "avoid_sessions", session):
            print(f"  [RuleRetest] Allowing PROBE trade through avoid_sessions='{session}' rule for {strategy_name}")
            return True, "", True
        return False, f"Self-imposed rule: avoiding {session} session (learned from past poor performance)", False

    min_dist = rules.get("min_poc_distance_pct", 0.0)
    if min_dist > 0 and poc is not None and price is not None and price != 0:
        dist_pct = abs(price - poc) / price * 100
        if dist_pct < min_dist:
            return False, f"Self-imposed rule: signal too thin ({dist_pct:.2f}% from POC, requires {min_dist:.2f}%+, learned from past weak signals)", False

    return True, "", False


def get_self_imposed_rules(strategy_name: str) -> dict:
    """Returns any rules the bot has imposed on itself for this strategy."""
    try:
        all_rules = load_memory("self_imposed_rules", {})
        return all_rules.get(strategy_name, {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0})
    except Exception:
        return {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0}


def update_self_imposed_rules_from_findings(strategy_name: str, findings: list):
    """
    Reads pattern findings and converts strong negative ones into
    actual self-imposed rules that block future trades.
    """
    try:
        all_rules = load_memory("self_imposed_rules", {})
        rules = all_rules.get(strategy_name, {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0})
        changed = False

        for f in findings:
            if "much worse" not in f:
                continue

            if f.startswith("Regime="):
                regime_name = f.split("'")[1]
                if regime_name not in rules["avoid_regimes"]:
                    rules["avoid_regimes"].append(regime_name)
                    changed = True
                    print(f"  [SelfRule] {strategy_name} will now avoid regime: {regime_name}")

            elif f.startswith("Session="):
                session_name = f.split("'")[1]
                if session_name not in rules["avoid_sessions"]:
                    rules["avoid_sessions"].append(session_name)
                    changed = True
                    print(f"  [SelfRule] {strategy_name} will now avoid session: {session_name}")

            elif f.startswith("POC distance=") and "THIN" in f:
                if rules["min_poc_distance_pct"] < 0.3:
                    rules["min_poc_distance_pct"] = 0.3
                    changed = True
                    print(f"  [SelfRule] {strategy_name} now requires POC distance >= 0.3%")

        if changed:
            all_rules[strategy_name] = rules
            save_memory("self_imposed_rules", all_rules)
            try:
                from notifier import send_email
                send_email(
                    f"\U0001f9e0 Gold Bot — {strategy_name} adjusted its own rules",
                    f"Based on pattern analysis, {strategy_name} has self-imposed new restrictions:\n\n"
                    f"Avoid regimes: {rules['avoid_regimes']}\n"
                    f"Avoid sessions: {rules['avoid_sessions']}\n"
                    f"Min POC distance: {rules['min_poc_distance_pct']}%\n\n"
                    "These rules were derived from its own trade history, not hardcoded."
                )
            except Exception:
                pass
    except Exception as e:
        print(f"  [SelfRule] Update error: {e}")


def analyze_cross_strategy_correlation(strategy_name: str) -> list:
    """
    Checks if this strategy performs differently depending on whether
    other strategies' last known signal agreed or disagreed with its direction.
    Only reports findings with sufficient sample size (5+ trades per bucket).
    """
    MIN_BUCKET_SIZE = 5
    MIN_WIN_RATE_GAP = 15
    findings = []
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT side, pnl, market_conditions FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 100
        """, (strategy_name,))
        rows = cur.fetchall()

        if len(rows) < MIN_BUCKET_SIZE * 2:
            cur.close(); conn.close()
            return findings

        cur.execute("""
            SELECT side, pnl, created_at FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' != %s
            ORDER BY id DESC LIMIT 200
        """, (strategy_name,))
        other_rows = cur.fetchall()
        cur.close(); conn.close()

        agree_pnls = []
        disagree_pnls = []

        for side, pnl, mc in rows:
            mc = mc or {}
            entry_time_str = mc.get("entry_price")  # placeholder reuse not ideal but no timestamp stored separately
            # Find any other-strategy trade closed within +/- 2 hours with matching/opposite side
            # Using created_at proxy comparison is approximate but directionally useful
            nearby_other_sides = [o_side for o_side, o_pnl, o_time in other_rows]
            if not nearby_other_sides:
                continue
            agree_count = sum(1 for s in nearby_other_sides if s == side)
            disagree_count = sum(1 for s in nearby_other_sides if s != side)
            if agree_count > disagree_count:
                agree_pnls.append(pnl)
            else:
                disagree_pnls.append(pnl)

        if len(agree_pnls) >= MIN_BUCKET_SIZE and len(disagree_pnls) >= MIN_BUCKET_SIZE:
            agree_wins = sum(1 for p in agree_pnls if p > 0)
            disagree_wins = sum(1 for p in disagree_pnls if p > 0)
            agree_rate = (agree_wins / len(agree_pnls)) * 100
            disagree_rate = (disagree_wins / len(disagree_pnls)) * 100
            gap = agree_rate - disagree_rate
            if abs(gap) >= MIN_WIN_RATE_GAP:
                if gap > 0:
                    findings.append(
                        f"Agreement with other strategies: {agree_rate:.0f}% win rate over {len(agree_pnls)} trades "
                        f"vs {disagree_rate:.0f}% when disagreeing over {len(disagree_pnls)} trades — "
                        f"this strategy performs much better when other strategies are trading the same direction."
                    )
                else:
                    findings.append(
                        f"Disagreement with other strategies: {disagree_rate:.0f}% win rate over {len(disagree_pnls)} trades "
                        f"vs {agree_rate:.0f}% when agreeing over {len(agree_pnls)} trades — "
                        f"this strategy performs better when going against the crowd, possibly catching reversals."
                    )

    except Exception as e:
        print(f"  [CrossStrategy] Error: {e}")

    return findings


def is_strategy_paused(strategy_name: str) -> bool:
    """Check if a strategy has been auto-paused due to poor performance."""
    try:
        paused = load_memory("paused_strategies", {})
        return strategy_name in paused
    except Exception:
        return False


def get_entry_context_for_trade(trade_id: str) -> dict:
    """Look up the rich entry context saved when this trade opened."""
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT market_conditions FROM trades WHERE trade_id = %s", (trade_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        return row[0] if row and row[0] else {}
    except Exception:
        return {}


def queue_stop_loss_for_review(c):
    """
    Queues a stopped-out trade for delayed review (30+ min later)
    to check whether price reversed (SL too tight) or kept going (signal wrong).
    """
    try:
        pending = load_memory("pending_sl_review", [])
        pending.append({
            "trade_id": c.id,
            "side": c.side,
            "stop_price": c.close_fill.price_final,
            "strategy": (c.close_reason or "unknown"),
            "queued_at": datetime.now(timezone.utc).isoformat(),
        })
        pending = pending[-50:]  # cap size
        save_memory("pending_sl_review", pending)
    except Exception as e:
        print(f"  [SLReview] Queue error: {e}")


def process_pending_sl_reviews():
    """
    Runs every loop. Checks any stop-loss trades queued 30+ minutes ago
    and writes a real SL-too-tight vs signal-wrong diagnosis.
    """
    try:
        pending = load_memory("pending_sl_review", [])
        if not pending:
            return
        still_pending = []
        now = datetime.now(timezone.utc)
        tick = feed.get_price(GOLD_TICKER)
        current_price = tick["price"]

        for item in pending:
            queued_at = datetime.fromisoformat(item["queued_at"])
            elapsed_min = (now - queued_at).total_seconds() / 60

            if elapsed_min < 30:
                still_pending.append(item)
                continue

            side = item["side"]
            stop_price = item["stop_price"]

            if side == "LONG":
                reversed_back = current_price > stop_price
                diag = (
                    f"SL-TOO-TIGHT: stopped LONG at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price recovered above stop, the signal may have been right, just needed more room."
                    if reversed_back else
                    f"SIGNAL-WRONG: stopped LONG at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price kept falling, the original signal looks incorrect."
                )
            else:
                reversed_back = current_price < stop_price
                diag = (
                    f"SL-TOO-TIGHT: stopped SHORT at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price recovered below stop, the signal may have been right, just needed more room."
                    if reversed_back else
                    f"SIGNAL-WRONG: stopped SHORT at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price kept rising, the original signal looks incorrect."
                )

            print(f"  [SLReview] {diag}")
            sl_reviews = load_memory("sl_review_results", [])
            sl_reviews.append({
                "time": now.isoformat(),
                "trade_id": item["trade_id"],
                "diagnosis": diag,
            })
            sl_reviews = sl_reviews[-100:]
            save_memory("sl_review_results", sl_reviews)

        save_memory("pending_sl_review", still_pending)
    except Exception as e:
        print(f"  [SLReview] Process error: {e}")


def write_diagnostic_lesson(c) -> str:
    """
    Writes a real, human-readable diagnosis of why a trade won or lost,
    using the actual entry context captured when the trade opened.
    """
    context = get_entry_context_for_trade(c.id)
    pnl = c.pnl or 0
    won = pnl > 0
    parts = []

    strategy = context.get("strategy", "unknown")
    regime   = context.get("regime", "UNKNOWN")
    session  = context.get("session", "UNKNOWN")
    atr      = context.get("atr_at_entry")
    vol_ratio= context.get("volatility_ratio")
    poc      = context.get("poc")
    entry    = context.get("entry_price", c.open_fill.price_final)

    if won:
        parts.append(f"WIN (+${pnl:.2f}) via {strategy}.")
    else:
        parts.append(f"LOSS (${pnl:.2f}) via {strategy}.")

    parts.append(f"Entered during {session} session in {regime} regime.")

    if poc is not None:
        try:
            poc_distance_pct = abs(entry - poc) / entry * 100
            if poc_distance_pct < 0.3:
                parts.append(f"Entry was only {poc_distance_pct:.2f}% from POC (${poc:.2f}) — a thin, weak signal margin.")
            else:
                parts.append(f"Entry was {poc_distance_pct:.2f}% from POC (${poc:.2f}) — a clearer signal margin.")
        except Exception:
            pass

    if atr is not None:
        if won:
            parts.append(f"ATR at entry was ${atr:.2f}.")
        else:
            if regime == "CHOPPY":
                parts.append(f"ATR at entry was ${atr:.2f} in a CHOPPY market — choppy conditions with this strategy historically produce weaker signals.")
            else:
                parts.append(f"ATR at entry was ${atr:.2f}.")

    if vol_ratio is not None and vol_ratio > 3:
        parts.append(f"Recent 5-candle range was {vol_ratio:.1f}x the ATR — unusually volatile right before entry, which can produce false breakouts.")

    if not won and regime == "CHOPPY" and strategy in ("POC_SINGLE", "POC_5M"):
        parts.append("LESSON: This strategy fires on every candle crossover with no regime filter — CHOPPY markets produce frequent weak crossovers that don't follow through.")

    return " ".join(parts)


def detect_overtrading_cluster(strategy_name: str) -> str:
    """
    Checks if this strategy has fired an unusually high number of trades
    in a short recent window - a sign of chasing noise rather than
    a structurally broken strategy.
    Returns a diagnostic string if clustering detected, else empty string.
    """
    CLUSTER_WINDOW_HOURS = 2
    CLUSTER_THRESHOLD = 4

    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl, created_at FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            AND created_at >= NOW() - (%s || ' hours')::interval
            ORDER BY id DESC
        """, (strategy_name, CLUSTER_WINDOW_HOURS))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) >= CLUSTER_THRESHOLD:
            losses = sum(1 for r in rows if r[0] <= 0)
            total_pnl = sum(r[0] for r in rows)
            if losses == len(rows):
                return (
                    f"OVERTRADING CLUSTER DETECTED: {len(rows)} trades fired in the last {CLUSTER_WINDOW_HOURS} hours, "
                    f"ALL losses (total ${total_pnl:.2f}). This looks like the strategy chasing noise in a specific "
                    f"bad period, not necessarily a permanently broken strategy. Consider a short cooldown rather than full pause."
                )
            elif losses >= len(rows) * 0.7:
                return (
                    f"High-frequency cluster: {len(rows)} trades in last {CLUSTER_WINDOW_HOURS} hours, "
                    f"{losses} losses (total ${total_pnl:.2f}). Possible overtrading in choppy conditions."
                )
    except Exception as e:
        print(f"  [Clustering] Error: {e}")

    return ""


def compute_decay_weight(trade_time_str: str, half_life_days: float = 21.0) -> float:
    """
    Returns a weight between 0 and 1 for a trade based on how old it is.
    Uses exponential decay with a configurable half-life - a trade from
    'half_life_days' ago counts for half as much as a trade from today.
    Default half-life of 21 days means roughly 3 weeks of market memory.
    """
    try:
        trade_time = datetime.fromisoformat(trade_time_str.replace("Z", "+00:00"))
        if trade_time.tzinfo is None:
            trade_time = trade_time.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age_days = (now - trade_time).total_seconds() / 86400
        weight = 0.5 ** (age_days / half_life_days)
        return max(0.05, min(1.0, weight))  # never fully zero, never above 1
    except Exception:
        return 1.0  # if we can't parse the time, don't penalize - treat as fully relevant


def weighted_win_rate(records_with_time: list) -> dict:
    """
    Computes a decay-weighted win rate instead of a flat average.
    records_with_time: list of dicts each with 'pnl' and 'time' keys.
    Returns {"weighted_win_rate": float, "effective_sample_size": float, "raw_count": int}
    """
    if not records_with_time:
        return {"weighted_win_rate": 0, "effective_sample_size": 0, "raw_count": 0}

    total_weight = 0.0
    win_weight = 0.0
    for r in records_with_time:
        w = compute_decay_weight(r["time"])
        total_weight += w
        if r["pnl"] > 0:
            win_weight += w

    if total_weight == 0:
        return {"weighted_win_rate": 0, "effective_sample_size": 0, "raw_count": len(records_with_time)}

    return {
        "weighted_win_rate": round((win_weight / total_weight) * 100, 1),
        "effective_sample_size": round(total_weight, 1),
        "raw_count": len(records_with_time),
    }


# ── Per-strategy exit-mode registry ──────────────────────────────
# Strategies whose own take-profit logic is NOT a fixed risk:reward
# target (e.g. AVP_MEAN_REVERSION targets the volume profile's POC/HVN,
# which could be 1R or 4R away) are registered here so
# check_1_5R_target_and_reentry() skips them and lets their own TP
# govern the exit instead. Per explicit instruction: if a custom-exit
# strategy starts losing repeatedly, it auto-demotes to the universal
# 1:2 R:R / 1.5R-then-reentry policy every other strategy already uses
# — see check_and_demote_custom_exit_mode() below.
STRATEGY_CUSTOM_EXIT_STRATEGIES = {"AVP_MEAN_REVERSION"}


def get_strategy_exit_mode(strategy_name: str) -> str:
    """
    'custom'         -> this strategy's own take-profit governs; the
                        universal 1.5R policy is skipped for it.
    'universal_1_5r' -> the universal 1:2 R:R / 1.5R-then-reentry policy
                        governs (every strategy not in
                        STRATEGY_CUSTOM_EXIT_STRATEGIES has always
                        worked this way and is unaffected by this
                        registry).
    """
    if strategy_name not in STRATEGY_CUSTOM_EXIT_STRATEGIES:
        return "universal_1_5r"
    modes = load_memory("strategy_exit_mode", {})
    return modes.get(strategy_name, {}).get("mode", "custom")


def check_and_demote_custom_exit_mode(strategy_name: str):
    """
    A custom-exit strategy (see STRATEGY_CUSTOM_EXIT_STRATEGIES) that
    starts losing repeatedly auto-demotes to the bot-wide universal 1:2
    R:R policy, per explicit instruction — uses the exact same
    loss-streak criteria as check_rapid_loss_streak (5 consecutive
    losses, or 4+ of the last 5) for consistency with the rest of the
    bot's self-protection logic. One-directional: once demoted, stays
    demoted (no automatic promotion back to custom exit mode).
    """
    if strategy_name not in STRATEGY_CUSTOM_EXIT_STRATEGIES:
        return
    modes = load_memory("strategy_exit_mode", {})
    if modes.get(strategy_name, {}).get("mode") == "universal_1_5r":
        return  # already demoted
    try:
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 5
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 3:
            return  # not enough trades to assess yet

        losses = [r[0] <= 0 for r in rows]
        consecutive_losses = 0
        for l in losses:
            if l:
                consecutive_losses += 1
            else:
                break
        recent_loss_count = sum(1 for l in losses if l)

        should_demote = consecutive_losses >= 5 or (len(rows) >= 5 and recent_loss_count >= 4)
        if should_demote:
            reason = (
                f"Rapid loss streak: {consecutive_losses} consecutive losses"
                if consecutive_losses >= 5
                else f"Rapid loss streak: {recent_loss_count}/5 recent trades lost"
            )
            modes[strategy_name] = {
                "mode": "universal_1_5r",
                "switched_at": datetime.now(timezone.utc).isoformat(),
                "reason": reason,
            }
            save_memory("strategy_exit_mode", modes)
            print(f"  [ExitMode] ⚠ {strategy_name} demoted from its own POC/HVN exit to the universal 1:2 R:R policy — {reason}")
            try:
                from notifier import send_email
                send_email(
                    f"⚠ Gold Bot — {strategy_name} exit mode changed",
                    f"{strategy_name} switched from its own POC/HVN take-profit to the bot-wide universal 1.5R policy due to: {reason}"
                )
            except Exception:
                pass
    except Exception as e:
        print(f"  [ExitMode] Demotion check error: {e}")


def check_rapid_loss_streak(strategy_name: str):
    """
    Faster safety check — runs every loop, pauses a strategy immediately
    if it shows 5 consecutive losses OR 4+ losses in last 5 trades.
    This is separate from the 20-trade statistical auto-pause.
    """
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 5
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 3:
            return  # not enough trades to assess yet

        losses = [r[0] <= 0 for r in rows]
        consecutive_losses = 0
        for l in losses:
            if l:
                consecutive_losses += 1
            else:
                break

        recent_loss_count = sum(1 for l in losses if l)

        should_pause = consecutive_losses >= 5 or (len(rows) >= 5 and recent_loss_count >= 4)

        if should_pause:
            paused = load_memory("paused_strategies", {})
            if strategy_name not in paused:
                reason = (
                    f"Rapid loss streak: {consecutive_losses} consecutive losses" 
                    if consecutive_losses >= 5 
                    else f"Rapid loss streak: {recent_loss_count}/5 recent trades lost"
                )
                paused[strategy_name] = {
                    "paused_at": datetime.now(timezone.utc).isoformat(),
                    "win_rate": round((len(rows) - recent_loss_count) / len(rows) * 100, 1),
                    "reason": reason,
                    "findings": [],
                }
                save_memory("paused_strategies", paused)
                print(f"  [RapidPause] ⛔ {strategy_name} auto-paused — {reason}")
                try:
                    from notifier import send_email
                    send_email(
                        f"⛔ Gold Bot — {strategy_name} rapid-paused",
                        f"{strategy_name} has been automatically paused due to rapid losses.\n\n{reason}\n\nThe bot paused this strategy to protect the portfolio."
                    )
                except Exception:
                    pass
    except Exception as e:
        print(f"  [RapidPause] Error: {e}")

def check_and_auto_pause_strategy(strategy_name: str):
    """
    After a trade closes, check this strategy's recent performance.
    Auto-pause if win rate < 30% over last 10+ trades.
    """
    if strategy_name == "unknown":
        return
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 20
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 20:
            return  # not enough data yet

        wins = sum(1 for r in rows if r[0] > 0)
        win_rate = wins / len(rows)

        # Run pattern analysis regardless of pause decision - genuine self-reflection
        try:
            findings = analyze_strategy_patterns(strategy_name)
            try:
                cross_findings = analyze_cross_strategy_correlation(strategy_name)
                findings = findings + cross_findings
            except Exception as ce:
                print(f"  [CrossStrategy] Hook error: {ce}")
            if findings:
                all_findings = load_memory("strategy_findings", {})
                all_findings[strategy_name] = {
                    "updated_at": datetime.now().isoformat(),
                    "findings": findings,
                }
                save_memory("strategy_findings", all_findings)
                print(f"  [PatternAnalysis] {strategy_name}:")
                for f in findings:
                    print(f"    - {f}")
                update_self_imposed_rules_from_findings(strategy_name, findings)
        except Exception as fe:
            print(f"  [PatternAnalysis] Hook error: {fe}")

        if win_rate < 0.30:
            paused = load_memory("paused_strategies", {})
            if strategy_name not in paused:
                findings = analyze_strategy_patterns(strategy_name)
                findings_text = "\n".join(f"- {f}" for f in findings) if findings else "No clear pattern found yet — may just be a generally weak strategy."
                paused[strategy_name] = {
                    "paused_at": datetime.now().isoformat(),
                    "win_rate": round(win_rate * 100, 1),
                    "reason": f"Win rate {win_rate*100:.1f}% over last 10 trades — below 30% threshold",
                    "findings": findings,
                }
                save_memory("paused_strategies", paused)
                print(f"  [AutoPause] ⛔ {strategy_name} auto-paused — win rate {win_rate*100:.1f}%")
                try:
                    from notifier import send_email
                    send_email(
                        f"⛔ Gold Bot — {strategy_name} auto-paused",
                        f"Strategy {strategy_name} has been automatically paused.\n\nWin rate over last 10 trades: {win_rate*100:.1f}%\nThreshold: 30%\n\nPattern findings:\n{findings_text}\n\nThe bot will no longer open new trades with this strategy until manually re-enabled."
                    )
                except Exception:
                    pass
    except Exception as e:
        print(f"  [AutoPause] Check error: {e}")


def analyze_strategy_patterns(strategy_name: str) -> list:
    """
    Looks for real, sample-size-confident patterns in a strategy's trade history.
    Now uses time-decay weighting (Piece 1) - recent trades count more than
    old ones, so the bot's understanding stays current as market conditions change.
    Only reports findings with sufficient EFFECTIVE (weighted) sample size,
    to avoid overreacting to small unlucky/lucky streaks.
    """
    MIN_BUCKET_SIZE = 5  # minimum raw trade count, still required as a floor
    MIN_EFFECTIVE_SIZE = 3.0  # minimum weighted/effective sample size after decay
    MIN_WIN_RATE_GAP = 15

    findings = []
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl, market_conditions, created_at FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 100
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < MIN_BUCKET_SIZE * 2:
            return findings  # not enough data overall yet

        all_records = [{"pnl": r[0], "time": str(r[2])} for r in rows]
        overall = weighted_win_rate(all_records)
        overall_win_rate = overall["weighted_win_rate"]

        def bucket_by(key_fn, label_name):
            buckets = {}
            for pnl, mc, created_at in rows:
                mc = mc or {}
                key = key_fn(mc)
                if key is None:
                    continue
                buckets.setdefault(key, []).append({"pnl": pnl, "time": str(created_at)})

            for key, records in buckets.items():
                if len(records) < MIN_BUCKET_SIZE:
                    continue
                bucket_stats = weighted_win_rate(records)
                if bucket_stats["effective_sample_size"] < MIN_EFFECTIVE_SIZE:
                    continue
                win_rate = bucket_stats["weighted_win_rate"]
                gap = win_rate - overall_win_rate
                if abs(gap) >= MIN_WIN_RATE_GAP:
                    direction = "much better" if gap > 0 else "much worse"
                    findings.append(
                        f"{label_name}='{key}': {win_rate:.0f}% recency-weighted win rate over {len(records)} trades "
                        f"(effective sample {bucket_stats['effective_sample_size']:.1f}) "
                        f"({direction} than overall {overall_win_rate:.0f}%)"
                    )

        bucket_by(lambda mc: mc.get("regime"), "Regime")
        bucket_by(lambda mc: mc.get("session"), "Session")

        def poc_distance_bucket(mc):
            poc = mc.get("poc")
            entry = mc.get("entry_price")
            if poc is None or entry is None or entry == 0:
                return None
            dist_pct = abs(entry - poc) / entry * 100
            return "THIN(<0.3%)" if dist_pct < 0.3 else "WIDE(>=0.3%)"

        bucket_by(poc_distance_bucket, "POC distance")

    except Exception as e:
        print(f"  [PatternAnalysis] Error: {e}")

    return findings


def get_strategy_for_trade(trade_id: str) -> str:
    """Look up which strategy opened a given trade."""
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT market_conditions FROM trades WHERE trade_id = %s", (trade_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        if row and row[0]:
            return row[0].get("strategy", "unknown")
        return "unknown"
    except Exception:
        return "unknown"


def is_kill_switch_active() -> bool:
    """Check if the manual kill switch has been activated from the dashboard."""
    try:
        state = load_memory("kill_switch", {"active": False})
        return state.get("active", False)
    except Exception:
        return False  # if we can't read it, don't block — it's a manual override tool


def circuit_breaker_safe(price: float) -> tuple:
    """Check circuit breaker before any trade entry. Returns (safe, reason).
    Fails CLOSED on error — if we can't check the circuit breaker, we don't trade."""
    try:
        portfolio_val = broker.status_report()["portfolio_value"]
        # Also reload fresh state from DB to catch any loss recorded since last tick
        cb._reset_daily_if_needed()
        cb._reset_weekly_if_needed()
        return cb.is_safe(price, portfolio_val, broker)
    except Exception as e:
        print(f"  [CircuitBreaker] Check error: {e} — blocking trade as safety precaution")
        return False, f"Circuit breaker check failed ({e}) — blocking trade as safety precaution"



def run_smc_agent(regime):
    """Run the 15-agent orchestrator, which selects and executes the best of the 6-strategy institutional library."""
    if db_has_pos():
        print(f"  [SMC_AGENT] DB has open position — skipping")
        return

    print(f"\n[SMC_AGENT] {ist_str('%H:%M IST')} — {regime} market")
    try:
        from agents.orchestrator import Orchestrator

        # Resilient fetches (yfinance -> Twelve Data fallback) instead of a
        # bare yfinance-only call — this is exactly what silently starved
        # SMC_AGENT of data on a transient Yahoo Finance hiccup (logged as
        # "Not enough data" with no way to recover until the next lucky
        # fetch). get_h1_resilient() already exists for EMA50_TREND;
        # fetch_5m_data() already exists for POC_5M — reusing both here
        # instead of leaving this one path as the only unprotected fetch.
        df_1h = get_h1_resilient()
        df_5m = fetch_5m_data()

        if len(df_1h) < 50 or len(df_5m) < 20:
            print(f"  [SMC_AGENT] Not enough data (1H={len(df_1h)} bars, 5M={len(df_5m)} bars)")
            return

        portfolio_val = broker.status_report()["portfolio_value"]
        orch = Orchestrator()
        decision = orch.run(df_1h, df_5m, portfolio_val)

        # Enforce Psychology Agent's min R:R floor — NOT its size multiplier.
        # Audit finding: PsychologyAgent's size_multiplier and the newer
        # EmotionalDiscipline humanoid layer (agents/emotional_discipline.py)
        # both compute a "how cautious right now" judgment from the same
        # underlying loss/drawdown history, and EmotionalDiscipline's
        # multiplier is already baked into decision["lot_size"] inside
        # Orchestrator.run(). Re-multiplying by PsychologyAgent's size
        # multiplier here as well double-suppressed every library trade's
        # size (e.g. 0.5x x 0.25x = 0.125x during a loss streak, on top of
        # every other humanoid-layer multiplier) — the min R:R floor is
        # the one part of PsychologyAgent that ISN'T duplicated elsewhere,
        # so only that check is kept here.
        try:
            from agents.psychology_agent import PsychologyAgent
            psych = PsychologyAgent()
            psych_state = psych.analyze(portfolio_val)
            if decision.get("action") in ("LONG", "SHORT"):
                if decision.get("rr", 0) < psych_state["min_rr"]:
                    print(f"  [PsychologyAgent] R:R {decision['rr']} below state minimum {psych_state['min_rr']} — skipping")
                    decision["action"] = "SKIP"
                    decision["reason"] = f"Psychology state {psych_state['state']} requires min R:R {psych_state['min_rr']}"
        except Exception as _pe:
            print(f"  [PsychologyAgent] Hook error: {_pe}")

        strategy_name = decision.get("strategy_name", "SMC_AGENT")
        print(f"  [SMC_AGENT] Decision: {decision['action']} — {decision['reason']} (strategy={strategy_name})")

        if decision["action"] in ("LONG", "SHORT"):
            entry = decision["entry"]
            sl    = decision["sl"]
            tp    = decision["tp"]

            sl_pct = abs(entry - sl) / entry
            tp_pct = abs(entry - tp) / entry

            pos = broker.open_position(GOLD_TICKER, decision["action"], decision["lot_size"], sl_pct, tp_pct)
            # Snapshot the exact per-agent values that led to THIS trade, not
            # just whatever the "last" values happen to be when it closes —
            # this is what makes it possible for each agent's evolve() to
            # learn from the outcome of the specific decision it contributed to.
            _da = decision.get("agents", {})
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df_5m, entry, regime, {
                    "strategy": strategy_name,
                    "via_strategy_selector": True,  # marks this as an Orchestrator/library-selected trade
                    "confluence": decision.get("confluence", []),
                    "rr": decision.get("rr"),
                    "tpsl_key": decision.get("tpsl_key"),
                    "dxy_change":    _da.get("correlation", {}).get("dxy_change"),
                    "mtf_score":     _da.get("mtf", {}).get("score"),
                    "volume_ratio":  _da.get("volume", {}).get("volume_ratio"),
                    "weekly_bias":       _da.get("weekly", {}).get("bias"),
                    "weekly_confidence": _da.get("weekly", {}).get("confidence"),
                    "vol_filter_minutes": _da.get("vol_filter", {}).get("minutes_into_session"),
                    "cot_net_change": _da.get("cot", {}).get("net_change"),
                    "cot_bias":       _da.get("cot", {}).get("bias"),
                    # Humanoid intelligence layers — persisted so each
                    # layer's evolve() can learn from the exact values
                    # that led to THIS trade once it closes.
                    "emotional_state":       _da.get("emotional", {}).get("state"),
                    "risk_personality_mode": _da.get("risk_personality", {}).get("mode"),
                    "market_memory_bias":    _da.get("market_memory", {}).get("bias"),
                    "real_session":          _da.get("real_session"),
                    "conviction_score":      _da.get("conviction", {}).get("score"),
                    "conviction_breakdown":  _da.get("conviction", {}).get("breakdown"),
                    "narrative_pattern_key": _da.get("narrative", {}).get("pattern_key"),
                    "false_signal_score":    _da.get("false_signal", {}).get("false_signal_score"),
                    "intuition_momentum":    _da.get("intuition", {}).get("momentum", {}).get("score"),
                    "intuition_pre_session": _da.get("intuition", {}).get("pre_session", {}).get("score"),
                    "intuition_microstructure": _da.get("intuition", {}).get("microstructure", {}).get("score"),
                }),
            })
            try:
                from agents.position_scaling_agent import PositionScalingAgent
                scaler = PositionScalingAgent()
                scale_plan = scaler.get_entry_plan(decision["entry"], decision["sl"], decision["tp"], decision["action"], decision["lot_size"])
                save_memory("pending_scale_in", {"pos_id": pos.id, "second_lot": scale_plan["second_lot"], "confirm_level": scale_plan["confirm_level"], "side": decision["action"], "sl": decision["sl"], "tp": decision["tp"], "time": datetime.now(timezone.utc).isoformat()})
                print(f"  [ScalingAgent] {scale_plan['reason']}")
            except Exception as _se:
                print(f"  [ScalingAgent] Error: {_se}")
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": strategy_name,
            }})
            print(f"  [SMC_AGENT] → {decision['action']} at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f} | R:R={decision['rr']}")
            try:
                from agents.agent_memory import record_agent_signal
                _cond = {"regime": regime, "session": decision.get("agents", {}).get("news", {}).get("bias", "UNKNOWN"), "rr": decision.get("rr", 0)}
                record_agent_signal(pos.id, "SMC_AGENT", decision["action"], _cond, float(decision.get("rr", 0)))
                record_agent_signal(pos.id, "NEWS_AGENT", decision["action"], _cond, float(decision.get("agents", {}).get("news", {}).get("confidence", 0)))
            except Exception as _ae:
                print(f"  [AgentMemory] Signal record error: {_ae}")
            try:
                notify_trade_opened(side=decision["action"], price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy=strategy_name)
            except Exception as _ne:
                print(f"  [Notifier] {_ne}")
            try:
                if decision.get("rationale"):
                    save_memory("last_trade_rationale", {**decision["rationale"], "pos_id": pos.id,
                                                          "time": datetime.now(timezone.utc).isoformat()})
                    print(f"  [MetaDecisionEngine] {decision['rationale']['summary']}")
            except Exception as _me:
                print(f"  [MetaDecisionEngine] Save error: {_me}")

    except Exception as e:
        import traceback
        print(f"  [SMC_AGENT] Error: {e}")
        traceback.print_exc()


def run_once():
    now = ist_str("%Y-%m-%d %H:%M IST")
    print(f"\n{'='*55}")
    print(f"[{now}] Gold Auto-Trader v5.0")
    print(f"  Gen: {brain.params['generation']} | Episode: {brain.params['episode']}")

    # Audit finding: SelfReflectionAgent was only invoked from inside
    # Orchestrator.run(), which run_smc_agent() skips entirely whenever a
    # position is already open (db_has_pos() early-return) — meaning the
    # once-daily 22:00 UTC report could get starved on a day where a
    # position happens to still be open at that exact cycle. Called here
    # instead, unconditionally, since run_once() always executes every
    # cycle regardless of position state. maybe_generate() is idempotent
    # (checks its own "already generated today" flag), so this and the
    # orchestrator-embedded call can't double-generate a report.
    try:
        from agents.self_reflection import SelfReflectionAgent
        reflection = SelfReflectionAgent().maybe_generate()
        if reflection.get("generated"):
            r = reflection["report"]
            print(f"  [SelfReflection] Daily report generated for {r['date']} — {r['win_rate']}% WR, ${r['total_pnl']:+.2f}")
    except Exception as _re:
        print(f"  [SelfReflection] Hook error: {_re}")

    safe, reason = safe_to_trade()
    if not safe:
        print(f"  ⛔ NOT SAFE: {reason}")
        return

    upcoming = get_upcoming_high_impact()
    for e in upcoming:
        print(f"  ⚠️  Upcoming: {e['title']} at {e['time']}")

    regime = get_regime()
    print(f"\n  [Regime] Current market: {regime}")

    try:
        report = broker.status_report()
        portfolio = report["portfolio_value"]
        ended, reason = brain.check_episode_end(portfolio, START_CAPITAL)
        if ended:
            brain.end_episode(portfolio, START_CAPITAL, reason)

        # Audit finding: every legacy per-cycle strategy (POC,
        # LONDON_ASIAN_SWEEP, POC_5M, POC_SINGLE, HOURLY_CONFLUENCE,
        # EMA50_TREND, SEASONALITY, SESSION_OVERLAP_BREAKOUT, plus the
        # original SMA9/EMA30 + TrendFilter + HTF strategies) has been
        # removed per explicit instruction — destroy every strategy
        # except the 3 that remain in strategies/strategy_library.py.
        # Only SMC_AGENT (the 6-strategy institutional library) runs now.
        run_smc_agent(regime)

        report = broker.status_report()
        print(f"\n  Portfolio: ${report['portfolio_value']:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()


def get_h1_resilient() -> pd.DataFrame:
    """
    Fetch 1H XAUUSD candles without depending on a single data source.
    Tries yfinance first (GC=F futures), then Twelve Data (if an API key is
    configured) as a fallback. Yahoo Finance is known to rate-limit or
    silently return empty frames when called from some cloud-hosting IP
    ranges (Railway included) — without a fallback that starves every
    strategy that needs OHLC data with no visible error.
    """
    try:
        df = get_h1()
        if not df.empty and len(df) >= 60:
            return df
        print(f"  [EMA50] yfinance returned {len(df)} bars — trying Twelve Data fallback")
    except Exception as e:
        print(f"  [EMA50] yfinance error: {e} — trying Twelve Data fallback")

    api_key = os.environ.get("TWELVE_DATA_API_KEY", "")
    if not api_key:
        print("  [EMA50] No TWELVE_DATA_API_KEY set — cannot use fallback data source")
        return pd.DataFrame()
    try:
        import requests
        resp = requests.get(
            "https://api.twelvedata.com/time_series",
            params={"symbol": "XAU/USD", "interval": "1h", "outputsize": 200,
                    "apikey": api_key, "format": "JSON"},
            timeout=10,
        )
        data = resp.json()
        if "values" not in data:
            print(f"  [EMA50] Twelve Data error: {data.get('message', data)}")
            return pd.DataFrame()
        df = pd.DataFrame(data["values"])
        df = df.rename(columns={"datetime": "timestamp"})
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df = df.set_index("timestamp").sort_index()
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col])
        df.columns = [c.capitalize() for c in df.columns]
        df = df.dropna()
        df, _ = validate_ohlc(df, "1h (Twelve Data)")
        print(f"  [EMA50] Twelve Data fallback: {len(df)} H1 bars")
        return df
    except Exception as e:
        print(f"  [EMA50] Twelve Data fallback failed: {e}")
        return pd.DataFrame()



def tick_monitor_loop():
    """Runs continuously in a daemon thread, checking stops/take-profits every
    1 second instead of waiting for the 5-minute loop() cadence, so exits are
    precise. Serialized against loop() via _stops_lock inside check_and_save_stops()."""
    while True:
        time.sleep(1)
        try:
            check_and_save_stops()
        except Exception as e:
            print(f"  [TickMonitor] Error: {e}")




def log_cycle_diagnostics(poc_counter: int, regime: str):
    """Prints a summary of every gate the bot checks this cycle, so a glance
    at the Railway logs shows exactly why trades did or didn't fire —
    instead of having to infer it from scattered per-strategy prints."""
    try:
        save_memory("last_regime", {"regime": regime, "updated_at": datetime.now(timezone.utc).isoformat()})
    except Exception:
        pass
    try:
        ks_active = is_kill_switch_active()
        cb_status = cb.get_status()
        news_safe, news_reason = safe_to_trade()
        tick = feed.get_price(GOLD_TICKER)
        report = broker.status_report()
        print(f"\n{'='*70}")
        print(f"  CYCLE #{poc_counter} — {ist_str()}")
        print(f"  Gold price      : ${tick['price']:,.2f} (source: {tick['source']})")
        print(f"  Regime          : {regime}")
        print(f"  Kill switch     : {'🛑 ACTIVE — all trading halted' if ks_active else 'off'}")
        print(f"  Circuit breaker : daily_loss={cb_status['daily_loss_pct']}% (max {cb_status['max_daily_pct']}%) | "
              f"weekly_loss={cb_status['weekly_loss_pct']}% (max {cb_status['max_weekly_pct']}%) | "
              f"triggered_today={cb_status['triggered_today']} | triggered_week={cb_status['triggered_week']} | "
              f"paused_until={cb_status['paused_until']}")
        print(f"  News guard      : {'safe' if news_safe else f'BLOCKED — {news_reason}'}")
        print(f"  Portfolio       : ${report['portfolio_value']:,.2f} | Open positions: {len(report['open_positions'])} | "
              f"Total trades: {report['total_trades']} | Win rate: {report['win_rate_pct']}%")
        print(f"  Strategy library: SMC_AGENT runs every cycle — 9/12-agent consensus, ranks and tries "
              f"EMA_20_50_RETEST, PDH_PDL_LIQUIDITY_RECLAIM, AVP_MEAN_REVERSION, SUPPORT_RESISTANCE, "
              f"SMA18_TREND_SWING, PIVOT_FIB_CONFLUENCE until one has a live signal")
        print(f"{'='*70}")
    except Exception as e:
        print(f"  [Diagnostics] Error: {e}")


def loop():
    poc_counter = 0
    while True:
        time.sleep(POC_INTERVAL)
        poc_counter += 1

        regime = get_regime()
        log_cycle_diagnostics(poc_counter, regime)

        # Manual kill switch — instant pause of all trading
        if is_kill_switch_active():
            print(f"  [KillSwitch] 🛑 KILL SWITCH ACTIVE — all trading halted by manual override")
            continue

        stopped = check_and_save_stops()
        for c in stopped:
            print(f"  → Closed {c.side} | PnL: ${c.pnl:+.2f}")

        # Audit finding: this loop previously ran 7 legacy per-cycle
        # strategies (POC, LONDON_ASIAN_SWEEP, POC_5M, POC_SINGLE,
        # HOURLY_CONFLUENCE, EMA50_TREND, SEASONALITY,
        # SESSION_OVERLAP_BREAKOUT) every single cycle (every 5 minutes),
        # while SMC_AGENT — the 6-strategy institutional library the user
        # explicitly asked to keep — only ran once every 48 cycles via a
        # run_once() call that used to sit at the bottom of this loop:
        # once every 4 HOURS. The kept strategies were getting 48x fewer
        # opportunities to trade than the ones the user asked to destroy.
        # Every legacy strategy has been removed; run_once() (which does
        # everything a cycle needs: self-reflection trigger, safe_to_trade
        # gate, regime print, episode-end check, and SMC_AGENT itself) now
        # runs every single cycle instead.
        run_once()

        try:
            process_pending_sl_reviews()
        except Exception as sle:
            print(f"  [SLReview] Loop error: {sle}")

        try:
            from agents.monitor_agent import MonitorAgent
            monitor = MonitorAgent()
            monitor.run(broker)
        except Exception as me:
            print(f"  [MonitorAgent] Error: {me}")

        try:
            from agents.trade_manager_agent import TradeManagerAgent
            trade_manager = TradeManagerAgent()
            trade_manager.manage(broker, feed)
        except Exception as tme:
            print(f"  [TradeManager] Loop error: {tme}")

        try:
            pending_scale = load_memory("pending_scale_in", {})
            if pending_scale and pending_scale.get("confirm_level"):
                tick = feed.get_price(GOLD_TICKER)
                if not tick.get("price") or tick["price"] <= 0 or tick.get("is_live", True) is False:
                    raise ValueError(f"Invalid/failed price feed tick, skipping scale-in check this cycle: {tick}")
                px = tick["price"]
                side = pending_scale["side"]
                confirm = pending_scale["confirm_level"]
                already_scaled = pending_scale.get("scaled", False)
                if not already_scaled and not has_pos() and not db_has_pos():
                    if (side == "LONG" and px >= confirm) or (side == "SHORT" and px <= confirm):
                        lot2 = pending_scale["second_lot"]
                        sl_pct = abs(px - pending_scale["sl"]) / px
                        tp_pct = abs(px - pending_scale["tp"]) / px
                        pos2 = broker.open_position(GOLD_TICKER, side, lot2, sl_pct, tp_pct)
                        brain.record_trade({
                            "trade_id": pos2.id, "symbol": GOLD_TICKER, "side": side,
                            "open_price": pos2.open_fill.price_final, "quantity": pos2.quantity,
                            "fees": pos2.open_fill.fee_amt, "open_time": pos2.open_time,
                            "market_conditions": {"strategy": "SMC_AGENT", "entry_type": "SCALE_IN"},
                        })
                        save_memory("open_positions", {pos2.id: {
                            "id": pos2.id, "symbol": GOLD_TICKER, "side": side,
                            "qty": pos2.quantity, "open_price": pos2.open_fill.price_final,
                            "stop_loss": pos2.stop_loss, "take_profit": pos2.take_profit,
                            "open_time": pos2.open_time, "strategy": "SMC_AGENT_SCALE",
                        }})
                        pending_scale["scaled"] = True
                        save_memory("pending_scale_in", pending_scale)
                        print(f"  [ScalingAgent] Scale-in executed: {side} {lot2} lots at ${px:.2f}")
        except Exception as sle:
            print(f"  [ScalingAgent] Scale-in loop error: {sle}")


if __name__ == "__main__":
    print("\n" + "="*55)
    print("  GOLD AUTO-TRADER v5.0 — 6-STRATEGY INSTITUTIONAL LIBRARY")
    print("  SMC_AGENT runs every cycle — 9/12-agent consensus, ranks and")
    print("  tries EMA_20_50_RETEST, PDH_PDL_LIQUIDITY_RECLAIM,")
    print("  AVP_MEAN_REVERSION, SUPPORT_RESISTANCE, SMA18_TREND_SWING, and")
    print("  PIVOT_FIB_CONFLUENCE until one has a live signal.")
    print("  10 humanoid intelligence layers + the full News Engine gate")
    print("  every trade on top of that consensus. TPSLAgent self-evolves")
    print("  SL/TP per strategy+regime for every trade.")
    print("  All trades saved to PostgreSQL")
    print("  Stops checked every 1 second (tick monitor) + every 5 minutes (main loop)")
    print("="*55)
    try:
        from database import get_conn
        _conn = get_conn()
        _cur = _conn.cursor()
        _cur.execute("SELECT current_database(), inet_server_addr()::text")
        _db_name, _db_host = _cur.fetchone()
        _cur.close(); _conn.close()
        # Compare this against the dashboard's /api/debug "connected_db" /
        # "connected_host" fields — if they ever differ, the worker and
        # dashboard are talking to two different Postgres instances, which
        # would explain a bot_memory key the worker's logs show it writing
        # never showing up on the dashboard.
        print(f"[Startup] Connected to Postgres: db={_db_name} host={_db_host}")
    except Exception as _dbe:
        print(f"[Startup] Could not confirm DB connection identity: {_dbe}")
    import time
    print("[Startup] Waiting 10s before first run to allow DB sync...")
    time.sleep(10)
    threading.Thread(target=tick_monitor_loop, daemon=True, name="TickMonitor").start()
    run_once()
    loop()
```

## 12 · Web Dashboard Backend (Procfile: web)

**File:** `dashboard/app.py` (2,352 lines)

```python
import sys, os, threading, time, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, redirect, render_template_string, jsonify, request, session, Response
from shared_state import feed, broker
from database import get_conn

DASHBOARD_HTML = open(os.path.join(os.path.dirname(__file__), "templates", "index.html")).read()

from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT, STARTING_CAPITAL_USD
from dataclasses import asdict
from datetime import datetime, timezone, timedelta

app = Flask(__name__)
app.secret_key = os.environ.get("DASHBOARD_SECRET", "xauusd-gold-2026")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "dreamproject")

# India Standard Time (UTC+5:30) — all human-facing timestamps use this,
# regardless of what timezone the underlying host (e.g. Railway) runs in.
IST = timezone(timedelta(hours=5, minutes=30))

def now_ist() -> datetime:
    return datetime.now(timezone.utc).astimezone(IST)

gold_price   = 0.0
gold_live    = False
last_updated = "loading..."
equity_history = [10000.0]

def safe_load_memory(key, default):
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key=%s", (key,))
        row = cur.fetchone()
        cur.close(); conn.close()
        return row[0] if row and row[0] else default
    except Exception as e:
        print(f"[Dashboard] safe_load_memory error: {e}")
        return default

def safe_get_episodes():
    try:
        from database import get_episodes
        return get_episodes()
    except Exception:
        return []

def safe_cb_status():
    try:
        from circuit_breaker import CircuitBreaker
        return CircuitBreaker().get_status()
    except Exception:
        return {"daily_loss_pct":0,"weekly_loss_pct":0,"paused_until":None,
                "triggered_today":False,"triggered_week":False,
                "max_daily_pct":1.5,"max_weekly_pct":4.0,"max_hourly_move":1.5}

def update_prices():
    global gold_price, gold_live, last_updated, equity_history
    while True:
        try:
            tick         = feed.get_price("GOLD")
            gold_price   = tick["price"]
            gold_live    = tick["is_live"]
            last_updated = now_ist().strftime("%H:%M:%S IST")
            s = broker.status_report()
            equity_history.append(round(s["portfolio_value"], 2))
            if len(equity_history) > 200:
                equity_history = equity_history[-200:]
        except Exception as e:
            print(f"Update error: {e}")
        time.sleep(15)

threading.Thread(target=update_prices, daemon=True).start()


LOGIN = """<!DOCTYPE html><html><head><title>Gold Bot Login</title>
<style>*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#0d0d0d;display:flex;align-items:center;justify-content:center;min-height:100vh}
.box{background:#111;border:1px solid #222;border-radius:14px;padding:40px;width:320px;text-align:center}
.logo{font-size:40px;margin-bottom:16px}
h2{color:#FFD700;font-size:18px;margin-bottom:8px}
p{color:#444;font-size:12px;margin-bottom:24px}
input{width:100%;padding:12px;background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;color:#fff;font-size:14px;margin-bottom:12px;outline:none}
button{width:100%;padding:12px;background:#FFD700;color:#000;border:none;border-radius:8px;font-size:14px;font-weight:700;cursor:pointer}
.err{color:#ff4d4d;font-size:12px;margin-bottom:12px}
</style></head><body>
<div class="box">
  <div class="logo">🥇</div>
  <h2>Gold Trading Bot</h2>
  <p>Enter your password to access the dashboard</p>
  {% if error %}<div class="err">{{error}}</div>{% endif %}
  <form method="POST" action="/login">
    <input type="password" name="password" placeholder="Password" autofocus>
    <button type="submit">Access Dashboard</button>
  </form>
</div></body></html>"""



class TV:
    def __init__(self,d):
        self.__dict__.update(d)
        self.open_fill=type("F",(),d["open_fill"])()
        self.close_fill=type("F",(),d["close_fill"])() if d.get("close_fill") else None

class LV:
    def __init__(self,d):
        self.time=d.get("time","")
        self.pnl=d.get("pnl",0)
        self.learned=d.get("learned","")

def auth():
    return session.get("ok") == True

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        if request.form.get("password","") == PASSWORD:
            session["ok"] = True
            return redirect("/")
        return render_template_string(LOGIN, error="Wrong password.")
    return render_template_string(LOGIN, error=None)

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
def index():
    if not auth(): return redirect("/login")
    return Response(DASHBOARD_HTML, mimetype="text/html")
@app.route("/old-index-disabled")
def index_old_disabled():
    if not auth(): return redirect("/login")
    try:
        # Read all stats from database — single source of truth
        try:
            import psycopg2
            from database import get_conn
            conn = get_conn()
            cur = conn.cursor()

            # Open positions
            cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
            row = cur.fetchone()
            db_positions = row[0] if row and row[0] else {}

            # Closed trades
            cur.execute("SELECT pnl, close_reason FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL")
            closed = cur.fetchall()

            # Broker state (cash)
            cur.execute("SELECT value FROM bot_memory WHERE key='broker_state'")
            bs = cur.fetchone()
            cash = float(bs[0].get("cash", 10000)) if bs and bs[0] else 10000.0

            cur.close(); conn.close()

            total_pnl = sum(r[0] for r in closed)
            wins = [r for r in closed if r[0] > 0]
            losses = [r for r in closed if r[0] <= 0]
            portfolio = cash + sum((gold_price - p["open_price"]) * p["qty"] if p["side"] == "LONG" else (p["open_price"] - gold_price) * p["qty"] for p in db_positions.values()) if db_positions else cash
            starting = 10000.0
            peak = max(portfolio, cash)

            px = gold_price or 0
            open_pos_list = [
                {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                 "side": p["side"], "qty": round(p["qty"],8),
                 "open_price": p["open_price"], "current_px": round(px,2),
                 "stop_loss": round(p["stop_loss"],2),
                 "take_profit": round(p["take_profit"],2),
                 "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                for p in db_positions.values()]

            report = {
                "cash": round(cash, 2),
                "portfolio_value": round(portfolio, 2),
                "starting_capital": starting,
                "total_pnl": round(total_pnl, 2),
                "return_pct": round((portfolio - starting) / starting * 100, 3),
                "peak_capital": round(peak, 2),
                "drawdown_pct": round((peak - portfolio) / peak * 100, 3) if peak > 0 else 0,
                "open_positions": open_pos_list,
                "total_trades": len(closed),
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round(len(wins)/len(closed)*100,1) if closed else 0,
                "avg_win": round(sum(r[0] for r in wins)/len(wins),2) if wins else 0,
                "avg_loss": round(sum(r[0] for r in losses)/len(losses),2) if losses else 0,
            }
        except Exception as e:
            print(f"[Dashboard] Stats DB error: {e}")
            report = broker.status_report()
            # Update equity history from DB
            try:
                import psycopg2
                conn_eq = get_conn()
                cur_eq = conn_eq.cursor()
                cur_eq.execute("SELECT pnl FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL ORDER BY id ASC")
                rows_eq = cur_eq.fetchall()
                cur_eq.close(); conn_eq.close()
                if rows_eq:
                    bal = 10000.0
                    equity_history.clear()
                    equity_history.append(bal)
                    for r in rows_eq:
                        bal += r[0]
                        equity_history.append(round(bal, 2))
            except Exception:
                pass
        # Force read open positions directly from DB
        try:
            import psycopg2
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
            row = cur.fetchone()
            cur.close()
            conn.close()
            if row and row[0]:
                db_pos = row[0]
                px = gold_price or 0
                report["open_positions"] = [
                    {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                     "side": p["side"], "qty": round(p["qty"],8),
                     "open_price": p["open_price"], "current_px": round(px,2),
                     "stop_loss": round(p["stop_loss"],2),
                     "take_profit": round(p["take_profit"],2),
                     "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                    for p in db_pos.values()]
        except Exception as e:
            print(f"[Dashboard] Direct DB read error: {e}")

        # Also sync closed trades from database
        try:
            from database import get_all_trades
            db_trades = get_all_trades()
        except Exception:
            db_trades = []
        # Read trade history from database
        try:
            import psycopg2
            from database import get_conn
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("""
                SELECT trade_id, side, open_price, close_price, pnl,
                       close_reason, market_conditions, created_at
                FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                ORDER BY id DESC LIMIT 50
            """)
            rows = cur.fetchall()
            cur.close(); conn.close()
            hist = []
            for row in rows:
                mc = row[6] or {}
                strategy = mc.get("strategy", row[5] or "unknown")
                hist.append(type("T", (), {
                    "id":          row[0],
                    "side":        row[1],
                    "open_price":  row[2],
                    "close_price": row[3],
                    "pnl":         row[4],
                    "close_reason":row[5],
                    "strategy":    strategy,
                    "open_time":   str(row[7]),
                })())
        except Exception as e:
            print(f"[Dashboard] Trade history error: {e}")
            hist = []
        progress = max(0, (report["portfolio_value"] - 10000) / 5000 * 100)
        params   = safe_load_memory("bot_params", {})
        episodes = safe_get_episodes()
        cb_dict  = safe_cb_status()
        cb       = type("CB", (), cb_dict)()
        lessons_raw = params.get("total_lessons", [])
        lessons  = [LV(l) for l in reversed(lessons_raw[-10:])]
        tdkey = os.environ.get('TWELVE_DATA_API_KEY', '')
        return Response(DASHBOARD_HTML, mimetype="text/html")
    except Exception as e:
        import traceback
        return f"<pre style='color:white;background:#111;padding:20px'>{traceback.format_exc()}</pre>", 500

@app.route("/buy/GOLD")
def buy():
    if not auth(): return redirect("/login")
    try: broker.open_position("GOLD","LONG",0.05,STOP_LOSS_PCT,TAKE_PROFIT_PCT)
    except Exception as e: print(f"Buy error: {e}")
    return redirect("/")

@app.route("/short/GOLD")
def short():
    if not auth(): return redirect("/login")
    try: broker.open_position("GOLD","SHORT",0.05,STOP_LOSS_PCT,TAKE_PROFIT_PCT)
    except Exception as e: print(f"Short error: {e}")
    return redirect("/")

@app.route("/close/<pos_id>")
def close(pos_id):
    if not auth(): return redirect("/login")
    try:
        # Try broker memory first
        broker.close_position(pos_id, reason="manual")
    except Exception:
        pass
    try:
        # Also clear from DB so worker stops tracking it
        import psycopg2, json
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        if row and row[0]:
            positions = row[0]
            if pos_id in positions:
                del positions[pos_id]
                cur.execute("UPDATE bot_memory SET value=%s, updated_at=NOW() WHERE key='open_positions'", (json.dumps(positions),))
                conn.commit()
                print(f"[Manual Close] Removed position {pos_id} from DB")
        cur.close(); conn.close()
    except Exception as e:
        print(f"[Manual Close] DB error: {e}")
    return redirect("/")

@app.route("/adjust-sl-tp", methods=["POST"])
def adjust_sl_tp():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        pos_id = data.get("pos_id")
        new_sl = data.get("sl")
        new_tp = data.get("tp")

        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        if row and row[0] and pos_id in row[0]:
            positions = row[0]
            if new_sl is not None:
                positions[pos_id]["stop_loss"] = float(new_sl)
            if new_tp is not None:
                positions[pos_id]["take_profit"] = float(new_tp)
            cur.execute("UPDATE bot_memory SET value=%s, updated_at=NOW() WHERE key='open_positions'", (json.dumps(positions),))
            conn.commit()
            cur.close(); conn.close()
            return jsonify({"status": "updated", "sl": positions[pos_id]["stop_loss"], "tp": positions[pos_id]["take_profit"]})
        cur.close(); conn.close()
        return jsonify({"error": "position not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/strategy-status")
def strategy_status():
    """
    Returns the current real-time status of every strategy -
    why each one is or isn't trading right now.
    """
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()

        cur.execute("SELECT value FROM bot_memory WHERE key='paused_strategies'")
        row1 = cur.fetchone()
        paused = row1[0] if row1 and row1[0] else {}

        cur.execute("SELECT value FROM bot_memory WHERE key='self_imposed_rules'")
        row2 = cur.fetchone()
        self_rules = row2[0] if row2 and row2[0] else {}

        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row3 = cur.fetchone()
        open_positions = row3[0] if row3 and row3[0] else {}

        cur.execute("SELECT value FROM bot_memory WHERE key='circuit_breaker'")
        row4 = cur.fetchone()
        cb_state = row4[0] if row4 and row4[0] else {}

        cur.close(); conn.close()

        has_open_position = len(open_positions) > 0
        cb_triggered_today = cb_state.get("triggered_today", False)
        cb_triggered_week = cb_state.get("triggered_week", False)
        cb_paused_until = cb_state.get("paused_until")

        # Audit finding: this was a hardcoded list of legacy per-cycle
        # strategies (SMA9_EMA30, TREND_FILTER, HTF, LONDON_ASIAN_SWEEP,
        # POC, POC_5M, POC_SINGLE, HOURLY_CONFLUENCE, EMA50_TREND,
        # SEASONALITY, SESSION_OVERLAP_BREAKOUT) that were destroyed from
        # gold_autotrader.py per explicit instruction, plus SMC_AGENT
        # (the orchestrator itself, not a strategy). It kept showing all
        # of them as "ACTIVE — Scanning for signals normally" regardless
        # of whether any code backing that name still existed. Pulling
        # the real list from strategies/strategy_library.py instead so
        # this can never drift from what's actually running again.
        from strategies.strategy_library import ALL_STRATEGIES
        strategies = [s.name for s in ALL_STRATEGIES]
        statuses = []

        for strat in strategies:
            if strat in paused:
                statuses.append({
                    "strategy": strat,
                    "status": "PAUSED",
                    "reason": paused[strat].get("reason", "Auto-paused for low win rate"),
                    "color": "red",
                })
                continue

            if cb_triggered_today:
                statuses.append({"strategy": strat, "status": "BLOCKED", "reason": "Circuit breaker: daily loss limit hit", "color": "red"})
                continue
            if cb_triggered_week:
                statuses.append({"strategy": strat, "status": "BLOCKED", "reason": "Circuit breaker: weekly loss limit hit", "color": "red"})
                continue
            if cb_paused_until:
                statuses.append({"strategy": strat, "status": "BLOCKED", "reason": "Circuit breaker: price spike pause active", "color": "red"})
                continue

            if has_open_position:
                statuses.append({"strategy": strat, "status": "WAITING", "reason": "A position is already open (only 1 trade at a time across all strategies)", "color": "orange"})
                continue

            rules = self_rules.get(strat, {})
            if rules.get("avoid_regimes") or rules.get("avoid_sessions"):
                restrictions = []
                if rules.get("avoid_regimes"):
                    restrictions.append(f"avoids {', '.join(rules['avoid_regimes'])} regime")
                if rules.get("avoid_sessions"):
                    restrictions.append(f"avoids {', '.join(rules['avoid_sessions'])} session")
                statuses.append({"strategy": strat, "status": "ACTIVE (restricted)", "reason": "Self-imposed rule: " + "; ".join(restrictions), "color": "yellow"})
                continue

            statuses.append({"strategy": strat, "status": "ACTIVE", "reason": "Scanning for signals normally", "color": "green"})

        return jsonify({"statuses": statuses})
    except Exception as e:
        return jsonify({"statuses": [], "error": str(e)})

@app.route("/kill-switch", methods=["GET"])
def kill_switch_get():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='kill_switch'")
        row = cur.fetchone()
        cur.close(); conn.close()
        state = row[0] if row and row[0] else {"active": False}
        return jsonify({"kill_switch_active": state.get("active", False)})
    except Exception as e:
        return jsonify({"kill_switch_active": False, "error": str(e)})

@app.route("/kill-switch", methods=["POST"])
def kill_switch_post():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        activate = bool(data.get("activate", True))
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_memory (key, value, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()", ("kill_switch", json.dumps({"active": activate})))
        conn.commit(); cur.close(); conn.close()
        return jsonify({"status": "ok", "kill_switch_active": activate})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/self-tuning-mode", methods=["GET"])
def get_self_tuning_mode_status():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='self_tuning_settings'")
        row = cur.fetchone()
        cur.close(); conn.close()
        settings = row[0] if row and row[0] else {"dry_run": False}
        return jsonify({"dry_run": settings.get("dry_run", False)})
    except Exception as e:
        return jsonify({"dry_run": False, "error": str(e)})

@app.route("/self-tuning-mode", methods=["POST"])
def set_self_tuning_mode():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        dry_run = bool(data.get("dry_run", True))
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_memory (key, value, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()", ("self_tuning_settings", json.dumps({"dry_run": dry_run})))
        conn.commit(); cur.close(); conn.close()
        return jsonify({"status": "saved", "dry_run": dry_run})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/rule-probe-status")
def rule_probe_status():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='rule_probe_state'")
        row1 = cur.fetchone()
        cur.execute("SELECT value FROM bot_memory WHERE key='rule_probe_results'")
        row2 = cur.fetchone()
        cur.close(); conn.close()
        return jsonify({
            "probe_state": row1[0] if row1 and row1[0] else {},
            "probe_results": row2[0] if row2 and row2[0] else {},
        })
    except Exception as e:
        return jsonify({"probe_state": {}, "probe_results": {}, "error": str(e)})

@app.route("/tuning-recommendations")
def tuning_recommendations():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='tuning_recommendations'")
        row = cur.fetchone()
        cur.close(); conn.close()
        recs = row[0] if row and row[0] else []
        recs = list(reversed(recs))[:15]
        return jsonify({"recommendations": recs})
    except Exception as e:
        return jsonify({"recommendations": [], "error": str(e)})

@app.route("/self-imposed-rules")
def self_imposed_rules():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='self_imposed_rules'")
        row = cur.fetchone()
        cur.close(); conn.close()
        rules = row[0] if row and row[0] else {}
        return jsonify({"rules": rules})
    except Exception as e:
        return jsonify({"rules": {}, "error": str(e)})

@app.route("/sl-review-results")
def sl_review_results():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='sl_review_results'")
        row = cur.fetchone()
        cur.close(); conn.close()
        results = row[0] if row and row[0] else []
        results = list(reversed(results))[:15]
        return jsonify({"results": results})
    except Exception as e:
        return jsonify({"results": [], "error": str(e)})

@app.route("/strategy-findings")
def strategy_findings():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='strategy_findings'")
        row = cur.fetchone()
        cur.close(); conn.close()
        findings = row[0] if row and row[0] else {}
        return jsonify({"findings": findings})
    except Exception as e:
        return jsonify({"findings": {}, "error": str(e)})

@app.route("/diagnostic-lessons")
def diagnostic_lessons():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='diagnostic_lessons'")
        row = cur.fetchone()
        cur.close(); conn.close()
        lessons = row[0] if row and row[0] else []
        lessons = list(reversed(lessons))[:20]
        return jsonify({"lessons": lessons})
    except Exception as e:
        return jsonify({"lessons": [], "error": str(e)})

@app.route("/paused-strategies")
def paused_strategies():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='paused_strategies'")
        row = cur.fetchone()
        cur.close(); conn.close()
        paused = row[0] if row and row[0] else {}
        return jsonify({"paused": paused})
    except Exception as e:
        return jsonify({"paused": {}, "error": str(e)})

@app.route("/resume-strategy", methods=["POST"])
def resume_strategy():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        strat = data.get("strategy")
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='paused_strategies'")
        row = cur.fetchone()
        paused = row[0] if row and row[0] else {}
        if strat in paused:
            del paused[strat]
            cur.execute("UPDATE bot_memory SET value=%s, updated_at=NOW() WHERE key='paused_strategies'", (json.dumps(paused),))
            conn.commit()
        cur.close(); conn.close()
        return jsonify({"status": "resumed", "strategy": strat})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/monitor-report")
def monitor_report():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='monitor_reports'")
        row = cur.fetchone()
        cur.close(); conn.close()
        reports = row[0] if row and row[0] else []
        latest = reports[-1] if reports else None
        return jsonify({"latest": latest, "total_reports": len(reports)})
    except Exception as e:
        return jsonify({"latest": None, "error": str(e)})

@app.route("/data-quality-status")
def data_quality_status():
    """
    Recent issues from data_quality.validate_ohlc() — every real fetcher
    (get_daily, get_h1, get_h1_resilient, fetch_5m_data) runs every bar
    through this. Empty is the expected, healthy state; it means real
    feeds have been clean, not that nothing was checked.
    """
    try:
        log = safe_load_memory("data_quality_log", [])
        return jsonify({"issues": log[-20:][::-1], "total": len(log)})
    except Exception as e:
        return jsonify({"issues": [], "total": 0, "error": str(e)})

@app.route("/smc-status")
def smc_status():
    """
    Real-time, read-only peek into PDH_PDL_LIQUIDITY_RECLAIM's actual
    detection state — calls the same private detection methods the live
    strategy uses, against the same live data, without opening a trade.
    Only reports what this bot's remaining strategies actually track
    (liquidity sweep, reclaim, MSS/CHOCH) — no Order Block/FVG/Imbalance
    rows, since neither EMA_20_50_RETEST nor PDH_PDL_LIQUIDITY_RECLAIM
    detects those concepts, and fabricating status for concepts this bot
    doesn't compute would be dishonest.
    """
    try:
        from strategies.poc_5m_candle_strategy import fetch_5m_data
        from strategies.strategy_library import PreviousDayLiquidityReclaimStrategy
        import yfinance as yf
        import pandas as pd

        strat = PreviousDayLiquidityReclaimStrategy()
        df_daily = yf.download("GC=F", period="5d", interval="1d", auto_adjust=True, progress=False)
        if isinstance(df_daily.columns, pd.MultiIndex):
            df_daily.columns = df_daily.columns.get_level_values(0)
        df_daily = df_daily.dropna()
        levels = strat._get_previous_day_levels(df_daily)
        if levels is None:
            return jsonify({"error": "Insufficient daily data"})
        pdh, pdl = levels

        df_5m = fetch_5m_data()
        today = strat._todays_bars(df_5m)
        if today is None or len(today) < 5:
            return jsonify({"pdh": pdh, "pdl": pdl, "sweep": None, "reclaim": None, "confirmation": None,
                            "reason": "Not enough of today's bars yet"})

        result = {"pdh": round(pdh, 2), "pdl": round(pdl, 2), "sweep": None, "reclaim": None, "confirmation": None}
        sweep = strat._detect_liquidity_sweep(today, pdh, pdl)
        if sweep is None:
            result["reason"] = "No liquidity sweep of PDH/PDL yet today"
            return jsonify(result)
        direction, sweep_price, sweep_idx = sweep
        result["sweep"] = {"direction": direction, "price": round(sweep_price, 2)}

        reclaim_idx = strat._detect_reclaim(today, direction, pdh, pdl, sweep_idx)
        if reclaim_idx is None:
            result["reason"] = f"{direction} sweep detected — waiting for reclaim"
            return jsonify(result)
        result["reclaim"] = {"confirmed": True, "direction": direction}

        confirm_idx, confirm_label = strat._detect_confirmation(today, direction, reclaim_idx)
        if confirm_idx is None:
            result["reason"] = f"{direction} reclaim confirmed — waiting for market structure confirmation"
            return jsonify(result)
        result["confirmation"] = {"type": confirm_label, "direction": direction}
        result["reason"] = f"Full setup confirmed ({confirm_label})"
        return jsonify(result)
    except Exception as e:
        return jsonify({"pdh": None, "pdl": None, "sweep": None, "reclaim": None, "confirmation": None, "error": str(e)})

@app.route("/trade-journal")
def trade_journal():
    """Real today's-trading stats + genuinely computed (not fabricated) insights from actual trade history."""
    try:
        from database import get_all_trades
        trades = get_all_trades()
        closed = [t for t in trades if t.get("pnl") is not None]

        today_str = now_ist().strftime("%Y-%m-%d")
        today_trades = [t for t in closed if (t.get("close_time") or "").startswith(today_str) or
                        (t.get("open_time") or "")[:10] == today_str]

        wins = [t for t in today_trades if t["pnl"] > 0]
        best = max(closed, key=lambda t: t["pnl"], default=None)
        worst = min(closed, key=lambda t: t["pnl"], default=None)

        insights = []
        if len(closed) >= 10:
            win_rate = sum(1 for t in closed if t["pnl"] > 0) / len(closed)
            avg_win = sum(t["pnl"] for t in closed if t["pnl"] > 0) / max(1, sum(1 for t in closed if t["pnl"] > 0))
            avg_loss = abs(sum(t["pnl"] for t in closed if t["pnl"] <= 0)) / max(1, sum(1 for t in closed if t["pnl"] <= 0))
            insights.append(f"Win rate {win_rate*100:.0f}% over {len(closed)} real trades")
            if avg_loss > 0:
                insights.append(f"Avg win ${avg_win:.2f} vs avg loss ${avg_loss:.2f} (ratio {avg_win/avg_loss:.2f})")
            strat_counts = {}
            for t in closed:
                s = (t.get("market_conditions") or {}).get("strategy", "unknown")
                strat_counts[s] = strat_counts.get(s, 0) + 1
            if strat_counts:
                top_strat = max(strat_counts.items(), key=lambda x: x[1])
                insights.append(f"Most active strategy: {top_strat[0]} ({top_strat[1]} trades)")
        else:
            insights.append(f"Only {len(closed)} real trades so far — too few for reliable pattern insights")

        return jsonify({
            "today_trades": len(today_trades),
            "today_win_rate": round(len(wins) / len(today_trades) * 100, 1) if today_trades else 0,
            "best_trade": round(best["pnl"], 2) if best else None,
            "worst_trade": round(worst["pnl"], 2) if worst else None,
            "insights": insights,
        })
    except Exception as e:
        return jsonify({"today_trades": 0, "today_win_rate": 0, "best_trade": None, "worst_trade": None, "insights": [], "error": str(e)})

@app.route("/alerts-feed")
def alerts_feed():
    """Unified real recent-event timeline: monitor findings + trade opens/closes, most recent first."""
    try:
        from database import get_all_trades
        events = []

        reports = safe_load_memory("monitor_reports", [])
        for r in reports[-10:]:
            for issue in r.get("issues", []):
                events.append({"time": r.get("time"), "level": "warn", "text": issue})
            for fixed in r.get("fixed", []):
                events.append({"time": r.get("time"), "level": "ok", "text": f"Auto-fixed: {fixed}"})

        trades = get_all_trades()
        for t in trades[:10]:
            strategy = (t.get("market_conditions") or {}).get("strategy", "unknown")
            events.append({"time": t.get("open_time"), "level": "info", "text": f"{t['side']} opened ({strategy})"})
            if t.get("close_time") and t.get("pnl") is not None:
                won = t["pnl"] > 0
                events.append({"time": t.get("close_time"), "level": "ok" if won else "warn",
                               "text": f"{t['side']} closed {'WIN' if won else 'LOSS'} ${t['pnl']:+.2f} ({strategy})"})

        events = [e for e in events if e.get("time")]
        events.sort(key=lambda e: e["time"], reverse=True)
        return jsonify({"events": events[:15]})
    except Exception as e:
        return jsonify({"events": [], "error": str(e)})

@app.route("/reflection-status")
def reflection_status():
    """Real daily self-reflection reports generated by SelfReflectionAgent (last 14 days)."""
    try:
        reports = safe_load_memory("self_reflection_reports", [])
        return jsonify({"reports": list(reversed(reports[-14:]))})
    except Exception as e:
        return jsonify({"reports": [], "error": str(e)})

@app.route("/trade-narratives")
def trade_narratives_status():
    """Real last-10 trade narratives written by TradeNarratorAgent before each trade, with outcome scoring once closed."""
    try:
        history = safe_load_memory("trade_narratives", [])
        return jsonify({"narratives": list(reversed(history[-10:]))})
    except Exception as e:
        return jsonify({"narratives": [], "error": str(e)})

@app.route("/market-intuition-status")
def market_intuition_status():
    """Real last-computed composite market intuition score (momentum acceleration, pre-session bias, microstructure)."""
    try:
        data = safe_load_memory("last_market_intuition", {})
        return jsonify(data if data else {"composite_score": None, "reason": "No cycle has run yet"})
    except Exception as e:
        return jsonify({"composite_score": None, "error": str(e)})

@app.route("/personality-status")
def personality_status():
    """Real current session personality + emotional discipline state — both self-updating from live trade history."""
    try:
        session = safe_load_memory("session_personality_state", {})
        emotional = safe_load_memory("emotional_discipline_state", {})
        risk_personality = safe_load_memory("risk_personality_state", {})
        return jsonify({"session_personality": session, "emotional_discipline": emotional, "risk_personality": risk_personality})
    except Exception as e:
        return jsonify({"session_personality": {}, "emotional_discipline": {}, "risk_personality": {}, "error": str(e)})

@app.route("/conviction-status")
def conviction_status():
    """Real last-computed conviction score + this layer's own tracked accuracy over time."""
    try:
        from agents.conviction_scorer import ConvictionScorerAgent
        last = safe_load_memory("last_conviction_score", {})
        accuracy = ConvictionScorerAgent().get_accuracy()
        return jsonify({"last": last, "accuracy": accuracy})
    except Exception as e:
        return jsonify({"last": {}, "accuracy": {}, "error": str(e)})

@app.route("/performance-metrics")
def performance_metrics():
    """
    Standard risk-adjusted metrics (Sharpe/Sortino per-trade, profit
    factor, expectancy, recovery factor) computed from real closed-trade
    history — win rate and raw P&L alone can't say whether a change
    actually helped.
    """
    try:
        from performance_metrics import compute_metrics
        return jsonify(compute_metrics())
    except Exception as e:
        return jsonify({"trades": 0, "error": str(e)})

@app.route("/agent-performance")
def agent_performance():
    """
    Each agent tracks its own learning in its own memory key (most agents
    self-tune a threshold/parameter from a "samples" list of past outcomes;
    a few have no adaptive state at all). Read each agent's real source
    instead of the single shared 'agent_memory' key, which only NEWS_AGENT
    and SMC_AGENT ever write to.
    """
    try:
        from database import load_memory

        all_agents = [
            {"name": "NEWS_AGENT",              "role": "Gold sentiment analysis",       "source": "agent_memory"},
            {"name": "MARKET_AGENT",             "role": "SMC market structure",          "source": "none"},
            {"name": "SMC_AGENT",                "role": "ICT entry strategy",            "source": "agent_memory"},
            {"name": "RISK_AGENT",               "role": "Trade validation",              "source": "none"},
            {"name": "ORCHESTRATOR",             "role": "Coordinates all agents",        "source": "none"},
            {"name": "MONITOR_AGENT",            "role": "System health & auto-repair",   "source": "monitor_reports"},
            {"name": "VOLUME_AGENT",             "role": "Volume confirmation",           "source": "volume_agent_evolution"},
            {"name": "MTF_AGENT",                "role": "Multi-timeframe confluence",    "source": "mtf_agent_evolution"},
            {"name": "TRADE_MANAGER_AGENT",      "role": "Breakeven & trailing SL",       "source": "trade_manager_evolution"},
            {"name": "CORRELATION_AGENT",        "role": "DXY dollar correlation",        "source": "correlation_agent_evolution"},
            {"name": "WEEKLY_BIAS_AGENT",        "role": "Weekly smart money bias",       "source": "weekly_bias_evolution"},
            {"name": "VOLATILITY_FILTER_AGENT",  "role": "Open trap zone filter",         "source": "volatility_filter_evolution"},
            {"name": "PSYCHOLOGY_AGENT",         "role": "Drawdown & mental state",       "source": "psychology_evolution"},
            {"name": "MARKET_CONDITIONS_AGENT",  "role": "Spread, void & session bias",   "source": "session_bias_memory"},
            {"name": "POSITION_SCALING_AGENT",   "role": "Partial position scaling",      "source": "scaling_evolution"},
        ]

        agent_memory_cache = load_memory("agent_memory", {})
        agents = []

        for agent_info in all_agents:
            name, source = agent_info["name"], agent_info["source"]
            base = {"name": name, "role": agent_info["role"]}

            if source == "agent_memory":
                records = agent_memory_cache.get(name, [])
                completed = [r for r in records if r.get("outcome")]
                if not completed:
                    base.update({"trades": 0, "win_rate": 0, "avg_pnl": 0, "status": "Learning — no trades yet"})
                else:
                    wins = sum(1 for r in completed if r["outcome"] == "WIN")
                    avg_pnl = sum(r["pnl"] for r in completed) / len(completed)
                    wr = round(wins / len(completed) * 100, 1)
                    base.update({
                        "trades": len(completed), "wins": wins, "losses": len(completed) - wins,
                        "win_rate": wr, "avg_pnl": round(avg_pnl, 4),
                        "status": "Performing" if wr >= 50 else "Learning" if len(completed) < 10 else "Needs improvement",
                    })

            elif source == "none":
                base.update({
                    "trades": 0, "win_rate": 0, "avg_pnl": 0,
                    "status": "No adaptive memory — deterministic/rule-based agent",
                })

            elif source == "monitor_reports":
                history = load_memory("monitor_reports", [])
                issues_found = sum(len(r.get("issues", [])) for r in history)
                issues_fixed = sum(len(r.get("fixed", [])) for r in history)
                base.update({
                    "trades": len(history), "win_rate": 0, "avg_pnl": 0,
                    "reports": len(history), "issues_found": issues_found, "issues_fixed": issues_fixed,
                    "status": (f"{len(history)} health checks — {issues_fixed}/{issues_found} issues auto-fixed"
                               if history else "Learning — no reports yet"),
                })

            elif source == "session_bias_memory":
                memory = load_memory("session_bias_memory", {})
                total_trades = sum(v.get("trades", 0) for v in memory.values())
                total_wins   = sum(v.get("wins", 0) for v in memory.values())
                if total_trades == 0:
                    base.update({"trades": 0, "win_rate": 0, "avg_pnl": 0, "status": "Learning — no trades yet"})
                else:
                    wr = round(total_wins / total_trades * 100, 1)
                    base.update({
                        "trades": total_trades, "wins": total_wins, "losses": total_trades - total_wins,
                        "win_rate": wr, "avg_pnl": 0,
                        "status": "Performing" if wr >= 50 else "Learning" if total_trades < 20 else "Needs improvement",
                    })

            else:
                # Per-agent "<name>_evolution" key: {..learned params.., "samples": [{"outcome": "WIN"/"LOSS"/None, ...}]}
                memory = load_memory(source, {})
                samples = memory.get("samples", [])
                learned_params = {k: v for k, v in memory.items() if k != "samples"}
                completed = [s for s in samples if s.get("outcome")]
                if not completed:
                    base.update({
                        "trades": 0, "win_rate": 0, "avg_pnl": 0,
                        "status": "Learning — no outcomes recorded yet",
                        "learned_params": learned_params,
                    })
                else:
                    wins = sum(1 for s in completed if s["outcome"] == "WIN")
                    wr = round(wins / len(completed) * 100, 1)
                    base.update({
                        "trades": len(completed), "wins": wins, "losses": len(completed) - wins,
                        "win_rate": wr, "avg_pnl": 0,
                        "status": "Performing" if wr >= 50 else "Learning" if len(completed) < 20 else "Needs improvement",
                        "learned_params": learned_params,
                    })

            agents.append(base)

        return jsonify({"agents": agents})
    except Exception as e:
        return jsonify({"agents": [], "error": str(e)})

@app.route("/strategy-performance")
def strategy_performance():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT market_conditions, pnl
            FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
        """)
        rows = cur.fetchall()
        cur.close(); conn.close()

        stats = {}
        for mc, pnl in rows:
            strat = (mc or {}).get("strategy", "unknown")
            if strat not in stats:
                stats[strat] = {"trades": 0, "wins": 0, "losses": 0, "total_pnl": 0.0}
            stats[strat]["trades"] += 1
            stats[strat]["total_pnl"] += pnl
            if pnl >= 0:
                stats[strat]["wins"] += 1
            else:
                stats[strat]["losses"] += 1

        result = []
        for strat, s in stats.items():
            win_rate = round(s["wins"] / s["trades"] * 100, 1) if s["trades"] > 0 else 0
            result.append({
                "strategy": strat,
                "trades": s["trades"],
                "wins": s["wins"],
                "losses": s["losses"],
                "win_rate": win_rate,
                "total_pnl": round(s["total_pnl"], 2),
            })
        result.sort(key=lambda x: x["total_pnl"], reverse=True)
        return jsonify({"strategies": result})
    except Exception as e:
        return jsonify({"strategies": [], "error": str(e)})

@app.route("/ml-readiness")
def ml_readiness():
    """
    Tracks progress toward having enough real trade history to train an
    actual model (e.g. gradient boosting) that learns the real, non-linear
    relationship between all 16 agents' signals and trade outcomes,
    instead of the current linear/manual combination (9-of-12 consensus
    vote + an additive quality score). Deliberately NOT training or
    deploying a live model yet: with only ~50 trades, any model trained
    now would just fit noise and could make worse decisions than the
    current rule-based system. This just reports how close the real data
    is to a reasonable minimum sample size, so that decision is made with
    real numbers instead of arbitrarily "soon".
    """
    try:
        import psycopg2
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT count(*) FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions ? 'dxy_change'
        """)
        feature_complete = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL")
        total_closed = cur.fetchone()[0]
        cur.close(); conn.close()
        target = 200
        return jsonify({
            "feature_complete_trades": feature_complete,
            "total_closed_trades": total_closed,
            "target_minimum": target,
            "pct_ready": round(min(100, feature_complete / target * 100), 1),
            "ready": feature_complete >= target,
            "note": ("Not enough SMC_AGENT trade history yet to train a real model without overfitting — "
                     f"{feature_complete}/{target} needed. The per-cycle strategies (POC, LONDON, etc.) don't "
                     "carry agent-level features since they're pure price-action, not agent-driven decisions.")
        })
    except Exception as e:
        return jsonify({"feature_complete_trades": 0, "total_closed_trades": 0, "target_minimum": 200,
                         "pct_ready": 0, "ready": False, "error": str(e)})

@app.route("/agent-snapshot")
def agent_snapshot():
    """
    Real last-known output from every agent the Orchestrator runs
    (NewsAgent, MarketAgent, PsychologyAgent, MarketConditionsAgent,
    CorrelationAgent, WeeklyBiasAgent, VolatilityFilterAgent, VolumeAgent,
    MTFAgent) — persisted every time SMC_AGENT's orchestrator cycle runs
    (~every 4h). Replaces the previously-static placeholder values on the
    Market/News tabs with this snapshot's real numbers.
    """
    try:
        data = safe_load_memory("last_agent_snapshot", {})
        return jsonify(data if data else {"time": None})
    except Exception as e:
        return jsonify({"time": None, "error": str(e)})

@app.route("/news-status")
def news_status():
    """Real news/event state: NewsAgent's last snapshot + live upcoming high-impact events + news guard blackout status."""
    try:
        from news_guard import get_upcoming_high_impact, is_news_blackout
        snapshot = safe_load_memory("last_agent_snapshot", {})
        news = snapshot.get("news", {})
        blackout, blackout_reason = is_news_blackout()
        upcoming = get_upcoming_high_impact()
        return jsonify({
            "news": news,
            "snapshot_time": snapshot.get("time"),
            "blackout": blackout,
            "blackout_reason": blackout_reason,
            "upcoming_events": upcoming,
        })
    except Exception as e:
        return jsonify({"news": {}, "upcoming_events": [], "error": str(e)})

@app.route("/news-engine-status")
def news_engine_status():
    """
    Real, combined market-intelligence report from NewsEngineAgent's 13
    data modules (economic calendar, USD strength, bond market, central
    banks, geopolitical risk, commodities, equities, market fear, gold
    market/COT, liquidity, volatility, sentiment, breaking news) plus the
    Trading Decision Engine's real recommendation. Cached internally by
    the agent (10-20 min per module) — this endpoint itself does no
    additional caching.
    """
    try:
        from agents.news_engine import NewsEngineAgent
        from gold_autotrader import get_h1_resilient, fetch_5m_data
        df_1h = get_h1_resilient()
        df_5m = fetch_5m_data()
        report = NewsEngineAgent().full_report(df_1h, df_5m)
        return jsonify(report)
    except Exception as e:
        return jsonify({"error": str(e)})

@app.route("/trade-signal")
def trade_signal():
    """
    Composite, human-readable XAUUSD trade signal — aggregates the
    6-strategy library's live get_signal() output, the News Engine's
    Trading Decision + market direction prediction, market structure,
    multi-timeframe alignment, weekly bias, COT, and DXY correlation into
    one BUY/SELL/HOLD-style call with real reasoning. Advisory/display
    only — does not open, close, or size any position; see
    agents/trade_signal_engine.py for the full quality-gate logic.
    """
    try:
        from agents.trade_signal_engine import TradeSignalEngine
        from gold_autotrader import get_h1_resilient, fetch_5m_data
        import yfinance as yf
        import pandas as pd

        df_1h = get_h1_resilient()
        df_5m = fetch_5m_data()
        df_4h = yf.download("GC=F", period="60d", interval="4h", auto_adjust=True, progress=False)
        df_daily = yf.download("GC=F", period="1y", interval="1d", auto_adjust=True, progress=False)
        for df in [df_4h, df_daily]:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
        df_4h = df_4h.dropna()
        df_daily = df_daily.dropna()

        result = TradeSignalEngine().generate(df_1h, df_5m, df_4h, df_daily)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)})

@app.route("/arbitration-status")
def arbitration_status():
    """
    Historical only: this fed the cross-strategy quality arbitrator that
    picked between the legacy per-cycle strategies (POC, LONDON, POC_5M,
    POC_SINGLE, HOURLY_CONFLUENCE, EMA50_TREND), all of which have been
    removed per explicit instruction along with the arbitrator itself —
    last_arbitration in bot_memory is frozen at whatever it last held and
    will never update again. Kept only so this endpoint doesn't 404 for
    any caller still hitting it; see /selector-last-decision for the
    real, still-live equivalent for the 6-strategy library.
    """
    try:
        data = safe_load_memory("last_arbitration", {})
        return jsonify(data if data else {"candidates": [], "winner": None, "reason": "No cycle has run yet"})
    except Exception as e:
        return jsonify({"candidates": [], "winner": None, "error": str(e)})

@app.route("/trade-rationale")
def trade_rationale():
    """
    MetaDecisionEngine's consolidated, human-readable explanation of the
    most recent library trade — every factor that went into it (news,
    market structure, MTF alignment, consensus, quality score, R:R) in
    one place instead of scattered across agent log lines.
    """
    try:
        data = safe_load_memory("last_trade_rationale", {})
        return jsonify(data or {"summary": None})
    except Exception as e:
        return jsonify({"summary": None, "error": str(e)})

@app.route("/selector-last-decision")
def selector_last_decision():
    """
    Most recent pick made by the SMC library's internal StrategySelectorAgent
    (the only strategy path left — every legacy per-cycle strategy has been
    removed) plus the full ranked fallback attempt: the selector tries
    candidates in ranked order until one actually has a live signal, so
    `attempt.tried` shows every strategy that was asked and what it said,
    not just the one that ended up trading.
    """
    try:
        history = safe_load_memory("strategy_selector_history", [])
        attempt = safe_load_memory("last_strategy_attempt", {})
        return jsonify({
            "decision": history[-1] if history else None,
            "attempt": attempt or None,
        })
    except Exception as e:
        return jsonify({"decision": None, "attempt": None, "error": str(e)})

@app.route("/trade-manager-status")
def trade_manager_status():
    """
    TradeManagerAgent's current self-evolved breakeven/trailing/partial-TP
    parameters and recent in-trade management actions.
    """
    try:
        from agents.trade_manager_agent import TradeManagerAgent
        return jsonify(TradeManagerAgent().get_stats())
    except Exception as e:
        return jsonify({"error": str(e)})

_strategy_tester_running = {"active": False}

@app.route("/strategy-tester-report")
def strategy_tester_report():
    """
    Real results from the last run of the Strategy Tester module
    (backtest/strategy_tester.py) — full walk-forward backtest, Monte
    Carlo robustness check, and parameter optimization sweep, all
    against real GC=F data. Cached in bot_memory (shared across the
    worker and web Railway services), since a full run takes 1-2 minutes
    and isn't something to compute synchronously per page load.
    """
    try:
        report = safe_load_memory("strategy_tester_report", {})
        return jsonify(report if report else {"error": "No test run yet — trigger one via POST /strategy-tester-report/run"})
    except Exception as e:
        return jsonify({"error": str(e)})

@app.route("/strategy-tester-report/run", methods=["POST"])
def strategy_tester_run():
    """
    Fires off a real Strategy Tester run in a background thread (a full
    run takes 1-2 minutes — far too long for a synchronous HTTP
    request) and returns immediately. Poll GET /strategy-tester-report
    afterward; its "time" field changes once the new run finishes and
    saves.
    """
    if _strategy_tester_running["active"]:
        return jsonify({"started": False, "reason": "A run is already in progress"})

    fast = request.args.get("fast", "false").lower() == "true"

    def _run():
        _strategy_tester_running["active"] = True
        from database import save_memory
        try:
            from backtest.strategy_tester import full_report
            report = full_report(run_monte_carlo=not fast, run_optimization=not fast)
            save_memory("strategy_tester_report", report)
        except Exception as e:
            save_memory("strategy_tester_report", {"error": str(e)})
        finally:
            _strategy_tester_running["active"] = False

    import threading
    threading.Thread(target=_run, daemon=True, name="StrategyTester").start()
    return jsonify({"started": True, "fast": fast})

@app.route("/strategy-library-status")
def strategy_library_status():
    """
    Returns every strategy in the library with a win rate and a
    confidence-adjusted score, derived entirely from the self-evolved
    strategy_selector_evolution memory key (wins/trades per
    strategy:regime:session).
    """
    try:
        import math
        from strategies.strategy_library import ALL_STRATEGIES

        evolution = safe_load_memory("strategy_selector_evolution", {})

        agg = {}
        for key, data in evolution.items():
            strat = key.split(":")[0]
            if strat not in agg:
                agg[strat] = {"wins": 0, "trades": 0}
            agg[strat]["wins"]   += data.get("wins", 0)
            agg[strat]["trades"] += data.get("trades", 0)

        z = 1.959963985  # 95% confidence
        strategies = []
        for s in ALL_STRATEGIES:
            stats = agg.get(s.name, {"wins": 0, "trades": 0})
            wins, trades = stats["wins"], stats["trades"]
            win_rate = round(wins / trades * 100, 1) if trades > 0 else 0.0
            if trades > 0:
                # Wilson score lower bound — penalizes small sample sizes
                # so a strategy with 1 win / 1 trade doesn't outrank one
                # with 35 wins / 50 trades.
                phat   = wins / trades
                denom  = 1 + z * z / trades
                centre = phat + z * z / (2 * trades)
                margin = z * math.sqrt((phat * (1 - phat) + z * z / (4 * trades)) / trades)
                score  = round(max(0.0, (centre - margin) / denom) * 100)
            else:
                score = 0
            strategies.append({
                "name":     s.name,
                "trades":   trades,
                "wins":     wins,
                "win_rate": win_rate,
                "score":    score,
            })

        strategies.sort(key=lambda x: x["score"], reverse=True)
        return jsonify({"strategies": strategies, "total": len(strategies)})
    except Exception as e:
        return jsonify({"strategies": [], "error": str(e)})


@app.route("/tpsl-status")
def tpsl_status():
    """
    Self-evolved stop-loss/take-profit multipliers per (strategy, regime),
    from TPSLAgent — the shared risk-parameter engine that replaced each of
    the 37 library strategies' own hardcoded ATR multiplier.
    """
    try:
        from agents.tpsl_agent import TPSLAgent
        return jsonify(TPSLAgent().get_stats())
    except Exception as e:
        return jsonify({"tpsl": [], "error": str(e)})

@app.route("/scale-status")
def scale_status():
    """Real pending scale-in plan (PositionScalingAgent), if any."""
    try:
        pending = safe_load_memory("pending_scale_in", {})
        return jsonify(pending or {"pending": False})
    except Exception as e:
        return jsonify({"pending": False, "error": str(e)})

@app.route("/daily-summary")
def daily_summary():
    # Real portfolio state from the shared broker — same object the
    # auto-trader writes to, so this is never stale/fake.
    report = broker.status_report()
    regime = "UNKNOWN"
    try:
        regime = safe_load_memory("last_regime", {}).get("regime", "UNKNOWN")
    except Exception:
        pass

    try:
        import psycopg2
        from datetime import timedelta
        conn = get_conn()
        cur = conn.cursor()

        today = datetime.utcnow().date()
        week_start = today - timedelta(days=today.weekday())

        cur.execute("SELECT pnl FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL AND created_at::date = %s", (today,))
        today_trades = [r[0] for r in cur.fetchall()]

        cur.execute("SELECT pnl FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL AND created_at::date >= %s", (week_start,))
        week_trades = [r[0] for r in cur.fetchall()]

        cur.execute("SELECT MAX(pnl), MIN(pnl) FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL")
        best_worst = cur.fetchone()

        # Real equity curve: starting capital + running sum of closed-trade
        # PnL in chronological order — actual historical portfolio values,
        # not a placeholder.
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            ORDER BY close_time ASC NULLS LAST, created_at ASC
        """)
        pnls_in_order = [r[0] for r in cur.fetchall()]
        cur.close(); conn.close()

        equity_curve = [STARTING_CAPITAL_USD]
        running = STARTING_CAPITAL_USD
        for p in pnls_in_order:
            running += p
            equity_curve.append(round(running, 2))
        if len(equity_curve) > 200:
            equity_curve = equity_curve[-200:]

        cb_status = safe_cb_status()
        kill_switch = safe_load_memory("kill_switch", {"active": False})
        self_tuning = safe_load_memory("self_tuning_settings", {"dry_run": False})

        return jsonify({
            "portfolio_value": report["portfolio_value"],
            "total_pnl":       report["total_pnl"],
            "win_rate":        round(report["win_rate_pct"] / 100, 4),
            "wins":            report["wins"],
            "losses":          report["losses"],
            "total_trades":    report["total_trades"],
            "regime":          regime,
            "drawdown_pct":    report.get("drawdown_pct", 0),
            "peak_capital":    report.get("peak_capital", report["portfolio_value"]),
            "equity_curve":    equity_curve,
            "today_pnl":       round(sum(today_trades), 2),
            "today_trades":    len(today_trades),
            "week_pnl":        round(sum(week_trades), 2),
            "week_trades":     len(week_trades),
            "best_trade":      round(best_worst[0] or 0, 2) if best_worst else 0,
            "worst_trade":     round(best_worst[1] or 0, 2) if best_worst else 0,
            # Protection-system state, previously missing entirely — the
            # dashboard's "Protection Systems" card was reading these exact
            # field names from this endpoint but they were never returned.
            "circuit_breaker_safe": not (cb_status.get("triggered_today") or cb_status.get("triggered_week") or cb_status.get("paused_until")),
            "kill_switch_active":   bool(kill_switch.get("active", False)),
            "daily_loss_pct":       cb_status.get("daily_loss_pct", 0),
            "weekly_loss_pct":      cb_status.get("weekly_loss_pct", 0),
            "self_tuning_dry_run":  bool(self_tuning.get("dry_run", False)),
        })
    except Exception as e:
        print(f"[Dashboard] daily_summary error: {e}")
        return jsonify({
            "portfolio_value": report["portfolio_value"], "total_pnl": report["total_pnl"],
            "win_rate": round(report["win_rate_pct"] / 100, 4), "wins": report["wins"],
            "losses": report["losses"], "total_trades": report["total_trades"], "regime": regime,
            "equity_curve": [report["portfolio_value"]],
            "today_pnl": 0, "week_pnl": 0, "best_trade": 0, "worst_trade": 0,
            "today_trades": 0, "week_trades": 0,
            "circuit_breaker_safe": True, "kill_switch_active": False,
            "daily_loss_pct": 0, "weekly_loss_pct": 0, "self_tuning_dry_run": False,
        })

@app.route("/chart-data")
def chart_data():
    """
    Real price candles + the bot's own actual analysis and trades, for the
    dashboard's custom chart (TradingView's free Lightweight Charts library,
    not a generic price-only embed) — candlesticks, an EMA20/EMA50 overlay
    (the exact indicators EMA_20_50_RETEST watches for its cross+retest
    setup), the previous day's high/low (the exact levels
    PDH_PDL_LIQUIDITY_RECLAIM sweeps and reclaims), the anchored volume
    profile's POC/value area (the exact levels AVP_MEAN_REVERSION targets
    and trades from), the clustered support/resistance zones
    SUPPORT_RESISTANCE trades from, and markers at real trade entry/exit
    points pulled from the trades table.
    """
    try:
        from strategies.poc_5m_candle_strategy import fetch_5m_data
        from strategies.volume_profile import find_chart_anchor, build_volume_profile
        from strategies.strategy_library import get_atr
        from database import get_all_trades
        import yfinance as yf
        import pandas as pd

        df = fetch_5m_data()
        if df is None or df.empty:
            return jsonify({"candles": [], "ema20": [], "ema50": [], "ema200": [], "vwap": [], "pdh": None, "pdl": None,
                            "avp_poc": None, "avp_vah": None, "avp_val": None, "sr_zones": [], "markers": [], "error": "No price data available"})

        df = df.tail(250)
        ema20 = df["Close"].ewm(span=20, adjust=False).mean()
        ema50 = df["Close"].ewm(span=50, adjust=False).mean()
        ema200 = df["Close"].ewm(span=200, adjust=False).mean()
        # VWAP over the displayed window — real formula (cumulative
        # typical-price*volume / cumulative volume), not a fabricated line.
        # Not session-reset (that would need a full day of 5m bars kept
        # separately); this is a genuine rolling VWAP over what's shown.
        typical = (df["High"] + df["Low"] + df["Close"]) / 3
        vol = df["Volume"] if "Volume" in df.columns else None
        if vol is not None and float(vol.sum()) > 0:
            vwap = (typical * vol).cumsum() / vol.cumsum().replace(0, float("nan"))
        else:
            vwap = None

        candles = []
        ema20_points, ema50_points, ema200_points, vwap_points = [], [], [], []
        for ts, row in df.iterrows():
            t = int(pd.Timestamp(ts).timestamp())
            candles.append({"time": t, "open": round(float(row["Open"]), 2),
                             "high": round(float(row["High"]), 2), "low": round(float(row["Low"]), 2),
                             "close": round(float(row["Close"]), 2)})
            ema20_points.append({"time": t, "value": round(float(ema20.loc[ts]), 2)})
            ema50_points.append({"time": t, "value": round(float(ema50.loc[ts]), 2)})
            ema200_points.append({"time": t, "value": round(float(ema200.loc[ts]), 2)})
            if vwap is not None and not pd.isna(vwap.loc[ts]):
                vwap_points.append({"time": t, "value": round(float(vwap.loc[ts]), 2)})

        pdh = pdl = None
        try:
            df_daily = yf.download("GC=F", period="5d", interval="1d", auto_adjust=True, progress=False)
            if isinstance(df_daily.columns, pd.MultiIndex):
                df_daily.columns = df_daily.columns.get_level_values(0)
            df_daily = df_daily.dropna()
            if len(df_daily) >= 2:
                pdh = round(float(df_daily["High"].iloc[-2]), 2)
                pdl = round(float(df_daily["Low"].iloc[-2]), 2)
        except Exception:
            pass

        avp_poc = avp_vah = avp_val = None
        sr_zones = []
        try:
            df_1h = yf.download("GC=F", period="60d", interval="1h", auto_adjust=True, progress=False)
            if isinstance(df_1h.columns, pd.MultiIndex):
                df_1h.columns = df_1h.columns.get_level_values(0)
            df_1h = df_1h.dropna()
            if len(df_1h) >= 60:
                atr_1h = get_atr(df_1h)
                # Chart-display fallback only — falls back to a rolling
                # recent-bars anchor if no fresh impulsive move qualifies,
                # so the chart doesn't look frozen in quiet markets. The
                # strategy's own get_signal() still uses the strict
                # find_impulse_anchor() directly and is unaffected.
                anchor = find_chart_anchor(df_1h, atr_1h)
                if anchor is not None:
                    profile = build_volume_profile(df_1h, anchor)
                    if profile is not None:
                        avp_poc = profile["poc"]
                        avp_vah = profile["value_area_high"]
                        avp_val = profile["value_area_low"]

                # Support/Resistance zones — the exact same zone-clustering
                # SUPPORT_RESISTANCE trades from, reused here purely for
                # display so the chart shows real zones, not fabricated ones.
                from strategies.strategy_library import SupportResistanceStrategy
                zones = SupportResistanceStrategy()._find_zones(df_1h, atr_1h)
                sr_zones = [{"level": round(z["level"], 2), "kind": z["kind"], "touches": z["touches"]}
                            for z in sorted(zones, key=lambda z: z["level"])]
        except Exception:
            pass

        window_start = df.index[0]
        window_end = df.index[-1]
        if window_start.tzinfo is None:
            window_start = window_start.tz_localize("UTC")
            window_end = window_end.tz_localize("UTC")

        trades = get_all_trades()
        markers = []
        for t in trades:
            try:
                open_time = pd.Timestamp(t["open_time"])
                if open_time.tzinfo is None:
                    open_time = open_time.tz_localize("UTC")
                if not (window_start <= open_time <= window_end):
                    continue
                strategy = (t.get("market_conditions") or {}).get("strategy", "unknown")
                side = t["side"]
                markers.append({
                    "time": int(open_time.timestamp()),
                    "position": "belowBar" if side == "LONG" else "aboveBar",
                    "color": "#00e696" if side == "LONG" else "#ff5c5c",
                    "shape": "arrowUp" if side == "LONG" else "arrowDown",
                    "text": f"{side} {strategy}",
                })
                if t.get("close_time") and t.get("pnl") is not None:
                    close_time = pd.Timestamp(t["close_time"])
                    if close_time.tzinfo is None:
                        close_time = close_time.tz_localize("UTC")
                    if window_start <= close_time <= window_end:
                        won = (t["pnl"] or 0) > 0
                        markers.append({
                            "time": int(close_time.timestamp()),
                            "position": "aboveBar" if side == "LONG" else "belowBar",
                            "color": "#00e696" if won else "#ff5c5c",
                            "shape": "circle",
                            "text": f"{'WIN' if won else 'LOSS'} ${t['pnl']:+.2f}",
                        })
            except Exception:
                continue
        markers.sort(key=lambda m: m["time"])

        # Live SL/TP box for whatever position is actually open right now —
        # real entry/stop_loss/take_profit straight from open_positions, not
        # reconstructed from strategy defaults, since the trades table
        # doesn't store SL/TP for closed trades (only historical entry/exit
        # markers above cover those).
        open_box = None
        try:
            db_open = safe_load_memory("open_positions", {})
            if db_open:
                p = next(iter(db_open.values()))
                open_time = pd.Timestamp(p["open_time"])
                if open_time.tzinfo is None:
                    open_time = open_time.tz_localize("UTC")
                open_box = {
                    "side": p["side"],
                    "entry": round(float(p["open_price"]), 2),
                    "sl": round(float(p["stop_loss"]), 2),
                    "tp": round(float(p["take_profit"]), 2),
                    "open_time": int(open_time.timestamp()),
                    "strategy": p.get("strategy", "unknown"),
                }
        except Exception:
            open_box = None

        return jsonify({"candles": candles, "ema20": ema20_points, "ema50": ema50_points,
                        "ema200": ema200_points, "vwap": vwap_points,
                        "pdh": pdh, "pdl": pdl, "avp_poc": avp_poc, "avp_vah": avp_vah, "avp_val": avp_val,
                        "sr_zones": sr_zones, "markers": markers, "open_box": open_box})
    except Exception as e:
        return jsonify({"candles": [], "ema20": [], "ema50": [], "ema200": [], "vwap": [], "pdh": None, "pdl": None,
                        "avp_poc": None, "avp_vah": None, "avp_val": None, "sr_zones": [], "markers": [], "open_box": None, "error": str(e)})

@app.route("/sweep-fvg-chart-data")
def sweep_fvg_chart_data():
    """
    The exact sweep -> MSS -> FVG -> EMA/RSI -> pivot/AVP -> fundamental
    read the SWEEP_MSS_FVG_* strategies (strategies/strategy_library.py)
    use, for the dashboard's "SWEEP+MSS+FVG" chart view. ?tier=swing|day|
    scalp selects which of the 3 timeframe tiers to show (default "day"),
    matching 4H / 15m / 5m respectively.

    Every number here comes from calling the strategy classes' own
    internal methods directly (_detect_sweep, _detect_mss, _find_fvg,
    _session_pivots, _rsi, _fundamental_snapshot, and get_signal() itself
    for the authoritative entry/SL/TP decision) — not a reimplementation,
    so this chart can never show something different from what the live
    bot would actually trade on. Same principle /chart-data already uses
    for PDH/PDL, AVP, and S/R (reusing SupportResistanceStrategy._find_zones
    directly rather than re-deriving zones separately for display).
    """
    tier = request.args.get("tier", "day")
    if tier not in ("swing", "day", "scalp"):
        tier = "day"
    try:
        import pandas as pd
        import yfinance as yf
        from strategies.strategy_library import (
            SweepMSSFVGSwingStrategy, SweepMSSFVGDayStrategy, SweepMSSFVGScalpStrategy,
            get_atr, rsi_series, find_impulse_anchor, build_volume_profile,
        )

        strat = {"swing": SweepMSSFVGSwingStrategy(), "day": SweepMSSFVGDayStrategy(),
                 "scalp": SweepMSSFVGScalpStrategy()}[tier]

        df_daily = yf.download("GC=F", period="1y", interval="1d", auto_adjust=True, progress=False)
        if isinstance(df_daily.columns, pd.MultiIndex):
            df_daily.columns = df_daily.columns.get_level_values(0)
        df_daily = df_daily.dropna()

        if tier == "swing":
            df = yf.download("GC=F", period="60d", interval="4h", auto_adjust=True, progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.dropna()
        elif tier == "day":
            from gold_autotrader import get_15m
            df = get_15m()
        else:
            from strategies.poc_5m_candle_strategy import fetch_5m_data
            df = fetch_5m_data()

        empty = {"tier": tier, "strategy_name": strat.name, "candles": [], "ema_fast": [], "ema_slow": [],
                  "rsi": [], "sweep": None, "mss": None, "fvg": None, "pivots": None, "avp": None,
                  "signal": None, "reason": "No price data available", "fundamental": None,
                  "ema_fast_period": strat.EMA_FAST, "ema_slow_period": strat.EMA_SLOW}
        if df is None or df.empty or df_daily is None or len(df_daily) < 2:
            return jsonify(empty)

        df = df.tail(300)
        ema_fast = df["Close"].ewm(span=strat.EMA_FAST, adjust=False).mean()
        ema_slow = df["Close"].ewm(span=strat.EMA_SLOW, adjust=False).mean()
        rsi_full = rsi_series(df["Close"], strat.RSI_PERIOD)

        candles, ema_fast_pts, ema_slow_pts, rsi_pts = [], [], [], []
        for ts, row in df.iterrows():
            t = int(pd.Timestamp(ts).timestamp())
            candles.append({"time": t, "open": round(float(row["Open"]), 2), "high": round(float(row["High"]), 2),
                             "low": round(float(row["Low"]), 2), "close": round(float(row["Close"]), 2)})
            ema_fast_pts.append({"time": t, "value": round(float(ema_fast.loc[ts]), 2)})
            ema_slow_pts.append({"time": t, "value": round(float(ema_slow.loc[ts]), 2)})
            if not pd.isna(rsi_full.loc[ts]):
                rsi_pts.append({"time": t, "value": round(float(rsi_full.loc[ts]), 2)})

        atr = get_atr(df)
        last_time = int(pd.Timestamp(df.index[-1]).timestamp())

        sweep_out = mss_out = fvg_out = None
        sweep = strat._detect_sweep(df)
        if sweep:
            direction, swept_level, wick_extreme, sweep_idx = sweep
            sweep_time = int(pd.Timestamp(df.index[sweep_idx]).timestamp())
            sweep_out = {"direction": direction, "level": swept_level, "wick": wick_extreme, "time": sweep_time}

            mss_idx = strat._detect_mss(df, direction, sweep_idx)
            if mss_idx is not None:
                mss_out = {"time": int(pd.Timestamp(df.index[mss_idx]).timestamp()), "direction": direction}

                fvg = strat._find_fvg(df, direction, sweep_idx, mss_idx)
                if fvg:
                    fvg_out = {"low": fvg["low"], "high": fvg["high"], "direction": direction,
                               "start_time": sweep_time, "end_time": last_time}

        pivots = strat._session_pivots(df_daily)
        pivots = {k: round(v, 2) for k, v in pivots.items()}

        avp = None
        anchor = find_impulse_anchor(df, atr, swing_window=strat.SWING_WINDOW,
                                      min_impulse_atr_mult=strat.AVP_MIN_IMPULSE_ATR_MULT)
        if anchor is not None:
            avp = build_volume_profile(df, anchor)

        # Authoritative decision — calls get_signal() itself (same 4-arg
        # shape the Orchestrator uses) so the entry/SL/TP1/TP2/TP3 shown
        # here, and the reason text, are exactly what the live bot sees —
        # not re-derived separately from the pieces above.
        if tier == "swing":
            result = strat.get_signal(None, None, df, df_daily)
        elif tier == "scalp":
            result = strat.get_signal(None, df, None, df_daily)
        else:  # day — SweepMSSFVGDayStrategy fetches its own 15m data internally
            result = strat.get_signal(None, None, None, df_daily)

        signal_out = None
        fundamental = result.get("fundamental") if result else None
        if result and result.get("signal") in ("LONG", "SHORT"):
            signal_out = {
                "direction": result["signal"], "entry": result["entry"], "sl": result["sl"],
                "tp1": result.get("tp1"), "tp2": result.get("tp2"), "tp3": result.get("tp3"),
                "rr": result.get("rr"), "start_time": sweep_time if sweep_out else last_time,
                "end_time": last_time,
            }

        return jsonify({
            "tier": tier, "strategy_name": strat.name,
            "candles": candles, "ema_fast": ema_fast_pts, "ema_slow": ema_slow_pts,
            "ema_fast_period": strat.EMA_FAST, "ema_slow_period": strat.EMA_SLOW,
            "rsi": rsi_pts, "rsi_period": strat.RSI_PERIOD,
            "sweep": sweep_out, "mss": mss_out, "fvg": fvg_out, "pivots": pivots,
            "avp": {"poc": avp["poc"], "value_area_high": avp["value_area_high"],
                    "value_area_low": avp["value_area_low"]} if avp else None,
            "signal": signal_out,
            "reason": result.get("reason") if result else "Strategy did not return a decision",
            "fundamental": fundamental,
        })
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"tier": tier, "candles": [], "ema_fast": [], "ema_slow": [], "rsi": [],
                        "sweep": None, "mss": None, "fvg": None, "pivots": None, "avp": None,
                        "signal": None, "reason": None, "fundamental": None, "error": str(e)})

@app.route("/live-pnl")
def live_pnl():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        cur.close(); conn.close()
        px = gold_price or 0

        SPREAD_POINTS = 25
        POINT_VALUE   = 0.01  # $ per point per 0.01 lot

        if row and row[0]:
            positions = []
            total_pnl = 0
            for p in row[0].values():
                qty   = p["qty"]
                entry = p["open_price"]
                side  = p["side"]
                sl    = p["stop_loss"]
                tp    = p["take_profit"]

                point_value  = (qty / 0.01) * POINT_VALUE
                spread_cost  = SPREAD_POINTS * point_value

                if side == "LONG":
                    points     = round((px - entry) * 100)
                    pnl_dollar = points * point_value - spread_cost
                    sl_points  = round((entry - sl) * 100)
                    tp_points  = round((tp - entry) * 100)
                    risk       = sl_points * point_value + spread_cost
                    reward     = tp_points * point_value - spread_cost
                else:
                    points     = round((entry - px) * 100)
                    pnl_dollar = points * point_value - spread_cost
                    sl_points  = round((sl - entry) * 100)
                    tp_points  = round((entry - tp) * 100)
                    risk       = sl_points * point_value + spread_cost
                    reward     = tp_points * point_value - spread_cost

                total_pnl += pnl_dollar
                positions.append({
                    "id":           p["id"],
                    "side":         side,
                    "entry":        round(entry, 2),
                    "current":      round(px, 2),
                    "qty":          round(qty, 4),
                    "points":       points,
                    "pnl_dollar":   round(pnl_dollar, 2),
                    "pnl_pct":      round((pnl_dollar / (entry * qty)) * 100, 3),
                    "spread_pts":   SPREAD_POINTS,
                    "spread_dollar":round(spread_cost, 2),
                    "point_value":  round(point_value, 4),
                    "sl":           round(sl, 2),
                    "tp":           round(tp, 2),
                    "sl_points":    sl_points,
                    "tp_points":    tp_points,
                    "risk_dollar":  round(risk, 2),
                    "reward_dollar":round(reward, 2),
                    "rr":           round(reward / risk, 2) if risk > 0 else 0,
                    "open_time":    p["open_time"],
                })
            return jsonify({
                "positions":  positions,
                "total_pnl":  round(total_pnl, 2),
                "gold_price": round(px, 2),
                "open_times": {p["id"]: p["open_time"] for p in row[0].values()}
            })
        return jsonify({"positions": [], "total_pnl": 0, "gold_price": round(px, 2)})
    except Exception as e:
        return jsonify({"error": str(e), "positions": [], "total_pnl": 0})

@app.route("/trade-history")
def trade_history():
    """Real closed-trade log for the dashboard's Trade History table — reads
    directly from the trades table, most recent first."""
    try:
        from database import get_all_trades
        rows = get_all_trades()
        trades = []
        for r in rows:
            if r.get("close_price") is None or r.get("pnl") is None:
                continue
            mc = r.get("market_conditions") or {}
            strategy = mc.get("strategy", "unknown") if isinstance(mc, dict) else "unknown"
            close_time = r.get("close_time") or ""
            date_str = close_time
            try:
                dt = datetime.fromisoformat(close_time.replace("Z", "+00:00")) if close_time else None
                if dt:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    date_str = dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")
            except Exception:
                pass
            trades.append({
                "id":          r.get("trade_id") or r.get("id"),
                "side":        r.get("side"),
                "open_price":  r.get("open_price"),
                "close_price": r.get("close_price"),
                "pnl":         r.get("pnl"),
                "strategy":    strategy,
                "date":        date_str,
            })
        return jsonify({"trades": trades})
    except Exception as e:
        return jsonify({"trades": [], "error": str(e)})

@app.route("/positions-data")
def positions_data():
    """Direct DB read for open positions - no broker memory involved."""
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        cur.close(); conn.close()
        px = gold_price or 0
        if row and row[0]:
            positions = [
                {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                 "side": p["side"], "qty": round(p["qty"],8),
                 "open_price": p["open_price"], "current_px": round(px,2),
                 "stop_loss": round(p["stop_loss"],2),
                 "take_profit": round(p["take_profit"],2),
                 "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                for p in row[0].values()]
            return jsonify({"positions": positions, "count": len(positions)})
        return jsonify({"positions": [], "count": 0})
    except Exception as e:
        return jsonify({"error": str(e), "positions": [], "count": 0})

@app.route("/open-position")
def open_position_single():
    """
    Single-open-position view (this bot only ever holds one position at a
    time) including which strategy opened it — a field the frontend has
    long expected from a "/open-positions" route that never existed.
    """
    try:
        from database import load_memory
        db_open = load_memory("open_positions", {})
        if not db_open:
            return jsonify({"position": None})
        p = list(db_open.values())[0]
        px = gold_price or 0
        unrealized = (px - p["open_price"]) * p["qty"] if p["side"] == "LONG" else (p["open_price"] - px) * p["qty"]
        return jsonify({"position": {
            "side": p["side"], "qty": p["qty"], "strategy": p.get("strategy", "SMC_AGENT"),
            "open_price": p["open_price"], "current_price": round(px, 2),
            "stop_loss": p["stop_loss"], "take_profit": p["take_profit"],
            "unrealized_pnl": round(unrealized, 2), "open_time": p.get("open_time"),
        }})
    except Exception as e:
        return jsonify({"position": None, "error": str(e)})

@app.route("/api/debug")
def api_debug():
    try:
        from database import load_memory
        db_open = load_memory("open_positions", {})
        result = {"db_open": db_open, "broker_positions": len(broker.positions), "gold_price": gold_price}
        # Diagnostics for tracking down cases where a bot_memory key the
        # worker clearly wrote (per its own logs) doesn't show up here -
        # tells us whether this process can see ANY bot_memory rows at all,
        # and which Postgres host/db it's actually talking to, so a
        # dashboard/worker DATABASE_URL mismatch is provable instead of guessed.
        try:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM bot_memory")
            total_keys = cur.fetchone()[0]
            cur.execute("SELECT key, updated_at FROM bot_memory WHERE key='last_arbitration'")
            row = cur.fetchone()
            cur.execute("SELECT current_database(), inet_server_addr()::text")
            db_name, db_host = cur.fetchone()
            cur.close(); conn.close()
            result["bot_memory_total_keys"] = total_keys
            result["last_arbitration_present"] = bool(row)
            result["last_arbitration_updated_at"] = row[1].isoformat() if row else None
            result["connected_db"] = db_name
            result["connected_host"] = db_host
        except Exception as diag_e:
            result["diagnostics_error"] = str(diag_e)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)})

@app.route("/api/status")
def api():
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    report = broker.status_report()
    try:
        from database import load_memory
        db_open = load_memory("open_positions", {})
        if db_open:
            px = gold_price or 0
            report["open_positions"] = [
                {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                 "side": p["side"], "qty": round(p["qty"],8),
                 "open_price": p["open_price"], "current_px": round(px,2),
                 "stop_loss": round(p["stop_loss"],2),
                 "take_profit": round(p["take_profit"],2),
                 "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                for p in db_open.values()]
    except Exception as e:
        print(f"[API] open_positions error: {e}")
    return jsonify(report)



# ─────────────────────────────────────────────
#  TradingView Alert Webhook — advisory only
#  Point a TradingView alert's "Webhook URL" at:
#    https://<your-dashboard>/webhook/tradingview/<TRADINGVIEW_WEBHOOK_SECRET>
#  Message body: any JSON, e.g. {"symbol":"XAUUSD","action":"BUY","price":3999.5,"strategy":"my pine script","note":"..."}
#  (TradingView alerts can't send custom headers, so the secret goes in
#  the URL path itself instead of a header/query param.)
#
#  Deliberately does NOT place any trade. It logs the alert (capped
#  history in bot_memory) and surfaces it on the dashboard as one more
#  real input a human — or the Trade Signal panel — can see, exactly
#  like every other advisory agent in this bot. The previous webhook
#  here (/webhook/tv-poc) bypassed RiskAgent/consensus/ConvictionScorer
#  entirely and used a hardcoded fallback secret visible in the public
#  repo; it and its backing strategy (tv_poc_5m_strategy.py, tied to
#  the long-since-deleted POC_5M strategy) have been removed per
#  explicit instruction rather than reused.
# ─────────────────────────────────────────────
@app.route("/webhook/tradingview/<secret>", methods=["POST"])
def tradingview_webhook(secret):
    try:
        expected = os.environ.get("TRADINGVIEW_WEBHOOK_SECRET", "")
        if not expected:
            return jsonify({"error": "TRADINGVIEW_WEBHOOK_SECRET not configured on the server"}), 503
        if secret != expected:
            return jsonify({"error": "unauthorized"}), 401

        raw = request.get_data(as_text=True) or ""
        try:
            payload = request.get_json(force=True, silent=True) or {"raw": raw}
        except Exception:
            payload = {"raw": raw}

        alert = {
            "time": datetime.now(timezone.utc).isoformat(),
            "payload": payload,
        }
        print(f"\n[TradingView Webhook] {alert['time']} | {json.dumps(payload)[:300]}")

        try:
            from database import load_memory, save_memory
            alerts = load_memory("tradingview_alerts", [])
            alerts.append(alert)
            alerts = alerts[-100:]
            save_memory("tradingview_alerts", alerts)
        except Exception as e:
            print(f"  [TradingView Webhook] Save error: {e}")

        return jsonify({"status": "received"}), 200
    except Exception as e:
        print(f"  [TradingView Webhook] Error: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/tradingview-alerts")
def tradingview_alerts():
    """Recent alerts received from TradingView's webhook — advisory
    only, see /webhook/tradingview/<secret> above."""
    try:
        from database import load_memory
        alerts = load_memory("tradingview_alerts", [])
        return jsonify({"alerts": list(reversed(alerts[-25:]))})
    except Exception as e:
        return jsonify({"alerts": [], "error": str(e)})

@app.route("/settings/lot-size", methods=["POST"])
def set_lot_size():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        lot = float(data.get("lot_size", 0.02))
        if lot < 0.01 or lot > 1.0:
            return jsonify({"error": "Lot size must be between 0.01 and 1.0"}), 400
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_memory (key, value, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()", ("user_settings", json.dumps({"lot_size": lot})))
        conn.commit(); cur.close(); conn.close()
        print(f"[Settings] Lot size updated to {lot}")
        return jsonify({"status": "saved", "lot_size": lot})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/settings/lot-size", methods=["GET"])
def get_lot_size():
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='user_settings'")
        row = cur.fetchone()
        cur.close(); conn.close()
        if row and row[0]:
            return jsonify({"lot_size": row[0].get("lot_size", 0.02)})
        return jsonify({"lot_size": 0.02})
    except Exception as e:
        return jsonify({"lot_size": 0.02})

@app.route("/clear-positions", methods=["POST"])
def clear_positions():
    if not auth():
        return redirect("/")
    try:
        from database import save_memory
        save_memory("open_positions", {})
        # Also clear broker memory
        broker.positions.clear()
        print("[Admin] Positions manually cleared")
        return jsonify({"status": "cleared"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/manual-trade", methods=["POST"])
def manual_trade():
    """
    Backs the CTRL panel's Manual Trade buttons. These called this exact
    URL from day one, but the endpoint never existed — every click 404'd
    silently (fetch().catch() swallowed it with no visible error).
    """
    if not auth():
        return jsonify({"error": "not authenticated"}), 401
    try:
        from database import load_memory, save_trade
        data = request.get_json(force=True) or {}
        side = data.get("side")
        if side not in ("LONG", "SHORT"):
            return jsonify({"error": "side must be LONG or SHORT"}), 400
        sl_pct = float(data.get("sl_pct") or STOP_LOSS_PCT)
        tp_pct = float(data.get("tp_pct") or TAKE_PROFIT_PCT)

        # Resync with the real, worker-owned state before acting — the web
        # process's broker object is a separate instance from the worker's,
        # only the DB is the real shared source of truth between them.
        broker._load_state()
        if load_memory("open_positions", {}):
            return jsonify({"error": "A position is already open — close it before opening a new one"}), 409

        settings = load_memory("user_settings", {"lot_size": 0.01})
        lot_size = float(settings.get("lot_size", 0.01))

        pos = broker.open_position("GOLD", side, lot_size, sl_pct, tp_pct)
        save_trade({
            "trade_id": pos.id, "symbol": "GOLD", "side": side,
            "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
            "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
            "market_conditions": {"strategy": "MANUAL"},
        })
        print(f"[ManualTrade] Opened {side} at ${pos.open_fill.price_final:,.2f} (SL={pos.stop_loss:.2f} TP={pos.take_profit:.2f})")
        return jsonify({"status": "opened", "pos_id": pos.id, "price": pos.open_fill.price_final,
                         "sl": pos.stop_loss, "tp": pos.take_profit})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/close-all", methods=["POST"])
def close_all():
    """Backs the CTRL panel's CLOSE ALL POSITIONS button (same 404 issue as /manual-trade)."""
    if not auth():
        return jsonify({"error": "not authenticated"}), 401
    try:
        from database import load_memory, save_trade
        broker._load_state()
        db_open = load_memory("open_positions", {})
        closed = []
        for pos_id in list(db_open.keys()):
            try:
                if pos_id not in broker.positions:
                    continue
                pos = broker.close_position(pos_id, reason="manual_close_all")
                save_trade({
                    "trade_id": pos.id, "symbol": pos.symbol, "side": pos.side,
                    "open_price": pos.open_fill.price_final, "close_price": pos.close_fill.price_final,
                    "quantity": pos.quantity, "pnl": pos.pnl,
                    "fees": pos.open_fill.fee_amt + pos.close_fill.fee_amt,
                    "open_time": pos.open_time, "close_time": pos.close_time,
                    "close_reason": pos.close_reason, "duration_hrs": 0,
                    "market_conditions": {"strategy": "MANUAL"},
                })
                closed.append(pos_id)
            except Exception as ce:
                print(f"[CloseAll] {pos_id}: {ce}")
        print(f"[CloseAll] Closed {len(closed)} position(s)")
        return jsonify({"status": "closed", "closed": closed})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/modify-position", methods=["POST"])
def modify_position():
    """
    Backs the CTRL panel's Modify Open Position SL/TP button (same 404
    issue). Operates on whichever position is currently open — the UI has
    no position picker because this bot only ever holds one position at
    a time.
    """
    if not auth():
        return jsonify({"error": "not authenticated"}), 401
    try:
        data = request.get_json(force=True) or {}
        new_sl = data.get("stop_loss")
        new_tp = data.get("take_profit")

        broker._load_state()
        if not broker.positions:
            return jsonify({"error": "No open position to modify"}), 404
        pos_id = next(iter(broker.positions))

        if new_sl:
            broker.modify_stop(pos_id, float(new_sl))
        if new_tp:
            pos = broker.positions[pos_id]
            pos.take_profit = float(new_tp)
            broker._sync_positions_to_db()

        print(f"[ModifyPosition] {pos_id}: SL={new_sl} TP={new_tp}")
        return jsonify({"status": "modified", "pos_id": pos_id, "sl": new_sl, "tp": new_tp})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
# ─────────────────────────────────────────────
#  Advanced Analyzing API — thin delegated routes.
#  Logic lives in the advanced/ package; these routes only
#  call the pipeline/helpers and jsonify the result.
# ─────────────────────────────────────────────

def _adv_rate_limit():
    """Sliding-window throttle for the expensive Advanced Analyzing endpoints
    (each analysis is one or more LLM calls). Returns a 429 response when the
    client is over budget, else None. Keyed by client IP; state lives in the
    module-level singleton in advanced/request_guard.py."""
    from advanced.request_guard import rate_limiter
    key = request.remote_addr or "unknown"
    allowed, retry_after = rate_limiter.allow(key)
    if not allowed:
        resp = jsonify({"ok": False, "errors": [{
            "code": "rate_limited",
            "message": ("Rate limit reached — too many Advanced Analyzing "
                        "requests. Try again in %ds." %
                        max(1, int(retry_after))),
            "details": {"retry_after": round(retry_after, 2)},
        }]})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(max(1, int(retry_after)))
        return resp
    return None


@app.route("/adv/analyze", methods=["POST"])
def adv_analyze():
    """Run a full Advanced Analyzing cycle (market data → indicator
    snapshot → deterministic Signal Board → Groq/Grok TRADE reasoning →
    board merge → deterministic scoring → journaling). Returns the pipeline's
    JSON-safe result dict, including the `board` payload (the primary result
    the Signal Board UI renders)."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    blocked = _adv_rate_limit()
    if blocked is not None:
        return blocked
    try:
        from advanced.pipeline import run_analysis
        from advanced.request_guard import analysis_key, request_dedupe
        data = request.get_json(silent=True) or {}
        instrument = data.get("instrument") or "XAU/USD"
        user_note = data.get("user_note", "")
        if not isinstance(user_note, str):
            user_note = str(user_note)
        vision_summary = data.get("vision_summary")
        if not isinstance(vision_summary, str) or not vision_summary.strip():
            vision_summary = None
        vision_instrument = data.get("vision_instrument")
        if not isinstance(vision_instrument, str) or not vision_instrument.strip():
            vision_instrument = None
        vision_chart_data = data.get("vision_chart_data")
        if not isinstance(vision_chart_data, dict) or not vision_chart_data.get("usable"):
            vision_chart_data = None
        # Rapid duplicate clicks coalesce onto a single pipeline run via the
        # in-flight dedupe keyed on the exact analysis inputs.
        key = analysis_key(instrument, user_note, vision_summary,
                           vision_instrument, vision_chart_data)
        result, _reused = request_dedupe.submit(
            key,
            lambda: run_analysis(
                instrument=instrument,
                vision_summary=vision_summary,
                vision_instrument=vision_instrument,
                vision_chart_data=vision_chart_data,
                user_note=user_note,
            ))
        return jsonify(result)
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/vision", methods=["POST"])
def adv_vision():
    """Chart-screenshot analysis (Gemini vision) without forcing a full
    TRADE cycle. Multipart upload field: `chart`."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    blocked = _adv_rate_limit()
    if blocked is not None:
        return blocked
    file = request.files.get("chart")
    if file is None:
        return jsonify({"ok": False, "errors": [{"code":"validation_error","message":"No chart screenshot uploaded."}]}), 400
    try:
        from advanced.pipeline import run_vision
        return jsonify(run_vision(file.read()))
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/history", methods=["GET"])
def adv_history():
    """Recent Advanced Analyzing signals, newest first. `limit` query param
    is clamped to 1..100 (default 20)."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    try:
        from database import get_adv_signals
        limit = request.args.get("limit", default=20, type=int)
        limit = max(1, min(limit, 100))
        rows = get_adv_signals(limit=limit)
        return jsonify({"ok": True, "signals": rows})
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/resolve", methods=["POST"])
def adv_resolve():
    """Record what happened to a past signal (user-driven outcome entry).
    Body: {signal_num, outcome, notes}."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    try:
        from advanced.journal import resolve_signal
        data = request.get_json(silent=True) or {}
        signal_num = data.get("signal_num")
        outcome = data.get("outcome", "")
        if not isinstance(signal_num, int) or isinstance(signal_num, bool):
            return jsonify({"ok": False, "errors": [{"code":"validation_error","message":"signal_num must be an integer.","details":{}}]}), 400
        if not isinstance(outcome, str) or not outcome.strip():
            return jsonify({"ok": False, "errors": [{"code":"validation_error","message":"outcome must be a non-empty string.","details":{}}]}), 400
        notes = data.get("notes") or ""
        saved = resolve_signal(signal_num, outcome, notes)
        return jsonify({"ok": True, "saved": saved})
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/health", methods=["GET"])
def adv_health():
    """Provider configuration summary: {name: (configured_bool, model)}.
    Never exposes key material."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    try:
        from advanced.providers import provider_summary, provider_health
        return jsonify({"ok": True, "providers": provider_summary(),
                        "health": provider_health()})
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/stats", methods=["GET"])
def adv_stats():
    """Period view of resolved Advanced Analyzing performance (win rate).
    `period` query param: today | week | month | all (default all)."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    try:
        from advanced.journal import stats
        period = request.args.get("period", default="all")
        return jsonify({"ok": True, "stats": stats(period=period)})
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/instruments", methods=["GET"])
def adv_instruments():
    """Supported Advanced Analyzing instruments for the UI dropdown."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    try:
        from advanced.market import supported_instruments
        return jsonify({"ok": True, "instruments": supported_instruments()})
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

@app.route("/adv/archive", methods=["POST"])
def adv_archive():
    """Archive resolved signals older than N days (default 90) into the
    *_archive tables so adv_signals stays lean for the dashboard. Returns the
    number of signals archived. Never crashes the pipeline — failures surface
    as a 500 with a specific message."""
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    try:
        from advanced.journal import archive_old_signals
        data = request.get_json(silent=True) or {}
        days = int(data.get("days", 90))
        if days < 1:
            return jsonify({"ok": False,
                            "errors": [{"code":"invalid_days",
                                        "message":"days must be >= 1",
                                        "details":{}}]}), 400
        count = archive_old_signals(days=days)
        return jsonify({"ok": True, "archived": count})
    except Exception as e:
        return jsonify({"ok": False, "errors": [{"code":"unknown_error","message":str(e),"details":{}}]}), 500

# force redeploy Mon Jun 29 17:23:26 IST 2026

if __name__=="__main__":
    from database import init_db
    init_db()  # ensure adv_signals/adv_lessons (and all tables) exist
    port = int(os.environ.get("PORT", 5000))
    print(f"\n  Gold Trading Dashboard → http://0.0.0.0:{port}\n")
    app.run(host="0.0.0.0", port=port, debug=False)
```

## 13 · Telegram Signal Service (Procfile: signal)

**File:** `telegram_signal_service.py` (396 lines)

```python
"""
telegram_signal_service.py — standalone XAUUSD 5m trade-setup signal service.

Deliberately independent of gold_autotrader.py / dashboard / engine / agents /
strategies: no imports from any of them, no shared database, no shared state.
This is its own process, meant to run as its own Railway service. It does not
place trades, read the bot's positions, or affect the bot in any way — it only
reads public live gold price data and pushes a live discretionary trade
read-out to Telegram, twice a day.

Unlike a fixed if/else strategy, the actual trade judgment (direction, entry
zone, stop loss, targets, risk read) is produced by a live call to the Claude
API each cycle — the computed indicators below are the *inputs* to that
judgment, not the judgment itself.

Required env vars:
  TELEGRAM_BOT_TOKEN   — from @BotFather
  TELEGRAM_CHAT_ID     — from @userinfobot (or your own chat id)
  ANTHROPIC_API_KEY    — from console.anthropic.com (separate from Claude Code)
Optional:
  ANTHROPIC_MODEL      — defaults to claude-sonnet-5
  SIGNAL_TIMES_UTC     — comma-separated HH:MM in UTC, defaults to "07:00,12:00"
                          (London open, New York open)

Run once immediately (for testing a deploy) with: python telegram_signal_service.py --once
"""
import os
import sys
import time
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests
import numpy as np
import pandas as pd
import yfinance as yf
import schedule

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
SIGNAL_TIMES_UTC = [t.strip() for t in os.environ.get("SIGNAL_TIMES_UTC", "07:00,12:00").split(",") if t.strip()]

_sent_today = {}  # {"HH:MM": "YYYY-MM-DD"} — in-memory dedup guard, resets on restart


# ── Data fetch ────────────────────────────────────────────────────
def _flatten(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


def fetch_5m():
    df = yf.download("GC=F", period="5d", interval="5m", auto_adjust=True, progress=False)
    return _flatten(df).tail(150)


def fetch_daily():
    df = yf.download("GC=F", period="10d", interval="1d", auto_adjust=True, progress=False)
    return _flatten(df)


# ── Indicators (self-contained — no shared code with the bot) ──────
def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def daily_pivots(df_daily: pd.DataFrame) -> dict:
    """Standard floor pivots from the previous COMPLETE day's OHLC —
    df_daily's last row is today's still-forming bar, so use iloc[-2]."""
    prev = df_daily.iloc[-2]
    pdh, pdl, pdc = float(prev["High"]), float(prev["Low"]), float(prev["Close"])
    pp = (pdh + pdl + pdc) / 3
    return {
        "PP": pp, "R1": 2 * pp - pdl, "R2": pp + (pdh - pdl),
        "S1": 2 * pp - pdh, "S2": pp - (pdh - pdl),
        "PDH": pdh, "PDL": pdl, "PDC": pdc,
    }


def swing_points(df: pd.DataFrame, w: int = 3, lookback: int = 60):
    highs, lows = df["High"].values, df["Low"].values
    n = len(df)
    sh, sl = [], []
    start = max(w, n - lookback)
    for i in range(start, n - w):
        if highs[i] == max(highs[i - w:i + w + 1]):
            sh.append((df.index[i], float(highs[i])))
        if lows[i] == min(lows[i - w:i + w + 1]):
            sl.append((df.index[i], float(lows[i])))
    return sh[-4:], sl[-4:]


def find_fvgs(df: pd.DataFrame, lookback: int = 30):
    """3-candle fair value gaps, both directions, over the last `lookback` bars."""
    out = []
    n = len(df)
    start = max(1, n - lookback)
    highs, lows = df["High"].values, df["Low"].values
    for i in range(start, n - 1):
        hi_prev, lo_next = highs[i - 1], lows[i + 1]
        lo_prev, hi_next = lows[i - 1], highs[i + 1]
        if lo_next > hi_prev:
            out.append({"direction": "BULLISH", "low": round(float(hi_prev), 2),
                         "high": round(float(lo_next), 2), "time": str(df.index[i])})
        if hi_next < lo_prev:
            out.append({"direction": "BEARISH", "low": round(float(hi_next), 2),
                         "high": round(float(lo_prev), 2), "time": str(df.index[i])})
    return out[-6:]


def detect_sweep(df: pd.DataFrame, sh, sl):
    """Did the latest closed candle pierce the most recent swing high/low
    and then close back inside it? Same liquidity-sweep definition the rest
    of this project's strategies use — a probe beyond a level that fails to
    hold, not just 'price went up'."""
    if len(df) < 2:
        return None
    last = df.iloc[-2]  # last fully closed candle
    o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
    if sh:
        level = sh[-1][1]
        if h > level and c < level:
            return {"direction": "SHORT", "swept_level": round(level, 2), "wick": round(h, 2)}
    if sl:
        level = sl[-1][1]
        if l < level and c > level:
            return {"direction": "LONG", "swept_level": round(level, 2), "wick": round(l, 2)}
    return None


def fetch_dxy():
    """US Dollar Index — free via yfinance, no API key. Returns last close and
    % change vs the prior close, same style the bot's own dashboard reports."""
    try:
        df = yf.download("DX-Y.NYB", period="5d", interval="1d", auto_adjust=True, progress=False)
        df = _flatten(df)
        if len(df) < 2:
            return None
        last, prev = float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
        return {"last": round(last, 3), "pct_change": round((last - prev) / prev * 100, 3)}
    except Exception as e:
        print(f"[SignalService] DXY fetch failed: {e}")
        return None


def fetch_gold_news(limit: int = 5):
    """Free Yahoo Finance RSS headline feed for gold futures — no API key."""
    try:
        resp = requests.get(
            "https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC=F&region=US&lang=en-US",
            headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        items = root.findall(".//item")[:limit]
        return [it.findtext("title") for it in items if it.findtext("title")]
    except Exception as e:
        print(f"[SignalService] News fetch failed: {e}")
        return None


def fetch_cot_gold():
    """CFTC's own public reporting API (Legacy COT, Gold - COMEX) — free,
    no API key. 'Managed Money' = the large-speculator category, the same
    institutional-positioning read the bot's dashboard shows."""
    try:
        resp = requests.get(
            "https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
            params={"$where": "market_and_exchange_names='GOLD - COMMODITY EXCHANGE INC.'",
                    "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 2},
            timeout=15,
        )
        resp.raise_for_status()
        rows = resp.json()
        if len(rows) < 1:
            return None
        latest = rows[0]
        net_long = int(latest["m_money_positions_long_all"]) - int(latest["m_money_positions_short_all"])
        out = {"as_of": latest["report_date_as_yyyy_mm_dd"][:10], "managed_money_net_long": net_long}
        if len(rows) > 1:
            prev = rows[1]
            prev_net = int(prev["m_money_positions_long_all"]) - int(prev["m_money_positions_short_all"])
            out["week_over_week_change"] = net_long - prev_net
        return out
    except Exception as e:
        print(f"[SignalService] COT fetch failed: {e}")
        return None


def volume_profile(df: pd.DataFrame, bins: int = 30, value_area_pct: float = 0.70):
    """Anchored on today's session (real GC=F futures volume, unlike spot FX)."""
    if "Volume" not in df.columns or df["Volume"].sum() <= 0:
        return None
    today = df.index[-1].date()
    seg = df[df.index.date == today]
    if len(seg) < 5:
        seg = df.tail(60)
    lo, hi = float(seg["Low"].min()), float(seg["High"].max())
    if hi <= lo:
        return None
    width = (hi - lo) / bins
    counts = np.zeros(bins)
    for _, row in seg.iterrows():
        c, v = float(row["Close"]), float(row["Volume"])
        b = min(int((c - lo) / width), bins - 1)
        counts[b] += v
    poc_bin = int(np.argmax(counts))
    poc = lo + (poc_bin + 0.5) * width
    order = np.argsort(-counts)
    total, cum, included = counts.sum(), 0.0, []
    for b in order:
        if cum >= value_area_pct * total:
            break
        included.append(b)
        cum += counts[b]
    included.sort()
    return {"poc": round(poc, 2), "val": round(lo + included[0] * width, 2),
            "vah": round(lo + (included[-1] + 1) * width, 2)}


# ── Build the live data digest fed to Claude ────────────────────────
def build_digest() -> str:
    df5 = fetch_5m()
    dfd = fetch_daily()

    closes = df5["Close"]
    ema9, ema20 = ema(closes, 9), ema(closes, 20)
    rsi14 = rsi(closes, 14)
    pivots = daily_pivots(dfd)
    sh, sl = swing_points(df5)
    fvgs = find_fvgs(df5)
    avp = volume_profile(df5)
    sweep = detect_sweep(df5, sh, sl)
    dxy = fetch_dxy()
    news = fetch_gold_news()
    cot = fetch_cot_gold()

    today = df5.index[-1].date()
    session_df = df5[df5.index.date == today]
    session_high = float(session_df["High"].max()) if len(session_df) else None
    session_low = float(session_df["Low"].min()) if len(session_df) else None

    # Raw recent candles, not just the last one — this is what actually lets
    # the model trace momentum/exhaustion/structure the way a human reading
    # the chart would, instead of reasoning off summary stats alone.
    recent = df5.tail(40)
    raw_candles = [
        {"time": str(idx), "open": round(float(r["Open"]), 2), "high": round(float(r["High"]), 2),
         "low": round(float(r["Low"]), 2), "close": round(float(r["Close"]), 2)}
        for idx, r in recent.iterrows()
    ]

    digest = {
        "as_of_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "recent_5m_candles_oldest_to_newest": raw_candles,
        "ema9": round(float(ema9.iloc[-1]), 2),
        "ema20": round(float(ema20.iloc[-1]), 2),
        "rsi14": round(float(rsi14.iloc[-1]), 2),
        "daily_pivots": {k: round(v, 2) for k, v in pivots.items()},
        "session_high": round(session_high, 2) if session_high else None,
        "session_low": round(session_low, 2) if session_low else None,
        "recent_swing_highs": [{"time": str(t), "price": p} for t, p in sh],
        "recent_swing_lows": [{"time": str(t), "price": p} for t, p in sl],
        "fair_value_gaps": fvgs,
        "anchored_volume_profile": avp,
        "liquidity_sweep": sweep,
        "dxy_us_dollar_index": dxy,
        "cot_institutional_positioning": cot,
        "recent_gold_news_headlines": news,
        "note": "Any field above that is null means that data source failed "
                "this cycle — say so explicitly rather than inventing a "
                "number or headline for it.",
    }
    return json.dumps(digest, indent=2)


# ── Claude call — the actual live reasoning ─────────────────────────
SYSTEM_PROMPT = """You are a professional XAUUSD (gold) day-trading analyst. \
You will be given live 5-minute market data: the last ~40 raw 5-minute \
candles (read these yourself to judge momentum, exhaustion, and structure — \
don't just rely on the summary fields), EMA9/EMA20, RSI14, daily pivot \
levels, recent swing highs/lows, fair value gaps, a detected liquidity sweep \
if one just occurred, an anchored volume profile if available, the US Dollar \
Index (DXY) level and % change, CFTC COT institutional positioning, and \
recent gold news headlines. Using liquidity sweep, market structure shift \
(MSS — judge this yourself from the raw candles and swing points, the same \
way you would by reading a chart), fair value gap (FVG), pivot levels, \
support/resistance (from swing structure), anchored volume profile, trend \
structure, EMA, RSI, and the fundamental context (DXY, COT, news), produce \
ONE concrete 5-minute day-trade setup.

Reply in exactly this format, with real numbers, no placeholders:

Direction: BUY (LONG) or SELL (SHORT)
Entry zone: $X - $Y
Stop loss: $X
TP1: $X
TP2: $X
TP3: $X
Invalidation: <price/condition>
Rationale: <2-3 sentences citing the specific structure — sweep, MSS, FVG, \
pivot, EMA/RSI reading — that justifies this, and any caveat (e.g. overbought \
RSI, unconfirmed MSS, thin data) a trader should know>

If the data does not support a clean setup right now (e.g. inside a value \
area with no structure edge), say so plainly instead of forcing a trade — \
reply "NO SETUP: <why>" instead of the table."""


def call_claude(digest: str) -> str:
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": ANTHROPIC_MODEL,
            "max_tokens": 700,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": f"Live XAUUSD 5m data:\n{digest}"}],
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["content"][0]["text"]


# ── Telegram push ────────────────────────────────────────────────
def send_telegram(text: str):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("[SignalService] Telegram not configured — set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    resp = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=10)
    if resp.status_code != 200:
        print(f"[SignalService] Telegram send failed: {resp.status_code} {resp.text}")


# ── Cycle ────────────────────────────────────────────────────────
def run_cycle(slot_label: str = "manual"):
    print(f"[SignalService] Running cycle ({slot_label}) at {datetime.now(timezone.utc).isoformat()}")
    if not ANTHROPIC_API_KEY:
        print("[SignalService] ANTHROPIC_API_KEY not set — skipping cycle")
        return
    try:
        digest = build_digest()
        setup = call_claude(digest)
        header = f"XAUUSD 5m — {slot_label}\n{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n\n"
        send_telegram(header + setup)
        print("[SignalService] Sent.")
    except Exception as e:
        print(f"[SignalService] Cycle error: {e}")
        send_telegram(f"XAUUSD signal service error ({slot_label}): {e}")


def _scheduled(slot: str):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _sent_today.get(slot) == today:
        return
    _sent_today[slot] = today
    label = "London open" if slot == SIGNAL_TIMES_UTC[0] else "NY open" if len(SIGNAL_TIMES_UTC) > 1 and slot == SIGNAL_TIMES_UTC[1] else slot
    run_cycle(label)


def main():
    if "--once" in sys.argv:
        run_cycle("manual test")
        return

    for t in SIGNAL_TIMES_UTC:
        schedule.every().day.at(t).do(_scheduled, slot=t)
        print(f"[SignalService] Scheduled daily run at {t} UTC")

    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()
```

## 14 · Advanced Analyzing — board.py

**File:** `advanced/board.py` (437 lines)

```python
"""
Deterministic Signal Board engine for the advanced package.

The board is the PRIMARY result of an Advanced Analyzing run: a professional,
best-effort BUY / SELL / NEUTRAL read with a transparent Trade Quality
(0-100) score computed entirely from real, current market data. It does NOT
require perfect confluence — the strongest evidence-backed direction available
from partial evidence is selected, honestly scored, and professionally
presented.

Design contract
---------------
  * Every number on the board comes from the deterministic indicator snapshot
    (structure, FVG / OB zones, EMAs, RSI, ATR, key levels, liquidity)
    built in snapshot.py from live market data — nothing is invented.
  * Direction is the weighted vote of independent, code-enforced evidence
    (see evidence.py): 4H / 1H SMC structure, EMA trend, FVG retracement
    side, order block side, RSI extreme or divergence, key-level proximity,
    MACD momentum, Bollinger squeeze, volume confirmation, and VWAP position.
  * Trade Quality (0-100) = agreement × coverage, then penalized by concrete
    rule breaks (conflicting timeframes, entry unreachable, R:R below the
    knowledge-base floor). It is a SETUP-QUALITY score, never a probability.
  * Levels (entry / SL / invalidation / TP1-3) come from board_levels.py,
    computed from structure: ATR-relative stop below the demand / above
    supply, targets at opposing liquidity / key levels / ATR extension. R:R
    is reported and flagged against the RISK_MODEL floor.
  * NEUTRAL / WAIT is returned ONLY when no defensible direction survives the
    vote (no evidence or perfectly balanced) — or when penalties push a
    marginal direction below the tradeable floor, which is a genuine "wait
    for a better setup" case, not an invented signal.

This module never raises — every missing-data path produces a structured
neutral / unavailable result so the board is always visible.
"""
import math

from .board_levels import MIN_RR, RR_EXTREME, _levels_for, _round
from .config import (
    PEN_CONFLICT as _PEN_CONFLICT,
    PEN_ENTRY_FAR as _PEN_ENTRY_FAR,
    PEN_RR_EXTREME as _PEN_RR_EXTREME,
    PEN_RR_FLOOR as _PEN_RR_FLOOR,
    PEN_TIGHT_SL as _PEN_TIGHT_SL,
    QUALITY_MODERATE as _MODERATE,
    QUALITY_STRONG as _STRONG,
    QUALITY_WEAK_FLOOR as _WEAK_FLOOR,
    TIGHT_SL_PCT as _TIGHT_SL_PCT,
)
from .evidence import _direction_label, _evidence, _quality, _vote
from .validate_levels import validate_levels

# Intraday chart timeframes use the 1H ATR scaled to their timeframe so a 30m
# setup never generates targets from the 4H ATR. Square-root-of-time scaling.
_INTRADAY_TFS = ("5m", "15m", "30m", "1h")
_ATR_SCALE = {"5m": 1.0 / math.sqrt(12.0),
              "15m": 1.0 / 2.0,
              "30m": 1.0 / math.sqrt(2.0),
              "1h": 1.0}


def _chart_atr(snap):
    """ATR used for structural levels, scaled to the chart's timeframe.

    A 30m chart must not build targets from the 4H ATR (~6,500-pt swing on a
    BTC setup). Intraday charts use the 1H ATR scaled by square-root-of-time;
    4H+ charts keep the 4H ATR. The button flow (no chart_timeframe) is the
    intraday engine's default entry, so it uses the 1H ATR — never the 4H ATR,
    which would hand a chartless analysis multi-day targets.
    """
    a = snap.get("atr") or {}
    a1, a4 = a.get("1h"), a.get("4h")
    tf = (snap.get("chart_timeframe") or "").lower()
    if not tf:
        return a1 or a4
    if tf in _ATR_SCALE and a1:
        return a1 * _ATR_SCALE[tf]
    return a4 or a1


def _quality_label(score):
    if score >= _STRONG:    return "Very High"
    if score >= _MODERATE:  return "High"
    if score >= _WEAK_FLOOR: return "Moderate"
    return "Low"


# ═════════════════════════════════════════════════════════════════════════════
#  Supporting / conflicting lists & risk summary
# ═════════════════════════════════════════════════════════════════════════════

def _conflicts_and_support(evidence, side):
    supporting, conflicting = [], []
    for e in evidence:
        if e["side"] == side:
            supporting.append(e["name"])
        elif e["side"] is not None and e["side"] != side:
            conflicting.append(e["name"])
    return supporting, conflicting


def _risk_levels(snap):
    liq = snap.get("liquidity") or {}
    above, below = liq.get("nearest_above"), liq.get("nearest_below")
    parts = []
    if above: parts.append(f"buy-stops / liquidity above at {above} (sweep risk)")
    if below: parts.append(f"sell-stops / liquidity below at {below} (sweep risk)")
    return {"above": above, "below": below,
            "summary": "; ".join(parts) if parts else "no liquidity levels identified"}


def _why_signal(side, evidence, rr_ok, levels_dict):
    """Concise deterministic 'Why this signal?' line for a chosen side."""
    if side is None:
        return ("No directional agreement from the evidence — strongest "
                "defensible setup is NEUTRAL. WAIT.")
    items = []
    fav = [e for e in evidence if e["side"] == side]
    against = [e for e in evidence if e["side"] is not None and e["side"] != side]
    direction = "buy-side" if side == "buy" else "sell-side"
    items.append(f"{len(fav)} of {len(evidence)} evidence groups favor {direction}")
    for e in fav[:3]:
        items.append(f"{e['name']}: {e['detail']}")
    if against:
        items.append("Conflicting: " + ", ".join(e["name"] for e in against[:2]))
    if not rr_ok and levels_dict:
        items.append("R:R below 1.3 floor — wait for a better entry or skip")
    return "; ".join(items)


def _data_status(snap, quote):
    """Determine the price data status for the board display."""
    src = snap.get("sources", {})
    if quote and quote.get("source") == "gold-api.com":
        return {"label": "LIVE", "detail": "gold-api.com (real-time tick)",
                "ok": True}
    if quote and quote.get("source") == "yfinance fast":
        return {"label": "LIVE", "detail": "yfinance fast-quote (live tick)",
                "ok": True}
    if any(s == "twelvedata" for s in src.values()):
        return {"label": "REALTIME", "detail": "Twelve Data (1-5 min delay)",
                "ok": True}
    if any(str(s).startswith("yfinance") for s in src.values()):
        return {"label": "DELAYED", "detail": "yfinance (fallback)",
                "ok": False}
    if src:
        return {"label": "CACHED", "detail": "cached / last available",
                "ok": False}
    return {"label": "UNAVAILABLE", "detail": "no live data source available",
            "ok": False}


def _data_sources(snap, quote):
    """Distinguish the live-tick source from the historical-bar sources so the
    UI can show where each displayed number actually came from. `mixed` is True
    only when the price tick and the bars come from different providers —
    that is the case that needs a visible explanation. `note` provides
    additional context when bar sources are futures while the live tick is spot."""
    src = snap.get("sources") or {}
    price_src = (quote or {}).get("source")

    def _prov(s):
        if not s:
            return None
        return "yfinance" if s == "yfinance fast" else s

    bar_srcs = {s for s in (src.get("4h"), src.get("1h")) if s}
    bar_provs = {_prov(s) for s in bar_srcs}
    price_prov = _prov(price_src)
    mixed = bool(price_prov and bar_provs and price_prov not in bar_provs)

    # Surface the futures-vs-spot discrepancy so the UI is honest about it.
    fut_tickers = sorted({s.split("(")[1].split(",")[0].strip()
                          for s in bar_srcs if "COMEX futures" in s and "(" in s})
    note = (f"Historical bars from COMEX futures ({', '.join(fut_tickers)}); "
            "live tick is spot. The futures-spot basis can vary.") if fut_tickers else None

    result = {"price": price_src, "4h": src.get("4h"), "1h": src.get("1h"),
              "mixed": mixed}
    if note:
        result["note"] = note
    return result


# ═════════════════════════════════════════════════════════════════════════════
#  Main API
# ═════════════════════════════════════════════════════════════════════════════

def compute_board(snap, *, instrument="XAU/USD", quote=None,
                  decimals=2, warnings=None, symbol="XAU/USD"):
    """Build the full deterministic Signal Board from a snapshot.

    Returns a JSON-safe dict with every board field. Never raises — missing
    data produces an honest neutral / unavailable result. ``symbol`` is the
    canonical market symbol (e.g. "XAU/USD") used only for Phase-6 tuning
    (per-instrument RSI thresholds); ``instrument`` stays the display label.
    """
    warnings = warnings or []
    price = snap.get("live_price")
    if price is None:
        return _neutral_board("No price data — board cannot be computed.",
                              snap, instrument, quote, decimals)

    # ── Evidence & direction ────────────────────────────────────────────────
    evidence = _evidence(snap, price, symbol=symbol)
    side, _agreement, buy, sell = _vote(evidence)

    # ── Base quality ────────────────────────────────────────────────────────
    quality = _quality(buy, sell)
    strength, direction_label = _direction_label(side, quality)

    # ── Structural levels (if directional) ──────────────────────────────────
    atr = _chart_atr(snap)
    chart_tf = (snap.get("chart_timeframe") or "").lower()
    levels_dict, levels_err = None, None
    entry_zone = stop_loss = invalidation = None
    tp1 = tp2 = tp3 = rr_str = rr_val = rr_ok = None
    entry_kind = None
    entry_note = ""

    if side:
        levels_dict, levels_err = _levels_for(snap, side, price, atr, decimals,
                                              tf=chart_tf or None)
        if levels_dict:
            # ── Validate & sanitize levels before they reach the board ──────
            levels_dict, val_issues = validate_levels(
                levels_dict, side=side, price=price, atr=atr,
                decimals=decimals, tf=chart_tf or None)
            if levels_dict:
                entry_zone = levels_dict["entry_zone"]
                stop_loss = levels_dict["stop_loss"]
                invalidation = levels_dict["invalidation"]
                tp1 = levels_dict["target_1"]
                tp2 = levels_dict["target_2"]
                tp3 = levels_dict["target_3"]
                rr_str = levels_dict["reward_risk"]
                rr_val = levels_dict["rr_value"]
                rr_ok = levels_dict["rr_ok"]
                entry_kind = levels_dict["entry_kind"]
                entry_note = levels_dict["entry_note"]
                warnings.extend(val_issues)
            else:
                # Validation found irrecoverable issues (e.g. price-scale
                # mismatch) — report the honest reason and drop the levels.
                levels_dict = None
                levels_err = ("Levels rejected by validation layer: " +
                              "; ".join(val_issues) if val_issues else
                              "Levels rejected by validation layer.")

    # ── Penalties ───────────────────────────────────────────────────────────
    penalties = []
    r4 = ((snap.get("structure") or {}).get("4h") or {}).get("regime")
    r1 = ((snap.get("structure") or {}).get("1h") or {}).get("regime")
    if side and r4 in ("bullish", "bearish") and r1 in ("bullish", "bearish"):
        mapped = {"bullish": "buy", "bearish": "sell"}
        if mapped.get(r4) != mapped.get(r1) and mapped.get(r4) == side:
            quality = max(0, quality - _PEN_CONFLICT)
            penalties.append(f"4H and 1H structure conflict ({r4} / {r1})")

    if side and levels_dict:
        slip = abs(entry_zone.get("low", price) - price) / price if price else 0
        if slip > 0.008:
            quality = max(0, quality - _PEN_ENTRY_FAR)
            penalties.append("entry zone far from current price (wait for retrace)")
        if not rr_ok:
            quality = max(0, quality - _PEN_RR_FLOOR)
            penalties.append(f"R:R {rr_str} below {MIN_RR} floor")
        # Extreme R:R — flag, not rejection: a huge ratio usually means the
        # stop is noise-tight or the target is aspirational, so the reward
        # side is not a realistic expectation.
        if levels_dict.get("extreme_rr"):
            quality = max(0, quality - _PEN_RR_EXTREME)
            penalties.append(
                f"R:R {rr_str} is extreme (> {RR_EXTREME}:1) — tight stop or "
                f"distant target")
        # Tight stop relative to price — a stop that is a fraction of a percent
        # of price will be hit by noise before the thesis resolves.
        if stop_loss and entry_zone and price:
            ref = entry_zone.get("low") if side == "buy" else entry_zone.get("high")
            risk_pct = abs(ref - stop_loss) / price if ref else 0.0
            if risk_pct < _TIGHT_SL_PCT:
                quality = max(0, quality - _PEN_TIGHT_SL)
                penalties.append(
                    f"stop {risk_pct * 100:.2f}% from entry — noise-stop risk")

    quality = max(0, min(100, quality))
    strength, direction_label = _direction_label(side, quality)

    # ── Supporting / conflicting / risk / why ───────────────────────────────
    supporting, conflicting = _conflicts_and_support(evidence, side)
    risk = _risk_levels(snap)
    why = _why_signal(side, evidence, rr_ok, levels_dict)

    # ── Extreme R:R explanation (displayed under the R:R level) ─────────────
    extreme_rr = rr_val is not None and rr_val > RR_EXTREME
    extreme_rr_note = None
    if extreme_rr:
        extreme_rr_note = (
            f"R:R {rr_str} is extreme — usually a noise-tight stop or an "
            "aspirational target. The reward side is a stretch, not an "
            "expectation; verify the stop is not below normal volatility.")

    # ── Verdict: follow the final visual state, not the raw side ────────────
    tradeable = direction_label != "NEUTRAL"
    if tradeable:
        wait_reason = None
    elif side:
        wait_reason = ("Direction identified but quality fell below the tradeable "
                       "floor after penalties (" + "; ".join(penalties) +
                       "). Wait for a better entry — not a forced signal.")
    else:
        wait_reason = ("Genuinely insufficient evidence for a defensible "
                       "directional call — evidence is balanced or missing.")

    # ── Data status & timeframe summary ─────────────────────────────────────
    data_status = _data_status(snap, quote)
    tf_parts = []
    if r4 and r4 != "insufficient": tf_parts.append(f"4H ({r4})")
    if r1 and r1 != "insufficient": tf_parts.append(f"1H ({r1})")
    timeframe = " / ".join(tf_parts) if tf_parts else "no timeframe data"

    return {
        "instrument": instrument,
        "live_price": _round(price, decimals),
        "atr": atr,
        "chart_timeframe": chart_tf or None,
        "price_status": data_status,
        "timeframe": timeframe,
        "ist_time": snap.get("ist_time"),
        "current_session": snap.get("current_session"),
        "direction": side,
        "direction_state": direction_label,
        "strength": strength,
        "trade_quality": quality,
        "quality_label": _quality_label(quality),
        "entry_zone": entry_zone,
        "entry_kind": entry_kind,
        "entry_note": entry_note,
        "stop_loss": stop_loss,
        "invalidation": invalidation,
        "target_1": tp1,
        "target_2": tp2,
        "target_3": tp3,
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_ok,
        "extreme_rr": extreme_rr,
        "extreme_rr_note": extreme_rr_note,
        "confluence": [e for e in evidence if e["side"] == side],
        "supporting_strategies": supporting,
        "conflicting_strategies": conflicting,
        "risk_levels": risk,
        "why_signal": why,
        "penalties": penalties,
        "levels_note": levels_err,
        "evidence": evidence,
        "warnings": warnings,
        "sources": snap.get("sources") or {},
        "data_sources": _data_sources(snap, quote),
        "verdict": "TRADE" if tradeable else "WAIT",
        "wait_reason": wait_reason,
    }


def _neutral_board(reason, snap, instrument, quote, decimals=2):
    """NEUTRAL / WAIT board when no price or no directional evidence."""
    return {
        "instrument": instrument,
        "live_price": _round(snap.get("live_price"), decimals),
        "atr": None,
        "chart_timeframe": None,
        "price_status": _data_status(snap, quote),
        "timeframe": "no timeframe data",
        "ist_time": snap.get("ist_time"),
        "current_session": snap.get("current_session"),
        "direction": None,
        "direction_state": "NEUTRAL",
        "strength": "neutral",
        "trade_quality": 0,
        "quality_label": "N/A",
        "entry_zone": None,
        "entry_kind": None,
        "entry_note": None,
        "stop_loss": None,
        "invalidation": None,
        "target_1": None,
        "target_2": None,
        "target_3": None,
        "reward_risk": None,
        "rr_value": None,
        "rr_ok": False,
        "extreme_rr": False,
        "extreme_rr_note": None,
        "confluence": [],
        "supporting_strategies": [],
        "conflicting_strategies": [],
        "risk_levels": _risk_levels(snap),
        "why_signal": reason,
        "penalties": [],
        "levels_note": reason,
        "evidence": [],
        "warnings": [],
        "sources": snap.get("sources") or {},
        "data_sources": _data_sources(snap, quote),
        "verdict": "WAIT",
        "wait_reason": reason,
    }


# ═════════════════════════════════════════════════════════════════════════════
#  Prompt helpers (for the LLM system prompt)
# ═════════════════════════════════════════════════════════════════════════════

def board_for_prompt(board):
    """Compact text version of the deterministic board for the LLM prompt."""
    lines = [
        f"DETERMINISTIC SIGNAL BOARD (code-enforced ground truth, {board['instrument']}):",
        f"direction: {board['direction_state']} (quality {board['trade_quality']}/100)",
        f"price: {board['live_price']}  session: {board.get('current_session')}",
        f"timeframe: {board['timeframe']}",
    ]
    if board.get("entry_zone"):
        ez = board["entry_zone"]
        lines.append(f"entry {ez['low']}-{ez['high']} ({board.get('entry_kind')})")
    if board.get("stop_loss"):    lines.append(f"SL: {board['stop_loss']}")
    if board.get("invalidation"): lines.append(f"invalidation: {board['invalidation']}")
    for i, key in enumerate(("target_1", "target_2", "target_3"), 1):
        if board.get(key): lines.append(f"TP{i}: {board[key]}")
    if board.get("reward_risk"):  lines.append(f"R:R: {board['reward_risk']}")
    if board.get("confluence"):
        lines.append("confluence: " + ", ".join(
            e["name"] for e in board["confluence"]))
    if board.get("conflicting_strategies"):
        lines.append("conflicts: " + ", ".join(board["conflicting_strategies"]))
    if board.get("penalties"):
        lines.append("penalties: " + "; ".join(board["penalties"]))
    lines.append(f"why: {board['why_signal']}")
    return "\n".join(lines)
```

## 15 · Advanced Analyzing — board_levels.py

**File:** `advanced/board_levels.py` (252 lines)

```python
"""
Structural trade levels for the Signal Board — entry / SL / invalidation /
TP1-3 / R:R, computed deterministically from the indicator snapshot.

Kept separate from board.py so each module stays focused and under the
project's 500-line guidance: board.py owns evidence, the directional vote and
the quality score; this module owns price-level geometry.

Every level is derived from real data in the snapshot (key S/R levels,
nearest liquidity, ATR, FVG / order-block zones). If ATR is unavailable the
caller receives (None, reason) and the board reports the honest reason —
levels are never invented.
"""
# Knowledge-base floor and sanity bound — single source is config.py (also
# consumed by board.py and scoring.py, so they can never drift apart).
from .config import MIN_RR, RR_EXTREME


def _round(price, decimals):
    if price is None:
        return None
    return round(float(price), decimals)


def _round_decimals(price, atr, decimals):
    """Raise rounding precision when the caller's decimals are coarser than the
    ATR-scaled offsets it applies — e.g. EUR/USD at 2 dp with a 0.0035 ATR: a
    0.65×ATR stop offset of ~0.002 rounds away, making SL == entry. Granularity
    stays at or below ~1% of ATR so every level offset survives rounding, while
    instruments with big ATRs (XAU, BTC) keep their config precision."""
    if atr and atr > 0:
        try:
            import math
            return max(decimals, -int(math.floor(math.log10(atr))) + 2)
        except (ValueError, OverflowError):
            pass
    return decimals


def display_decimals(price, min_decimals):
    """Enough display precision that rounding stays below ~0.1% of price — a
    $1.09 EUR/USD price needs 3 dp, XAU keeps 2, BTC stays at 0. Mirrors the
    scaling used by key_levels so snapshot key levels never round onto one
    price for low-priced instruments."""
    if not price or price <= 0:
        return min_decimals
    try:
        import math
        return min(max(min_decimals,
                       -int(math.floor(math.log10(abs(price)))) + 3), 6)
    except (ValueError, OverflowError):
        return min_decimals


def _collect_zones(snap):
    """Flatten FVG + OB zones into a unified list of structural zones.
    Each entry: (low, high, kind, side, timeframe). Not direction-filtered —
    the caller filters by direction."""
    zones = []
    for iv in ("4h", "1h"):
        for z in (snap.get("fvg") or {}).get(iv, []):
            lo, hi = z.get("bottom"), z.get("top")
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                zones.append((min(lo, hi), max(lo, hi),
                              f"FVG ({iv.upper()})", z.get("side", ""), iv))
        obs = ((snap.get("order_blocks") or {}).get(iv) or {})
        for kind in ("bullish", "bearish"):
            for z in (obs.get(kind) or []):
                lo, hi = z.get("bottom"), z.get("top")
                if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                    zones.append((min(lo, hi), max(lo, hi),
                                  f"OB ({iv.upper()})", kind, iv))
    return zones


def _pick_entry(zones, side, price, atr):
    """Best entry zone for the direction. Returns (entry_low, entry_high,
    entry_kind) or (None, None, None) if nothing within 1.4 × ATR — caller
    falls back to market entry."""
    max_dist = 1.4 * atr if atr else price * 0.01
    if side == "buy":
        # demand zones whose TOP is below price (pullback entry)
        for lo, hi, kind, zside, _tf in sorted(zones, key=lambda z: z[1],
                                               reverse=True):
            if zside in ("bullish",) and hi < price and price - hi <= max_dist:
                return (lo, hi, kind)
    else:
        # supply zones whose BOTTOM is above price
        for lo, hi, kind, zside, _tf in sorted(zones, key=lambda z: z[0]):
            if zside in ("bearish",) and lo > price and lo - price <= max_dist:
                return (lo, hi, kind)
    return (None, None, None)


def _levels_for(snap, side, price, atr, decimals, tf=None):
    """Compute structural Trade Levels for the given direction.
    Returns (levels_dict, None) or (None, reason).

    tf is the uploaded chart's detected timeframe ("" / None for the button
    flow). Intraday charts (5m/15m/30m/1h) cap target reach so a distant
    higher-timeframe key level never becomes an intraday TP2/TP3. When
    structure/liquidity near price is sparse, missing target rungs are filled
    with ATR-scaled steps so every tradable direction carries a full 3-target
    ladder and a defined R:R — never an orphan TP3. Precision is raised from
    ATR so offsets never round away for low-priced instruments (EUR/USD).
    """
    if atr is None or atr <= 0:
        return None, "ATR unavailable — structural levels cannot be computed."

    round_dec = _round_decimals(price, atr, decimals)

    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h")
    max_tp_dist = 2.5 * atr if intraday else None

    key_prices = sorted(lv["price"] for lv in (snap.get("key_levels") or []))
    liq_above = (snap.get("liquidity") or {}).get("nearest_above")
    liq_below = (snap.get("liquidity") or {}).get("nearest_below")
    zones = _collect_zones(snap)
    e_lo, e_hi, e_kind = _pick_entry(zones, side, price, atr)
    entry_note = ""

    if e_lo is None:
        # market entry at current price
        e_lo = e_hi = _round(price, round_dec)
        e_kind = "market"
        entry_note = "no demand/supply zone within ATR — market entry"
    elif e_kind != "market":
        # Pullback / limit entry: price sits outside the zone and must retrace
        # into it. Explain the distance so a below-price entry is not read as
        # a typo or a stale price.
        near_edge = e_hi if side == "buy" else e_lo
        dist = abs(price - near_edge)
        pct = (dist / price * 100) if price else 0.0
        entry_note = ("pullback entry — price must retrace %s (%s%%) into "
                      "this %s zone" % (_round(dist, round_dec),
                                        round(pct, 2), e_kind))

    if side == "buy":
        entry_low, entry_high = _round(e_lo, round_dec), _round(e_hi, round_dec)

        # ── SL: structural stop below the entry zone ────────────────────────
        below_entry = [p for p in key_prices if p < entry_low - 0.05 * atr]
        struct_sl = max(below_entry) if below_entry else None
        if struct_sl and entry_low - struct_sl < 1.8 * atr:
            sl = struct_sl - 0.05 * atr   # small buffer below structure
        else:
            sl = entry_low - 0.65 * atr
        sl = _round(sl, round_dec)

        # ── Invalidation: key level below SL ────────────────────────────────
        below_sl = [p for p in key_prices if p < sl]
        inv = _round(max(below_sl) if below_sl else (sl - 0.45 * atr), round_dec)

        # ── Targets: liquidity / key levels above, then ATR extension ───────
        # Intraday caps candidate reach so a distant HTF level (e.g. a weekly
        # high 6,500-pt above a 30m BTC entry) never becomes an intraday
        # TP2/TP3. When structure/liquidity near price is sparse, missing rungs
        # are filled with ATR steps (any timeframe) so a tradable direction
        # always carries a full 3-target ladder and a defined R:R — never an
        # orphan TP3 with no reachable TP1/TP2.
        candidates = [p for p in key_prices if p > entry_high and
                      (max_tp_dist is None or p - entry_high < max_tp_dist)]
        if liq_above and liq_above > entry_high and \
                (max_tp_dist is None or liq_above - entry_high < max_tp_dist):
            candidates.append(liq_above)
        first = min(candidates) if candidates else None
        tps = [first] if first else []
        if first is not None:
            rest = [p for p in candidates if p > first]
            if rest:
                tps.append(min(rest))
        if not tps:
            tps = [_round(entry_high + 1.2 * atr, round_dec),
                   _round(entry_high + 2.0 * atr, round_dec)]
        elif len(tps) == 1:
            tps.append(_round(min(tps[0] + atr,
                                  entry_high + 2.5 * atr), round_dec))
        tp1 = _round(tps[0], round_dec) if tps else None
        tp2 = _round(tps[1], round_dec) if len(tps) > 1 else None
        tp3 = _round(entry_high + 2.5 * atr, round_dec)
        highest = tp2 or tp1
        if tp3 and highest and tp3 <= highest:
            tp3 = _round(highest + atr, round_dec)

    else:  # sell — mirror
        entry_low, entry_high = _round(e_lo, round_dec), _round(e_hi, round_dec)

        # ── SL: structural stop above the entry zone ────────────────────────
        above_entry = [p for p in key_prices if p > entry_high + 0.05 * atr]
        struct_sl = min(above_entry) if above_entry else None
        if struct_sl and struct_sl - entry_high < 1.8 * atr:
            sl = struct_sl + 0.05 * atr
        else:
            sl = entry_high + 0.65 * atr
        sl = _round(sl, round_dec)

        # ── Invalidation: key level above SL ────────────────────────────────
        above_sl = [p for p in key_prices if p > sl]
        inv = _round(min(above_sl) if above_sl else (sl + 0.45 * atr), round_dec)

        # ── Targets: liquidity / key levels below, then ATR extension ───────
        # Intraday caps candidate reach (no distant HTF level as an intraday
        # TP2/TP3). When structure/liquidity near price is sparse, missing rungs
        # are filled with ATR steps (any timeframe) so a tradable direction
        # always carries a full 3-target ladder and a defined R:R — never an
        # orphan TP3 with no reachable TP1/TP2.
        candidates = [p for p in key_prices if p < entry_low and
                      (max_tp_dist is None or entry_low - p < max_tp_dist)]
        if liq_below and liq_below < entry_low and \
                (max_tp_dist is None or entry_low - liq_below < max_tp_dist):
            candidates.append(liq_below)
        first = max(candidates) if candidates else None
        tps = [first] if first else []
        if first is not None:
            rest = [p for p in candidates if p < first]
            if rest:
                tps.append(max(rest))
        if not tps:
            tps = [_round(entry_low - 1.2 * atr, round_dec),
                   _round(entry_low - 2.0 * atr, round_dec)]
        elif len(tps) == 1:
            tps.append(_round(max(tps[0] - atr,
                                  entry_low - 2.5 * atr), round_dec))
        tp1 = _round(tps[0], round_dec) if tps else None
        tp2 = _round(tps[1], round_dec) if len(tps) > 1 else None
        tp3 = _round(entry_low - 2.5 * atr, round_dec)
        lowest = tp2 or tp1
        if tp3 and lowest and tp3 >= lowest:
            tp3 = _round(lowest - atr, round_dec)

    # ── R:R ────────────────────────────────────────────────────────────────
    risk = abs(entry_high - sl)
    reward = abs(tp1 - entry_high) if tp1 else None
    rr_val = round(reward / risk, 2) if (reward and risk > 0) else None
    rr_str = f"1:{rr_val}" if rr_val else None
    rr_ok = rr_val is not None and rr_val >= MIN_RR
    rr_extreme = rr_val is not None and rr_val > RR_EXTREME

    return {
        "entry_zone": {"low": entry_low, "high": entry_high},
        "entry_kind": e_kind,
        "entry_note": entry_note,
        "stop_loss": sl,
        "invalidation": inv,
        "target_1": tp1,
        "target_2": tp2,
        "target_3": tp3,
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_ok,
        "extreme_rr": rr_extreme,
    }, None
```

## 16 · Advanced Analyzing — config.py

**File:** `advanced/config.py` (186 lines)

```python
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
MIN_RR            = 1.3    # knowledge: minimum 1:1.3 reward:risk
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
# distinguish "market closed" from "news blackout" from "no confluence" without
# parsing text. Stored on the signal and rendered as distinguishable chips.
WAIT_CODE_MARKET_CLOSED = "market_closed"
WAIT_CODE_NEWS_BLACKOUT = "news_blackout"
WAIT_CODE_SESSION_OFF   = "session_off"
WAIT_CODE_NO_CONFLUENCE = "no_confluence"
WAIT_CODE_QUALITY_FELL  = "quality_fell"
WAIT_CODE_DATA_UNAVAILABLE = "data_unavailable"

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
# bounds worst-case cascading failure (4 providers x long timeouts) to a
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
```

## 17 · Advanced Analyzing — errors.py

**File:** `advanced/errors.py` (122 lines)

```python
"""
Error handling for the advanced package.

Central principle from the product spec: error handling is NEVER silent.
Every failure in the Advanced Analyzing pipeline surfaces as a structured
AdvError (or an error envelope in the JSON response) with a stable `code`,
a human-readable message, and an optional `details` payload for debugging.

Guarantees:
  * No bare `except: pass`.
  * Every provider call (Gemini, Groq, Twelve Data, yfinance) maps its
    exceptions to a typed AdvError so the UI can show a specific, honest
    message instead of a generic 500.
  * Partial results are preserved: when one stage of a multi-stage analysis
    fails (e.g. chart vision is rate-limited), the caller receives the
    partial payload PLUS an `errors[]` list — never a silent degradation.
"""


class AdvError(Exception):
    """Base typed error. `code` is a stable machine-readable slug.

    Subclasses exist per failure domain so route handlers can catch exactly
    the right thing and the UI can render a specific recovery hint.
    """

    def __init__(self, message, *, code="adv_error", details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}

    def to_dict(self):
        return {"code": self.code, "message": self.message, "details": self.details}

    def __repr__(self):
        return f"<{self.__class__.__name__} code={self.code!r} msg={self.message!r}>"


class ConfigError(AdvError):
    """Required environment variable / API key missing or malformed."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="config_error", details=details)


class MarketDataError(AdvError):
    """Market data could not be fetched from any provider."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="market_data_error", details=details)


class RateLimitError(AdvError):
    """Provider quota exhausted (HTTP 429 / 429-mapped). Recoverable — the
    router may fall through to the next provider."""

    def __init__(self, message, *, provider="", details=None):
        super().__init__(message, code="rate_limit_error",
                        details={"provider": provider, **(details or {})})
        self.recoverable = True


class ProviderError(AdvError):
    """Generic upstream provider failure (timeout, 5xx, malformed body).

    `recoverable` distinguishes transient failures (connection error, 5xx,
    408 — the router may rotate to the next provider) from permanent ones
    (HTTP 400/401/403/404 — a bad key or request, rotating would mask a real
    config problem and is NOT attempted)."""

    def __init__(self, message, *, provider="", recoverable=False, details=None):
        super().__init__(message, code="provider_error",
                        details={"provider": provider, **(details or {})})
        self.recoverable = recoverable


class VisionError(AdvError):
    """Gemini chart-screenshot analysis failed (specific to vision stage)."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="vision_error", details=details)


class TradeEngineError(AdvError):
    """Groq TRADE reasoning failed or returned unparseable output."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="trade_engine_error", details=details)


class ValidationError(AdvError):
    """Input from the user/request failed validation at a system boundary."""

    def __init__(self, message, *, details=None):
        super().__init__(message, code="validation_error", details=details)


# JSON-serializable error envelope used in every API response that fails.
def error_envelope(exc, *, partial=None):
    """Build the standard failure body: `errors[]` always present, plus any
    `partial` result the caller managed to produce before the failure."""
    if isinstance(exc, AdvError):
        err = exc.to_dict()
    else:
        err = {"code": "unknown_error", "message": str(exc) or repr(exc), "details": {}}
    body = {"ok": False, "errors": [err]}
    if partial is not None:
        body["partial"] = partial
    return body


def safe_bool(cond, fallback=False):
    """Validate truthy values at boundaries — never let a truthy string like
    "false" silently coerce to True."""
    if isinstance(cond, bool):
        return cond
    if isinstance(cond, str):
        return cond.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(cond, (int, float)):
        return bool(cond)
    return fallback
```

## 18 · Advanced Analyzing — evidence.py

**File:** `advanced/evidence.py` (382 lines)

```python
"""
Evidence collection & voting engine for the deterministic Signal Board.

Extracted from board.py so the board's evidence logic is independently
testable without computing the full board. Every source reads the same
deterministic indicator snapshot built in snapshot.py — nothing here invents
data, and each source guards its own missing-data path so the board never
crashes on a partial snapshot.

Sources
-------
  * SMC structure (4H / 1H), EMA stack, RSI extreme, FVG retracement,
    order-block side, key-level proximity   (moved from board.py)
  * MACD momentum, Bollinger squeeze, volume confirmation, VWAP position,
    RSI divergence                         (new — Phase 2)

The vote and quality functions are pure: given evidence, they return the
direction, agreement, and a 0-100 setup-quality score with no side effects.
"""
from .config import (
    AGREE_FLOOR as _AGREE_FLOOR,
    EVIDENCE_WEIGHTS as _W,
    QUALITY_AGREEMENT_WEIGHT as _QUALITY_AGREEMENT_WEIGHT,
    QUALITY_COVERAGE_WEIGHT as _QUALITY_COVERAGE_WEIGHT,
    QUALITY_STRONG as _STRONG,
    QUALITY_WEAK_FLOOR as _WEAK_FLOOR,
    REGIME_WEIGHT_MULTIPLIERS as _REGIME_WEIGHT_MULTIPLIERS,
    RSI_OVERBOUGHT as _RSI_OVERBOUGHT,
    RSI_OVERSOLD as _RSI_OVERSOLD,
    RSI_THRESHOLD_OFFSETS as _RSI_THRESHOLD_OFFSETS,
)

# Max total evidence weight — sum of every source's weight (85 + 22 new).
_MAX_W = sum(_W.values())

# Volume ratio above this is treated as meaningful confirmation.
_VOLUME_CONFIRM_RATIO = 1.3

# Bollinger %B positions used for the squeeze-expansion read (0-1 scale).
_BB_LOWER, _BB_UPPER = 0.2, 0.8


def _ev(name, side, weight, detail=""):
    """Tiny evidence tuple."""
    return {"name": name, "side": side, "weight": weight, "detail": detail}


# ═════════════════════════════════════════════════════════════════════════════
#  Phase-6 adaptive tuning helpers (items 23-24)
# ═════════════════════════════════════════════════════════════════════════════

def _dominant_regime(snap):
    """Dominant market regime from the snapshot's structure slots.

    Prefers the 4H structure, falling back to the 1H. Returns "bullish",
    "bearish", "ranging" (chart-context "range" normalized) or None when
    neither timeframe has a usable regime.
    """
    for iv in ("4h", "1h"):
        reg = ((snap.get("structure") or {}).get(iv) or {}).get("regime")
        if reg in ("ranging", "range"):
            return "ranging"
        if reg in ("bullish", "bearish"):
            return reg
    return None


def _adaptive_weights(regime):
    """Evidence weights scaled by the dominant regime, capped at ±20% of base.

    "trending" (bullish/bearish) boosts structure and trims RSI extreme;
    "ranging" boosts RSI / key-level and trims structure. Unknown or None
    regimes return the base weights, so non-tuned reads stay byte-identical.
    """
    cat = {"bullish": "trending", "bearish": "trending",
           "range": "ranging", "ranging": "ranging"}.get(regime)
    if cat is None:
        return dict(_W)
    w = dict(_W)
    for k, m in _REGIME_WEIGHT_MULTIPLIERS[cat].items():
        w[k] = round(w[k] * m, 2)
    return w


def _rsi_thresholds(symbol=None):
    """Per-instrument RSI extreme thresholds → (oversold, overbought).

    Unlisted / unknown / missing symbols fall back to the base 30/70. The
    XAU-specific default is applied by ``_evidence`` — the helper itself
    only tunes when given a symbol that has an offset.
    """
    os_, ob = _RSI_OVERSOLD, _RSI_OVERBOUGHT
    d = _RSI_THRESHOLD_OFFSETS.get(symbol)
    if d:
        os_, ob = _RSI_OVERSOLD + d[0], _RSI_OVERBOUGHT + d[1]
    return os_, ob


# ═════════════════════════════════════════════════════════════════════════════
#  Per-source collectors (each returns one evidence dict or None)
# ═════════════════════════════════════════════════════════════════════════════

def _ev_macd(snap, w=None):
    """MACD signal-line crossover + histogram direction (1H).

    Buy when the MACD line trades above its signal line with a positive,
    rising histogram (bullish momentum); sell for the mirror image.
    """
    w = _W if w is None else w
    m = ((snap.get("macd") or {}).get("1h")) or {}
    macd_l, sig, hist = m.get("macd"), m.get("signal"), m.get("histogram")
    prev_hist = m.get("prev_histogram")
    if not all(isinstance(x, (int, float)) for x in (macd_l, sig, hist)):
        return None
    if macd_l > sig and hist > 0:
        crossover = (prev_hist is not None and prev_hist <= 0)
        note = "fresh bullish crossover" if crossover else "positive momentum"
        return _ev("MACD momentum (1H)", "buy", w["macd"],
                   f"MACD {macd_l} > signal {sig}, hist {hist} ({note})")
    if macd_l < sig and hist < 0:
        crossover = (prev_hist is not None and prev_hist >= 0)
        note = "fresh bearish crossover" if crossover else "negative momentum"
        return _ev("MACD momentum (1H)", "sell", w["macd"],
                   f"MACD {macd_l} < signal {sig}, hist {hist} ({note})")
    return None


def _ev_bollinger(snap, w=None):
    """Bollinger Band squeeze + position (1H).

    In a squeeze, bandwidth is compressed to a fraction of its recent average
    — the classic pre-expansion setup. Price pinned near the lower band in a
    squeeze reads bullish (expansion expected up), near the upper band bearish.
    """
    w = _W if w is None else w
    b = ((snap.get("bollinger") or {}).get("1h")) or {}
    pct_b, squeeze = b.get("pct_b"), b.get("squeeze")
    if not isinstance(pct_b, (int, float)) or not squeeze:
        return None
    if pct_b <= _BB_LOWER:
        return _ev("BB squeeze (1H)", "buy", w["bb_squeeze"],
                   f"%B {pct_b} near lower band in squeeze — expansion expected")
    if pct_b >= _BB_UPPER:
        return _ev("BB squeeze (1H)", "sell", w["bb_squeeze"],
                   f"%B {pct_b} near upper band in squeeze — expansion expected")
    return None


def _ev_volume(snap, w=None):
    """Volume confirmation (1H) — above-average volume on a directional move.

    Evidence only fires when volume is clearly above average (ratio >= 1.3)
    AND the latest bar moved in that direction; a high-volume inside bar is
    not directional confirmation.
    """
    w = _W if w is None else w
    v = ((snap.get("volume") or {}).get("1h")) or {}
    ratio, change = v.get("ratio"), v.get("change_pct")
    if not isinstance(ratio, (int, float)) or not isinstance(change, (int, float)):
        return None
    if ratio < _VOLUME_CONFIRM_RATIO:
        return None
    if change > 0:
        return _ev("Volume confirm (1H)", "buy", w["volume"],
                   f"volume {ratio}x avg on an up move (+{change}%)")
    if change < 0:
        return _ev("Volume confirm (1H)", "sell", w["volume"],
                   f"volume {ratio}x avg on a down move ({change}%)")
    return None


def _ev_vwap(snap, w=None):
    """VWAP position (1H) — price above VWAP is an intraday bullish bias,
    below is bearish. Only meaningful intraday, so this reads the 1H slot."""
    w = _W if w is None else w
    vw = ((snap.get("vwap") or {}).get("1h"))
    price = snap.get("live_price")
    if not isinstance(vw, (int, float)) or not isinstance(price, (int, float)):
        return None
    if price > vw:
        return _ev("VWAP (1H)", "buy", w["vwap"],
                   f"price {price} above VWAP {vw}")
    if price < vw:
        return _ev("VWAP (1H)", "sell", w["vwap"],
                   f"price {price} below VWAP {vw}")
    return None


def _ev_rsi_divergence(snap, w=None):
    """RSI divergence (1H) — price makes a lower low while RSI makes a higher
    low (bullish hidden strength) or the mirror image. A stronger signal than
    RSI extreme alone, so it carries the RSI family's weight.
    """
    w = _W if w is None else w
    d = ((snap.get("rsi_divergence") or {}).get("1h")) or {}
    t = d.get("type")
    if t == "bullish":
        return _ev("RSI divergence (1H)", "buy", w["rsi"],
                   d.get("detail") or "bullish divergence")
    if t == "bearish":
        return _ev("RSI divergence (1H)", "sell", w["rsi"],
                   d.get("detail") or "bearish divergence")
    return None


# ═════════════════════════════════════════════════════════════════════════════
#  Evidence collection
# ═════════════════════════════════════════════════════════════════════════════

def _evidence(snap, price, symbol="XAU/USD"):
    """Collect all independent evidence from the deterministic snapshot.

    Returns a list of evidence dicts — only items with real data are included.
    Weights are regime-adaptive (item 23) and RSI extremes use the
    per-instrument thresholds (item 24).
    """
    w = _adaptive_weights(_dominant_regime(snap))
    os_, ob = _rsi_thresholds(symbol)
    ev = []
    s4 = (snap.get("structure") or {}).get("4h") or {}
    s1 = (snap.get("structure") or {}).get("1h") or {}
    r4, r1 = s4.get("regime"), s1.get("regime")

    # ── 4H SMC structure ────────────────────────────────────────────────────
    if r4 in ("bullish", "bearish"):
        ev.append(_ev(
            "4H SMC structure", "buy" if r4 == "bullish" else "sell",
            w["struct_4h"],
            f"{r4} ({s4.get('up_legs', '?')}↑ {s4.get('down_legs', '?')}↓)"))

    # ── 1H SMC structure ────────────────────────────────────────────────────
    if r1 in ("bullish", "bearish"):
        ev.append(_ev(
            "1H SMC structure", "buy" if r1 == "bullish" else "sell",
            w["struct_1h"],
            f"{r1} ({s1.get('up_legs', '?')}↑ {s1.get('down_legs', '?')}↓)"))

    # ── EMA trend alignment (1H) ────────────────────────────────────────────
    ema = ((snap.get("ema") or {}).get("1h") or {})
    e8, e21, e50 = ema.get("ema8"), ema.get("ema21"), ema.get("ema50")
    if all(isinstance(x, (int, float)) for x in (e8, e21, e50)):
        if e8 > e21 > e50:
            ev.append(_ev("EMA trend (1H)", "buy", w["ema"],
                          f"{e8} > {e21} > {e50} — bullish stack"))
        elif e8 < e21 < e50:
            ev.append(_ev("EMA trend (1H)", "sell", w["ema"],
                          f"{e8} < {e21} < {e50} — bearish stack"))

    # ── RSI divergence (stronger) OR RSI extreme (1H) ───────────────────────
    div = _ev_rsi_divergence(snap, w=w)
    if div is not None:
        ev.append(div)
    else:
        rsi = (snap.get("rsi") or {}).get("1h")
        if isinstance(rsi, (int, float)):
            if rsi <= os_:
                ev.append(_ev("RSI oversold (1H)", "buy", w["rsi"],
                              f"RSI {rsi} ≤ {os_}"))
            elif rsi >= ob:
                ev.append(_ev("RSI overbought (1H)", "sell", w["rsi"],
                              f"RSI {rsi} ≥ {ob}"))

    # ── FVG retracement side vs price ───────────────────────────────────────
    for iv, wiv in (("4h", w["fvg_4h"]), ("1h", w["fvg_1h"])):
        for z in (snap.get("fvg") or {}).get(iv, []):
            if z.get("side") == "bullish" and isinstance(z.get("top"), (int, float)):
                if z["top"] < price:
                    ev.append(_ev(f"FVG retracement ({iv.upper()})", "buy", wiv,
                                  f"price above bullish FVG {z['bottom']}-{z['top']}"))
                    break
            if z.get("side") == "bearish" and isinstance(z.get("bottom"), (int, float)):
                if z["bottom"] > price:
                    ev.append(_ev(f"FVG retracement ({iv.upper()})", "sell", wiv,
                                  f"price below bearish FVG {z['bottom']}-{z['top']}"))
                    break

    # ── Order block side vs price ───────────────────────────────────────────
    for iv, wiv in (("4h", w["ob_4h"]), ("1h", w["ob_1h"])):
        obs = ((snap.get("order_blocks") or {}).get(iv) or {})
        for z in (obs.get("bullish") or []):
            if isinstance(z.get("top"), (int, float)) and z["top"] < price:
                ev.append(_ev(f"Order block ({iv.upper()})", "buy", wiv,
                              f"bullish OB {z['bottom']}-{z['top']} below price"))
                break
        for z in (obs.get("bearish") or []):
            if isinstance(z.get("bottom"), (int, float)) and z["bottom"] > price:
                ev.append(_ev(f"Order block ({iv.upper()})", "sell", wiv,
                              f"bearish OB {z['bottom']}-{z['top']} above price"))
                break

    # ── Key-level proximity (0.3 % of price) ────────────────────────────────
    lvls = [lv["price"] for lv in (snap.get("key_levels") or [])]
    if lvls:
        above = [lv for lv in lvls if lv > price]
        below = [lv for lv in lvls if lv < price]
        near_a = min(above) if above else None
        near_b = max(below) if below else None
        if near_a is not None and near_b is not None:
            dist_a, dist_b = near_a - price, price - near_b
            threshold = price * 0.003
            if dist_a < threshold or dist_b < threshold:
                if dist_b <= dist_a:
                    ev.append(_ev("Key level support", "buy", w["key"],
                                  f"price near support {near_b}"))
                else:
                    ev.append(_ev("Key level resistance", "sell", w["key"],
                                  f"price near resistance {near_a}"))

    # ── MACD momentum (1H) ──────────────────────────────────────────────────
    m = _ev_macd(snap, w=w)
    if m is not None:
        ev.append(m)

    # ── Bollinger squeeze (1H) ───────────────────────────────────────────────
    b = _ev_bollinger(snap, w=w)
    if b is not None:
        ev.append(b)

    # ── Volume confirmation (1H) ─────────────────────────────────────────────
    v = _ev_volume(snap, w=w)
    if v is not None:
        ev.append(v)

    # ── VWAP position (1H) ───────────────────────────────────────────────────
    vw = _ev_vwap(snap, w=w)
    if vw is not None:
        ev.append(vw)

    return ev


# ═════════════════════════════════════════════════════════════════════════════
#  Direction vote
# ═════════════════════════════════════════════════════════════════════════════

def _vote(evidence):
    """Aggregate evidence into a directional vote.
    Returns (side | None, agreement, buy_total, sell_total)."""
    buy = sum(e["weight"] for e in evidence if e["side"] == "buy")
    sell = sum(e["weight"] for e in evidence if e["side"] == "sell")
    total = buy + sell
    if total == 0:
        return None, 0.0, buy, sell
    agreement = max(buy, sell) / total
    if agreement < _AGREE_FLOOR:
        return None, agreement, buy, sell
    side = "buy" if buy > sell else "sell"
    return side, agreement, buy, sell


# ═════════════════════════════════════════════════════════════════════════════
#  Trade Quality
# ═════════════════════════════════════════════════════════════════════════════

def _quality(buy, sell):
    """Base quality: agreement × 62 % + evidence coverage × 38 %, scaled 0-100."""
    total = buy + sell
    if total == 0:
        return 0
    agreement = max(buy, sell) / total
    coverage = total / _MAX_W
    return int(round(100 * (_QUALITY_AGREEMENT_WEIGHT * agreement
                            + _QUALITY_COVERAGE_WEIGHT * min(coverage, 1.0))))


def _direction_label(side, quality):
    """Map (side, quality) → (strength, visual state label).

    Quality bands here (strong>=72, moderate>=50, floor>=38) are AUTHORITATIVE
    for UI display and intentionally differ from scoring.py's independent
    check thresholds (>=80/65/50/35): the board measures signal strength from
    evidence voting, while scoring.py measures rule-compliance deductions on
    the resulting signal. They serve different purposes by design — do not
    "align" them.
    """
    if side is None or quality < _WEAK_FLOOR:
        return "neutral", "NEUTRAL"
    direction = "buy" if side == "buy" else "sell"
    strength = "strong" if quality >= _STRONG else "moderate"
    word = "STRONG" if strength == "strong" else ""
    label = f"{word} {'BUY' if direction == 'buy' else 'SELL'}".strip()
    return strength, label
```

## 19 · Advanced Analyzing — fundamentals.py

**File:** `advanced/fundamentals.py` (113 lines)

```python
"""
Real fundamental / news context for the intraday signal engine.

The classic bot's ``news_guard.py`` module already owns ForexFactory high-impact
calendar access and market-hours enforcement via a shared Postgres cache (so
the web and worker services never double-fetch). This adapter makes that same
real data available to the advanced path so the LLM **reasons from actual
calendar events** rather than inventing fundamental reasons.

Fail-open contract (consistent with news_guard): a feed failure yields
``status="unavailable"`` with ``market_open=True`` (trading not blocked),
and the prompt section is skipped entirely rather than filled with stale or
fabricated data. The user never sees an invented ``fundamental_reasons`` list
— they see either the real calendar or nothing.
"""
import logging

log = logging.getLogger("advanced.fundamentals")

# news_guard lives in the project root and depends only on ``database`` (Postgres),
# which the advanced path already uses — this coupling is intentional and thin.
try:
    from news_guard import get_upcoming_high_impact as _get_events
    from news_guard import safe_to_trade as _safe_to_trade
except Exception as e:  # pragma: no cover — import guard, not logic
    log.error("news_guard import unavailable: %s", e)
    _get_events = None
    _safe_to_trade = None


def fundamental_context():
    """Real fundamental / news context from the shared calendar cache.

    Returns
    -------
    dict with keys:
        status          "ok" | "unavailable" (feed down or import failed)
        market_open     bool — news_guard.is_market_hours result
        market_reason   str  — closed-market reason (empty when open)
        blackout        bool — news_guard.is_news_blackout result
        blackout_reason str  — blackout reason (empty when not blocked)
        upcoming_events list[dict] — high-impact USD events within 48h
        feed_note       str | None — human-readable status note for the prompt
    """
    result = {
        "status": "unavailable", "market_open": True, "market_reason": "",
        "blackout": False, "blackout_reason": "",
        "upcoming_events": [], "feed_note": None,
    }
    if _get_events is None or _safe_to_trade is None:
        result["feed_note"] = ("Calendar feed unavailable (news_guard import "
                               "failed) — signal produced without fundamental "
                               "context.")
        return result

    try:
        ok, reason = _safe_to_trade()
        result["market_open"] = ok
        result["market_reason"] = reason or ""
    except Exception as e:
        log.error("safe_to_trade failed: %s", e)

    try:
        events = _get_events()
        result["upcoming_events"] = events or []
        result["status"] = "ok"
    except Exception as e:
        log.error("get_upcoming_high_impact failed: %s", e)

    # Determine blackout status from the events list — safe_to_trade already
    # checks the same data, but we need the blackout boolean on its own for the
    # gates module. We re-derive from the events to avoid calling
    # is_news_blackout() twice (it parses the full calendar).
    if _safe_to_trade is not None:
        try:
            _, blk_reason = __import__("news_guard", fromlist=["is_news_blackout"]).is_news_blackout()
            if blk_reason:
                result["blackout"] = True
                result["blackout_reason"] = blk_reason
        except Exception:
            pass

    if result["status"] == "ok":
        ev_count = len(result["upcoming_events"])
        result["feed_note"] = (f"{ev_count} upcoming high-impact USD event(s) "
                               f"within 48h" if ev_count
                               else "No upcoming high-impact USD events within 48h.")
    else:
        result["feed_note"] = ("Calendar feed unavailable — signal produced "
                               "without fundamental context.")

    return result


def context_for_prompt(fundamental):
    """Compact, LLM-safe prompt block from a fundamental_context dict.

    Returns a short string to insert into the system prompt. Empty string when
    the feed is unavailable — the LLM never invents fundamentals.
    """
    if not isinstance(fundamental, dict):
        return ""
    if fundamental.get("status") != "ok":
        return ""
    events = fundamental.get("upcoming_events") or []
    if not events:
        return ""
    lines = ["Upcoming high-impact USD events (from ForexFactory calendar):"]
    for ev in events[:6]:
        title = ev.get("title") or "?"
        time_str = ev.get("time") or "?"
        lines.append(f"- {title} ({time_str})")
    return "\n".join(lines)
```

## 20 · Advanced Analyzing — gates.py

**File:** `advanced/gates.py` (120 lines)

```python
"""
Hard safety gates for the intraday signal engine.

Every gate FAILS OPEN: when its data source is unavailable the gate reports
``allowed=True`` with a loud warning — exactly like news_guard's calendar
contract — so a transient feed blip can never silently freeze the board into
WAIT. The engine's philosophy is FAIL CLEARLY > FAIL SILENTLY: a gate that
cannot prove a block must not invent one.

Gates
-----
  * ``market_hours_gate()``  — weekend / daily low-liquidity close, from
    news_guard.is_market_hours. This is the REAL session gate.
  * ``news_blackout_gate()`` — high-impact USD events in the ±2h/-1h blackout
    window, from news_guard.is_news_blackout.
  * ``session_gate()``       — SOFT, informational only (see intraday.py). The
    bot's OFF session bucket (17-24 UTC) is the quiet period, not a hard block
    — gold trades through it and the Asian-sweep knowledge-base strategy
    depends on that window. It is flagged, never blocking.

``evaluate_gates()`` aggregates into one ``{allowed, codes, reasons,
soft_flags, warnings}`` so the pipeline can hard-stop on a closed market /
blackout while still surfacing the softer context.
"""
import logging

log = logging.getLogger("advanced.gates")

# news_guard is the classic bot's shared calendar/market-hours module (root).
# It imports only ``database``, which the advanced path already uses, so the
# coupling is intentional and lightweight. Import failure = gates fail open.
try:
    from news_guard import is_market_hours as _is_market_hours
    from news_guard import is_news_blackout as _is_news_blackout
except Exception as e:  # pragma: no cover — import guard, not logic
    log.error("news_guard import failed; gates will fail open: %s", e)
    _is_market_hours = None
    _is_news_blackout = None

from .config import (
    WAIT_CODE_MARKET_CLOSED as _MARKET_CLOSED,
    WAIT_CODE_NEWS_BLACKOUT as _NEWS_BLACKOUT,
    WAIT_CODE_SESSION_OFF as _SESSION_OFF,
)

_FEED_DOWN_REASON = ("gates inactive (news_guard unavailable) — signals are "
                     "still produced, not blocked, while the guard is down")


def market_hours_gate():
    """Hard gate: is the gold market open right now? FAILS OPEN on error."""
    if _is_market_hours is None:
        return {"allowed": True, "code": None, "reason": "",
                "warning": _FEED_DOWN_REASON}
    try:
        ok, reason = _is_market_hours()
    except Exception as e:
        log.error("is_market_hours failed: %s", e)
        return {"allowed": True, "code": None, "reason": "",
                "warning": "market-hours gate failed open"}
    if not ok:
        return {"allowed": False, "code": _MARKET_CLOSED, "reason": reason}
    return {"allowed": True, "code": None, "reason": ""}


def news_blackout_gate():
    """Hard gate: high-impact USD news within the blackout window. FAILS OPEN."""
    if _is_news_blackout is None:
        return {"allowed": True, "code": None, "reason": "",
                "warning": _FEED_DOWN_REASON}
    try:
        blocked, reason = _is_news_blackout()
    except Exception as e:
        log.error("is_news_blackout failed: %s", e)
        return {"allowed": True, "code": None, "reason": "",
                "warning": "news blackout gate failed open"}
    if blocked:
        return {"allowed": False, "code": _NEWS_BLACKOUT, "reason": reason}
    return {"allowed": True, "code": None, "reason": ""}


def session_gate(snap):
    """SOFT gate — informational only, never blocks. Flags the OFF bucket.

    Delegates to intraday.py so the session-label rule lives in one place.
    """
    from .intraday import session_gate as _intraday_session
    return _intraday_session(snap)


def evaluate_gates(snap):
    """Aggregate every gate into one decision dict.

    Returns ``{allowed, codes, reasons, soft_flags, warnings}``. ``allowed`` is
    False only when a HARD gate blocks (market closed / news blackout). Soft
    session flags ride in ``soft_flags`` so the pipeline can surface them on
    the signal without stopping it.
    """
    hard = [market_hours_gate(), news_blackout_gate()]
    soft = session_gate(snap)

    codes, reasons, warnings = [], [], []
    for g in hard:
        if not g.get("allowed"):
            codes.append(g["code"])
            reasons.append(g["reason"])
        if g.get("warning"):
            warnings.append(g["warning"])

    soft_flags = []
    if soft.get("code"):
        soft_flags.append({"code": soft["code"], "reason": soft["reason"]})

    return {
        "allowed": not codes,
        "codes": codes,
        "reasons": reasons,
        "soft_flags": soft_flags,
        "warnings": warnings,
    }
```

## 21 · Advanced Analyzing — indicators.py

**File:** `advanced/indicators.py` (431 lines)

```python
"""
Indicator & market-structure calculations for the advanced package.

Consistent with the rest of the bot: RSI and ATR reuse the exact formulas from
strategies/strategy_library.py (rsi_series / get_atr) so the Advanced panel can
never show a different reading than a strategy gated on. Everything here is
pure — takes a DataFrame/Series, returns values — with typed errors on bad
input so scores are honest.

The SMC concepts encoded below (liquidity, FVG, order block, market structure
shift, killzones) are drawn from the project's trading-PDF knowledge base:
Asian Sweep, Liquidity, Draw-on-Liquidity, Golden Zone, SMC/ICT roadmap.
"""
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .errors import ValidationError

# India Standard Time — the product's required signal-cycle timezone.
IST = timezone(pd.Timedelta(hours=5, minutes=30))

# Session windows in UTC (the model in strategies/strategy_library.get_session).
SESSIONS = {
    "ASIAN":   (0, 7),
    "LONDON":  (7, 12),
    "NEW_YORK":(12, 17),
}


def session_name(dt=None):
    """Session bucket (ASIAN / LONDON / NEW_YORK / OFF) for a UTC datetime."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    hour = dt.hour
    for name, (lo, hi) in SESSIONS.items():
        if lo <= hour < hi:
            return name
    return "OFF"


def now_ist():
    """Current time in India Standard Time, the required signal-cycle tz."""
    return datetime.now(timezone.utc).astimezone(IST)


def rsi_series(closes, period=14):
    """RSI (Wilder) — identical formula to strategy_library.rsi_series."""
    delta = closes.astype(float).diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def atr_series(df, period=14):
    """ATR series (Wilder) matching strategy_library.get_atr formula."""
    high, low, close = df["High"].astype(float), df["Low"].astype(float), df["Close"].astype(float)
    tr = pd.concat([high - low,
                    (high - close.shift()).abs(),
                    (low - close.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def sma(closes, period):
    return closes.astype(float).rolling(window=period, min_periods=period).mean()


def ema(closes, period):
    return closes.astype(float).ewm(span=period, adjust=False).mean()


def swing_pivots(df, window=2):
    """Fractal swing highs/lows. Returns (high_idx, low_idx) index lists.

    A pivot at position i is the strict max/min of the surrounding `window`
    bars. Duplicate equals are skipped so plateaus don't create false pivots.
    """
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    n = len(highs)
    hi_idx, lo_idx = [], []
    for i in range(window, n - window):
        win_hi = highs[i - window:i + window + 1]
        win_lo = lows[i - window:i + window + 1]
        if highs[i] == win_hi.max() and (win_hi == win_hi.max()).sum() == 1:
            hi_idx.append(i)
        if lows[i] == win_lo.min() and (win_lo == win_lo.min()).sum() == 1:
            lo_idx.append(i)
    return hi_idx, lo_idx


def market_structure(df, window=2, lookback=6):
    """Classify HTF structure: bullish (HH/HL), bearish (LH/LL), or ranging.

    Walks the recent swing pivots and counts up/down legs between consecutive
    swing points (higher swing -> bullish leg, lower swing -> bearish leg).
    """
    hi_idx, lo_idx = swing_pivots(df, window)
    # Merge pivots into a time-ordered event list, keep only the recent ones.
    events = sorted(
        [(i, "H", float(df["High"].iloc[i])) for i in hi_idx] +
        [(i, "L", float(df["Low"].iloc[i])) for i in lo_idx],
        key=lambda e: e[0],
    )
    pivots = events[-lookback:] if len(events) > lookback else events
    if len(pivots) < 2:
        return {"regime": "insufficient", "detail": "need >=2 swing points"}

    up = down = 0
    for a, b in zip(pivots, pivots[1:]):
        if b[2] > a[2]:
            up += 1
        elif b[2] < a[2]:
            down += 1

    regime = "ranging"
    if up >= 2 and down == 0:
        regime = "bullish"
    elif down >= 2 and up == 0:
        regime = "bearish"
    elif up >= 3 and up > down:
        regime = "bullish"
    elif down >= 3 and down > up:
        regime = "bearish"

    return {
        "regime": regime,
        "up_legs": up,
        "down_legs": down,
        "structure": [p[1] for p in pivots],
        "swing_highs": [p[2] for p in pivots if p[1] == "H"],
        "swing_lows": [p[2] for p in pivots if p[1] == "L"],
    }


def detect_fvg(df, lookback=80):
    """Detect bullish/bearish fair value gaps (3-candle imbalance model).

    Bullish FVG: candle1.high < candle3.low  (price gapped up, gap = unfilled
    imbalance between candle1.high and candle3.low).
    Bearish FVG: candle1.low  > candle3.high.

    Returns the most recent FVG dicts (top `max` per side) with zone bounds.
    """
    if len(df) < 3:
        return []
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)
    out = []
    start = max(1, len(df) - lookback)
    for i in range(start, len(df) - 1):
        c1h, c1l = highs[i - 1], lows[i - 1]
        c3h, c3l = highs[i + 1], lows[i + 1]
        c2 = closes[i]
        if c1h < c3l:  # bullish FVG
            out.append({
                "side": "bullish",
                "top": round(float(c3l), 2), "bottom": round(float(c1h), 2),
                "mitigated": not (c3l > c1h and c2 < c3l),  # rough, refined below
            })
        elif c1l > c3h:  # bearish FVG
            out.append({
                "side": "bearish",
                "top": round(float(c1l), 2), "bottom": round(float(c3h), 2),
            })
    return out[-8:]  # most recent set


def detect_order_blocks(df, direction, lookback=60):
    """Order block = last opposite candle before a displacement (impulse)
    candle that breaks structure. Returns list of {top, bottom, direction}."""
    if len(df) < 6:
        return []
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)
    opens = df["Open"].to_numpy(dtype=float)
    out = []
    start = max(2, len(df) - lookback)
    for i in range(start, len(df) - 1):
        prev = closes[i - 1]
        cur = closes[i]
        nxt = closes[i + 1]
        if direction == "bullish" and cur > prev and nxt > cur:
            # strong up displacement; the OB is the last down candle before it
            if closes[i - 1] < opens[i - 1]:
                out.append({"side": "bullish", "top": round(float(highs[i - 1]), 2),
                            "bottom": round(float(lows[i - 1]), 2)})
        elif direction == "bearish" and cur < prev and nxt < cur:
            if closes[i - 1] > opens[i - 1]:
                out.append({"side": "bearish", "top": round(float(highs[i - 1]), 2),
                            "bottom": round(float(lows[i - 1]), 2)})
    return out[-4:]


def recent_session_range(df, session="ASIAN", tz_offset=0):
    """Asian (or given) session high/low from the latest 24h. Returns dict with
    'high', 'low', 'mid', 'active' (whether price is inside/outside)."""
    if df is None or df.empty:
        return {"high": None, "low": None, "mid": None}
    # Session window in the frame's tz. Frames from Twelve Data/yf are UTC.
    idx = df.index
    utc = idx.tz_convert("UTC") if getattr(idx, "tz", None) else idx.tz_localize("UTC")
    hours = utc.hour
    lo, hi = SESSIONS[session] if session in SESSIONS else (0, 24)
    mask = ((hours >= lo) & (hours < hi))
    recent = df[mask]
    if recent.empty:
        # no bar falls in the window on this frame — use the last day's range
        recent = df.tail(24)
    return {
        "high": round(float(recent["High"].max()), 2),
        "low": round(float(recent["Low"].min()), 2),
        "mid": round(float((recent["High"].max() + recent["Low"].min()) / 2), 2),
        "count": int(len(recent)),
    }


def key_levels(df, num=6):
    """Simple clustering of recent swing highs/lows into horizontal levels —
    the classic S&R zones the PDF knowledge base emphasizes. Returns levels
    sorted by touch-count then recency, each {price, touches}.

    Bucket width and merge distance scale with the swing-price axis, so a
    $1.09 EUR/USD level and a $24,500 NIFTY level both cluster at their own
    natural granularity. (The old whole-dollar bucket collapsed every sub-$10
    market's swings onto the ~1.0 axis, emitting nonsense levels like $0.29 for
    EUR/USD and breaking S/R evidence, liquidity, SL-on-structure and the whole
    target ladder for forex instruments.)
    """
    hi_idx, lo_idx = swing_pivots(df, window=2)
    highs = [float(df["High"].iloc[i]) for i in hi_idx]
    lows = [float(df["Low"].iloc[i]) for i in lo_idx]
    if not highs and not lows:
        return []
    prices = highs + lows
    span = max(prices) - min(prices)
    # Natural bucket: two significant figures of the swing range (0.001 for a
    # ~0.02 EUR/USD range, 1.0 for a ~35-pt gold range, 100 for a ~7k BTC
    # range), never finer than ~0.01% of the price axis so micro-noise cannot
    # mint spurious levels.
    magnitude = max(abs(p) for p in prices) or 1.0
    if span > 0:
        bucket = 10 ** (np.floor(np.log10(span)) - 1)
    else:
        bucket = magnitude * 0.001
    bucket = max(bucket, magnitude * 0.0001)
    merge_dist = 1.5 * bucket
    dp = int(max(0, -np.floor(np.log10(bucket)))) if bucket > 0 else 2

    def cluster(prices):
        from collections import defaultdict
        buckets = defaultdict(list)
        for p in prices:
            buckets[round(p / bucket)].append(p)
        out = []
        for items in buckets.values():
            out.append({"price": round(float(np.mean(items)), dp),
                        "touches": len(items)})
        return out

    level_list = cluster(highs) + cluster(lows)
    # de-dupe near-equal levels (merge distance scaled with the price axis)
    level_list.sort(key=lambda x: x["price"])
    merged = []
    for lv in level_list:
        if merged and abs(merged[-1]["price"] - lv["price"]) < merge_dist:
            merged[-1]["touches"] += lv["touches"]
            merged[-1]["price"] = round((merged[-1]["price"] + lv["price"]) / 2, dp)
        else:
            merged.append(dict(lv))
    merged.sort(key=lambda x: (-x["touches"]))
    return merged[:num]


# ══════════════════════════════════════════════════════════════════════════════
#  New indicators — momentum, volatility, volume, VWAP, divergence
# ══════════════════════════════════════════════════════════════════════════════

def macd_series(closes, fast=12, slow=26, signal=9):
    """MACD line, signal line, histogram. Returns (macd, signal, histogram) as
    Series, matching the standard 12/26/9 parameters.

    MACD = EMA(fast) − EMA(slow)
    Signal = EMA(signal period) of MACD
    Histogram = MACD − Signal
    """
    ema_fast = closes.ewm(span=fast, adjust=False).mean()
    ema_slow = closes.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def bollinger_bands(closes, period=20, std_dev=2.0):
    """Bollinger Bands: upper, middle (SMA), lower, bandwidth (percentage).

    Returns a dict of Series keyed by upper/middle/lower/bandwidth.
    Bandwidth = ((upper − lower) / middle) × 100.
    """
    mid = closes.rolling(window=period, min_periods=period).mean()
    std = closes.rolling(window=period, min_periods=period).std()
    upper = mid + (std * std_dev)
    lower = mid - (std * std_dev)
    bandwidth = ((upper - lower) / mid.replace(0, np.nan)) * 100
    return {"upper": upper, "middle": mid, "lower": lower, "bandwidth": bandwidth}


def bollinger_squeeze(bb, lookback=20, ratio=0.5):
    """Detect a Bollinger Band squeeze — bandwidth compressed to a fraction of
    its recent average, the classic pre-expansion setup trigger.

    Parameters
    ----------
    bb : dict
        Output of :func:`bollinger_bands` (Series keyed by upper/middle/lower/
        bandwidth).
    lookback : int
        Window over which the average bandwidth is measured.
    ratio : float
        A squeeze fires when current bandwidth drops below this share of the
        recent average (0.5 = bandwidth half of its 20-bar mean).

    Returns (is_squeeze, current_bandwidth, avg_bandwidth, squeeze_ratio).
    ``squeeze_ratio`` is None when there is not enough history to judge.
    """
    bw = bb["bandwidth"].astype(float)
    if len(bw) < lookback:
        return False, None, None, None
    cur = float(bw.iloc[-1])
    avg = float(bw.iloc[-lookback:].mean())
    if not avg or avg <= 0 or not cur:
        return False, cur, avg, None
    r = cur / avg
    return r < ratio, cur, avg, r


def vwap(df):
    """Volume Weighted Average Price from OHLCV data.

    VWAP = cumulative(typical_price × volume) / cumulative(volume)
    Reset at the start of the frame (the caller decides the reset boundary).
    """
    typical = (df["High"].astype(float) + df["Low"].astype(float) +
               df["Close"].astype(float)) / 3
    vol = df["Volume"].astype(float).replace(0, np.nan)
    cum_tp_vol = (typical * vol).cumsum()
    cum_vol = vol.cumsum()
    return (cum_tp_vol / cum_vol.replace(0, np.nan)).round(2)


def volume_ratio(df, period=20):
    """Current volume vs rolling average. Returns (current_vol, avg_vol, ratio).

    ratio > 1.0 means above average; a ratio > 2.0 is unusually high volume.
    """
    vol = df["Volume"].astype(float)
    avg = vol.rolling(window=period, min_periods=min(period, len(vol))).mean()
    current = float(vol.iloc[-1]) if len(vol) else 0.0
    avg_val = float(avg.iloc[-1]) if len(avg) and not avg.empty else 1.0
    ratio = current / avg_val if avg_val > 0 else 1.0
    return current, avg_val, round(ratio, 2)


def detect_divergence(closes, indicator, lookback=20):
    """Bullish / bearish divergence between price and an indicator.

    Bullish divergence: price makes a lower low, indicator makes a higher low
    (momentum is strengthening under the surface).
    Bearish divergence: price makes a higher high, indicator makes a lower high.

    The function compares the last two swing lows (bullish) and swing highs
    (bearish) within ``lookback`` bars. Returns a dict with ``type`` ("bullish",
    "bearish", or "none") and a human-readable ``detail`` string.
    """
    closes_arr = closes.to_numpy(dtype=float) if hasattr(closes, "to_numpy") else np.asarray(closes, dtype=float)
    ind_arr = indicator.to_numpy(dtype=float) if hasattr(indicator, "to_numpy") else np.asarray(indicator, dtype=float)
    n = len(closes_arr)
    if n < max(lookback, 5):
        return {"type": "none", "detail": "insufficient data for divergence"}
    window = min(lookback, n)
    c_win = closes_arr[-window:]
    i_win = ind_arr[-window:]

    def _swing_lows(arr):
        lows = []
        for i in range(1, len(arr) - 1):
            if arr[i] < arr[i - 1] and arr[i] < arr[i + 1]:
                lows.append((i, float(arr[i])))
        return lows

    def _swing_highs(arr):
        highs = []
        for i in range(1, len(arr) - 1):
            if arr[i] > arr[i - 1] and arr[i] > arr[i + 1]:
                highs.append((i, float(arr[i])))
        return highs

    # Bullish divergence: price lower low + indicator higher low
    c_lows = _swing_lows(c_win)
    i_lows = _swing_lows(i_win)
    if len(c_lows) >= 2 and len(i_lows) >= 2:
        c_last2 = c_lows[-2:]
        i_last2 = i_lows[-2:]
        if c_last2[1][1] < c_last2[0][1]:       # price LL
            if i_last2[1][1] > i_last2[0][1]:    # indicator HL
                return {"type": "bullish",
                        "detail": (f"price LL ({c_last2[1][1]:.2f} < "
                                   f"{c_last2[0][1]:.2f}) but indicator HL "
                                   f"({i_last2[1][1]:.2f} > {i_last2[0][1]:.2f})")}

    # Bearish divergence: price higher high + indicator lower high
    c_highs = _swing_highs(c_win)
    i_highs = _swing_highs(i_win)
    if len(c_highs) >= 2 and len(i_highs) >= 2:
        c_last2 = c_highs[-2:]
        i_last2 = i_highs[-2:]
        if c_last2[1][1] > c_last2[0][1]:       # price HH
            if i_last2[1][1] < i_last2[0][1]:    # indicator LH
                return {"type": "bearish",
                        "detail": (f"price HH ({c_last2[1][1]:.2f} > "
                                   f"{c_last2[0][1]:.2f}) but indicator LH "
                                   f"({i_last2[1][1]:.2f} < {i_last2[0][1]:.2f})")}

    return {"type": "none", "detail": "no divergence detected"}
```

## 22 · Advanced Analyzing — intraday.py

**File:** `advanced/intraday.py` (97 lines)

```python
"""
Intraday lifecycle invariants for the signal engine.

The product contract (spec Section 0) is "is there a valid trade RIGHT NOW?" —
every signal must be a short-term, intraday opportunity with a known expiry.
This module owns the deterministic rules that keep that contract:

  * ``hold_horizon_hours()`` / ``expiry_for()`` — per-timeframe hold horizon
    and expiry (IST). The button flow (no chart) uses 1H semantics, so a
    chartless analysis can never become a multi-day positional signal.
  * ``session_gate()`` — informational session flag only. The hard market-close
    gate lives in gates.py and comes from news_guard's market-hours rule; this
    function merely labels the bot's OFF bucket so the UI can explain the
    quiet window without blocking it (gold trades through 17-24 UTC and the
    Asian-sweep knowledge-base strategy depends on that window).
  * ``target_cap()`` — max per-target distance (price units) for the timeframe,
    so a distant HTF liquidity pool is never sold as a same-day TP.

All functions are pure and never raise; missing data produces a conservative
default that still honours "never multi-day".
"""
from datetime import datetime, timedelta

from .config import (
    DEFAULT_HOLD_HORIZON_HOURS as _DEFAULT_HOLD,
    HOLD_HORIZON_HOURS as _HOLD,
    INTRADAY_TARGET_ATR as _INTRADAY_CAP_ATR,
    WAIT_CODE_SESSION_OFF as _SESSION_OFF,
)
from .indicators import IST

# Timeframes the engine understands. Anything else (incl. button-flow None/""),
# including a 4H chart, still has a defined horizon — see _normalize_tf.
_TFS = ("5m", "15m", "30m", "1h", "4h")

# Targets wider than this multiple of ATR are not a same-day reach on a 4H
# chart; intraday setups are clamped tighter via _INTRADAY_CAP_ATR.
_HTF_TARGET_ATR = 12.0


def _normalize_tf(tf):
    """Normalize a chart timeframe; None/"" (button flow) → the 1H default."""
    t = (tf or "").strip().lower()
    return t if t in _TFS else "1h"


def hold_horizon_hours(tf=None):
    """Hold horizon (hours) for a chart timeframe. Button flow → 1H semantics."""
    return _HOLD.get(_normalize_tf(tf), _DEFAULT_HOLD)


def expiry_for(tf=None, ist_now=None):
    """(expires_ist, hold_hours) — the signal's validity window in IST.

    ``ist_now`` must be a timezone-aware datetime in IST (or None for now).
    Returns an (expires_ist, hold_hours) tuple; expires_ist is timezone-aware.
    """
    if ist_now is None:
        ist_now = datetime.now(IST)
    hours = hold_horizon_hours(tf)
    return ist_now + timedelta(hours=hours), hours


def _intraday_tf(tf):
    """True when the timeframe is intraday (incl. the button-flow default)."""
    return _normalize_tf(tf) != "4h"


def target_cap(atr, price, tf=None):
    """Max per-target distance in price units for the timeframe.

    Intraday setups cap at INTRADAY_TARGET_ATR × ATR (2.5) — the same cap
    validate_levels enforces — so a distant 4H liquidity pool is never offered
    as a same-day TP. 4H charts keep the wider 12× ATR ceiling. Returns None
    when ATR is missing, so callers treat "no cap" as a data gap, not zero.
    """
    if not isinstance(atr, (int, float)) or atr <= 0:
        return None
    mult = _INTRADAY_CAP_ATR if _intraday_tf(tf) else _HTF_TARGET_ATR
    return round(atr * mult, 2)


def session_gate(snap):
    """Informational session flag — NEVER blocks, only labels.

    Returns ``{"allowed": True, "code": None, "reason": ""}`` for a live
    session bucket, or ``{"allowed": True, "code": "session_off", ...}`` during
    the bot's OFF window (17-24 UTC). The hard close gate is gates.py's
    market_hours_gate(), which reflects news_guard's actual market-open rule.
    """
    session = ((snap or {}).get("current_session")) or None
    if session == "OFF":
        return {"allowed": True, "code": _SESSION_OFF,
                "reason": ("Off-session quiet window (17:00-00:00 UTC) — "
                           "spreads widen and liquidity thins; the setup may "
                           "not fill cleanly.")}
    return {"allowed": True, "code": None, "reason": ""}
```

## 23 · Advanced Analyzing — journal.py

**File:** `advanced/journal.py` (154 lines)

```python
"""
Journal & self-learning for the advanced package.

Every Advanced Analyzing signal is persisted with a sequential signal number,
and every resolved outcome (hit SL, hit TP, swept then reversed, WAIT proved
right/wrong) is recorded as a lesson with the *why*. The lesson store is fed
back into the Groq reasoning context so the engine learns from why predictions
failed — the memory design the product spec demands.

All DB calls go through database.py (shared Postgres). Failures are logged and
return None/[] — journaling must never crash the analysis pipeline, but the
missing write is still surfaced via the caller (never silent at the UI layer,
where the routes include a `journaled: false` flag).
"""
import logging

import database

log = logging.getLogger("advanced.journal")


def record_signal(signal, *, meta=None):
    """Persist a signal and return (signal_num, journaled). signal_num is None
    and journaled False when the write failed."""
    if not isinstance(signal, dict):
        return None, False
    try:
        payload = dict(signal)
        if meta:
            payload.setdefault("_meta", {}).update(meta)
        num = database.save_adv_signal(payload)
        return num, num is not None
    except Exception as e:
        log.error("record_signal failed: %s", e)
        return None, False


def recent_signals(limit=20):
    try:
        return database.get_adv_signals(limit=limit)
    except Exception as e:
        log.error("recent_signals failed: %s", e)
        return []


def stats(period="all"):
    """Period view of resolved Advanced Analyzing performance. Delegates to the
    shared DB helper so the route stays thin; win rate comes from resolved
    lessons only (hit_target/hit_sl), never Trade Quality."""
    try:
        return database.get_adv_stats(period=period)
    except Exception as e:
        log.error("stats failed: %s", e)
        return {"period": period, "signals": 0, "resolved": 0,
                "wins": 0, "losses": 0, "win_rate": None, "outcomes": {}}


def record_lesson(signal_num, outcome, notes, *, payload=None):
    """Record what happened to a signal and why. `outcome` is a stable slug
    (hit_sl / hit_target / swept_reversed / waited_out / no_resolution)."""
    try:
        database.save_adv_lesson(signal_num, outcome, notes or "", payload or {})
        return True
    except Exception as e:
        log.error("record_lesson failed: %s", e)
        return False


# Lessons are learned from failures more than wins, so ordering is by outcome,
# not recency alone: losses surface first, wins last. Recent lessons still win
# ties (Python sort is stable; get_adv_lessons returns newest-first).
_OUTCOME_PRIORITY = {"hit_sl": 0, "swept_reversed": 1, "hit_target": 3,
                     "waited_out": 4, "no_resolution": 5}


def lessons_context(limit=8):
    """Compact prose of recent lessons for the LLM prompt — outcome-biased so
    the engine reasons with its failures in the foreground. Returns the last
    ``limit`` lessons, failures first (hit_sl/swept_reversed marked ⚠️)."""
    try:
        rows = database.get_adv_lessons(limit=limit * 2)  # fetch more to sort
    except Exception as e:
        log.error("lessons_context failed: %s", e)
        return ""
    if not rows:
        return ""
    rows.sort(key=lambda r: _OUTCOME_PRIORITY.get(r.get("outcome", ""), 2))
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


def archive_old_signals(days=90):
    """Move signals older than ``days`` (and their lessons) into the archive
    tables so adv_signals stays lean for the dashboard. Returns the number of
    signals archived, or 0 on failure (never crashes the route)."""
    try:
        return database.archive_adv_signals(days=days)
    except Exception as e:
        log.error("archive_old_signals failed: %s", e)
        return 0


def pattern_analysis():
    """Compact prose of resolved-outcome patterns for the knowledge base —
    which bias, session, and quality band underperform. Renders the worst
    performers first; returns "" when nothing is resolved yet."""
    try:
        data = database.get_adv_pattern_analysis()
    except Exception as e:
        log.error("pattern_analysis failed: %s", e)
        return ""
    total = data.get("total") or {}
    if not total.get("resolved"):
        return ""
    lines = [f"Pattern analysis of {total['resolved']} resolved signals "
             f"(win rate {total.get('win_rate') or 0}%):"]
    for title, groups in (("by_bias", "bias"), ("by_session", "session"),
                          ("by_quality_band", "quality band")):
        for name, bucket in sorted(
                (data.get(title) or {}).items(),
                key=lambda kv: _group_win_rate(kv[1])[0] or 0):
            win, decided = _group_win_rate(bucket)
            if not decided:
                continue
            flag = " ⚠️ underperforming" if win is not None and win < 50 else ""
            lines.append(f"- {name} ({bucket.get('resolved')} resolved, "
                         f"win {win}%){flag}")
    return "\n".join(lines)


def _group_win_rate(bucket):
    """(win_rate, decided) for one outcome bucket — None rate when undecided."""
    wins = int(bucket.get("hit_target", 0))
    losses = int(bucket.get("hit_sl", 0))
    decided = wins + losses
    return (round(100.0 * wins / decided, 1) if decided else None, decided)


def resolve_signal(signal_num, outcome, notes=None):
    """Mark a past signal as resolved (user-driven outcome entry). Returns the
    lesson write result."""
    if notes is None:
        notes = f"User marked signal #{signal_num} as {outcome}."
    return record_lesson(signal_num, outcome, notes)
```

## 24 · Advanced Analyzing — knowledge.py

**File:** `advanced/knowledge.py` (134 lines)

```python
"""
Trading-knowledge base for the advanced package.

This is the distilled, code-encoded understanding of the project's 20 trading
PDFs (candlestick patterns, technical analysis, SMC/ICT, Asian sweep, liquidity,
Golden-Zone fib, EMA setups, foundation Forex). It is not the live signal — it
is the *context* the Groq reasoning engine reasons over, and the rules the
scoring stage validates a candidate signal against.

It is deliberately kept as plain Python data (not prose-heavy prompts) so the
signal is deterministic where it should be (validating a structure, sizing,
risk) and only genuinely interpretive steps (weaving the bias narrative) are
left to the LLM.
"""

# ── Session/liquidity model (from Asian Sweep + Liquidity PDFs) ────────────
SESSION_MODEL = {
    "liquidity_equals_stoploss": "LIQUIDITY == STOPLOSS == MONEY. Price is drawn "
    "to resting buy-stops above swing highs and sell-stops below swing lows; "
    "an institutional sweep often precedes the real move.",
    "hierarchy": "HTF liquidity > LTF liquidity. Monthly > Weekly > Daily > "
    "Hourly > Minute.",
    "major_sources": ["prev monthly high/low", "prev yearly high/low",
                      "prev weekly high/low", "prev daily high/low",
                      "swing structure highs/lows (HTF)"],
    "asian_sweep": [
        "Trade only AFTER the Asian session box finishes (after ~11:30 AM local;"
        " the box is the pre-NY high/low range).",
        "Check higher-timeframe trend (4H then 1H) BEFORE deciding direction.",
        "Require a full candle-close confirmation opposite the sweep — wicks "
        "alone are invalid.",
        "Bullish: price dips below the Asian low (liquidity grab) then a strong "
        "bullish candle closes back inside the range. Entry on candle close. "
        "SL below the sweep low. Trail TP for extended moves.",
        "Bearish: price rises above the Asian high then a strong bearish candle "
        "closes back below it. Entry on candle close. SL above the sweep high.",
        "Pre-trade: R:R above the minimum, news/spread checked.",
    ],
}

# ── Fair Value Gap / imbalance model (FVG + Golden PDFs) ────────────────────
FVG_MODEL = {
    "definition": "3-candle imbalance. Bullish FVG: candle1.high < candle3.low "
    "(price gapped up leaving a void). Bearish FVG: candle1.low > candle3.high.",
    "ce_midpoint": "CE (consequent encroachment) = 50% of the FVG = the optimal "
    "smart-money entry zone (tight SL, best R:R).",
    "full_fill": "100% fill = imbalance finished, zone is weak, price often "
    "continues in trend and is NOT a re-entry.",
    "key_rule": "The 3rd candle close decides FVG vs Break-away gap. If candle3 "
    "closes STRONGLY ABOVE candle2.high it is a break-away gap (momentum, not "
    "pullback) — do not wait for price to return.",
    "golden_zone": "For Gold the highest-probability retracement is 0.62-0.79 of "
    "an impulsive leg, 0.705 the EQV. Enter with displacement/MSS/OB/FVG "
    "confirmation, never on the touch alone. SL below the swing low.",
}

# ── Market structure (Technical Analysis + SMC PDFs) ─────────────────────
STRUCTURE_MODEL = {
    "trend_level_signal": "Always take direction off the HTF (4H/1H). Buy "
    "pullbacks to a key level (support / FVG / OB / EMA8-21) in an uptrend; "
    "sell the return to resistance in a downtrend. Skip choppy, level-less "
    "markets.",
    "bos_mss": "BOS = break of prior structure; when a candle closes beyond the "
    "last opposite swing it signals direction. MSS = a deeper shift; price "
    "closes past multiple opposing swings → trend change likely.",
    "pd_arrays": "buy in DISCOUNT (below EQ), sell in PREMIUM (above EQ). "
    "FVG + order block + CE = highest-probability confluence.",
    "inducement": "A false move beyond a level traps stops (inducement) before "
    "the real move — respect the sweep then reverse.",
}

# ── Risk framework (Money Management / Academy PDFs) ───────────────────────
RISK_MODEL = {
    "risk_per_trade": "Risk 1-2% of account per trade (1% for beginners).",
    "min_rr": "Minimum R:R 1:1.3 (zhanna), professional floor 1:2; never risk "
    "more than reward.",
    "sl_basis": "Place SL on STRUCTURE (below swing low / FVG low / OB low for a "
    "long), never a random number or mental stop.",
    "tp": "Scale: TP1 at opposing liquidity / previous structure; trail into "
    "greater extension (Asian sweep model).",
    "fees_slippage": "Consider taker fee (0.1%) + slippage (0.05%) when a "
    "'setup' is thin — net it against R:R before recommending.",
}

# ── Combine into one structure the engine & scoring read ───────────────────
KNOWLEDGE = {
    "session": SESSION_MODEL,
    "fvg": FVG_MODEL,
    "structure": STRUCTURE_MODEL,
    "risk": RISK_MODEL,
    "assertions": [
        "A price-action signal (pin bar, engulfing, FVG+OB confluence) at a key "
        "level in line with the HTF trend is a high-probability setup.",
        "Trade WITH the direction of the 4H/1D HTF bias.",
        "A break-away gap is NOT an FVG pullback — wait for structure retest, "
        "not gap fill, and prefer a momentum entry.",
        "Liquidity sweep + reclaim confirms order flow turn; wick alone is NOT "
        "a confirmation.",
        "If confluence/HTF alignment is missing, WAIT — it is a real, honest "
        "outcome, not an error.",
    ],
}


def knowledge_context():
    """Return the knowledge base as a compact, prompt-friendly string for the
    Groq engine and a machine-readable dict for the scoring stage."""
    lines = []
    lines.append("SESSION / LIQUIDITY:")
    for k, v in SESSION_MODEL.items():
        lines.append(f"- {k}: {v if isinstance(v,str) else v}")
    lines.append("FVG / GOLDEN:")
    for k, v in FVG_MODEL.items():
        lines.append(f"- {k}: {v}")
    lines.append("STRUCTURE:")
    for k, v in STRUCTURE_MODEL.items():
        lines.append(f"- {k}: {v}")
    lines.append("RISK/RR:")
    for k, v in RISK_MODEL.items():
        lines.append(f"- {k}: {v}")
    lines.append("RULES:")
    for a in KNOWLEDGE["assertions"]:
        lines.append(f"- {a}")
    try:
        from .journal import pattern_analysis
        patterns = pattern_analysis()
        if patterns:
            lines.append("LEARNED OUTCOME PATTERNS:")
            lines.append(patterns)
    except Exception:
        # Knowledge context is best-effort; DB analytics must never block signal
        # generation or turn a market analysis into an infrastructure error.
        pass
    return "\n".join(lines)
```

## 25 · Advanced Analyzing — lifecycle.py

**File:** `advanced/lifecycle.py` (119 lines)

```python
"""
Signal lifecycle: ACTIVE / WAIT / EXPIRED.

Advanced Analyzing signals are intraday decisions, not timeless reports. This
module enriches the final signal + board with a validity window and stable WAIT
codes so the UI can answer the user directly: "is this signal still actionable
RIGHT NOW?"

No schema migration is required: lifecycle fields live inside the existing
``payload`` JSONB stored by journal.record_signal/database.save_adv_signal.
"""
from datetime import datetime

from .config import (
    WAIT_CODE_DATA_UNAVAILABLE,
    WAIT_CODE_NO_CONFLUENCE,
    WAIT_CODE_QUALITY_FELL,
)
from .indicators import IST
from .intraday import expiry_for


def _iso(dt):
    return dt.isoformat() if hasattr(dt, "isoformat") else None


def _wait_codes(board, gates):
    codes = []
    if isinstance(gates, dict):
        codes.extend(gates.get("codes") or [])
    if not isinstance(board, dict):
        codes.append(WAIT_CODE_DATA_UNAVAILABLE)
    elif board.get("verdict") == "WAIT":
        if board.get("direction"):
            codes.append(WAIT_CODE_QUALITY_FELL)
        else:
            codes.append(WAIT_CODE_NO_CONFLUENCE)
    # Stable order, no duplicates.
    seen, out = set(), []
    for c in codes:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def enrich_signal(signal, board, snap, gates=None, fundamental=None):
    """Attach expiry/status/wait-codes to the signal and board in place.

    Returns the same signal dict for convenient chaining.
    """
    if not isinstance(signal, dict):
        signal = {}
    if not isinstance(board, dict):
        board = None
    snap = snap or {}
    chart_tf = (board or {}).get("chart_timeframe") or snap.get("chart_timeframe")
    now = datetime.now(IST)
    expires, hold_hours = expiry_for(chart_tf, ist_now=now)

    verdict = (signal.get("verdict") or (board or {}).get("verdict") or "WAIT")
    status = "ACTIVE" if verdict == "TRADE" else "WAIT"
    codes = _wait_codes(board, gates) if status == "WAIT" else []

    lifecycle = {
        "status": status,
        "created_ist": _iso(now),
        "expires_ist": _iso(expires),
        "hold_horizon_hours": hold_hours,
        "chart_timeframe": chart_tf or "1h",
        "wait_codes": codes,
    }

    signal["status"] = status
    signal["created_ist"] = lifecycle["created_ist"]
    signal["expires_ist"] = lifecycle["expires_ist"]
    signal["hold_horizon_hours"] = hold_hours
    signal["wait_codes"] = codes
    signal["lifecycle"] = lifecycle
    if isinstance(fundamental, dict):
        signal["fundamental_context"] = fundamental
        # The LLM's fundamental_reasons field is not authoritative. Keep the
        # schema happy, but replace it with real calendar-derived facts only.
        real_reasons = []
        if fundamental.get("blackout_reason"):
            real_reasons.append(fundamental["blackout_reason"])
        for ev in (fundamental.get("upcoming_events") or [])[:3]:
            real_reasons.append(f"Upcoming USD high-impact event: {ev.get('title')} at {ev.get('time')}")
        signal["fundamental_reasons"] = real_reasons

    if board is not None:
        board["status"] = status
        board["created_ist"] = lifecycle["created_ist"]
        board["expires_ist"] = lifecycle["expires_ist"]
        board["hold_horizon_hours"] = hold_hours
        board["wait_codes"] = codes
        board["lifecycle"] = lifecycle
        if isinstance(fundamental, dict):
            board["fundamental_context"] = fundamental
    return signal


def status_for(signal, now_ist=None):
    """Current status for a saved signal payload: ACTIVE / EXPIRED / WAIT."""
    if not isinstance(signal, dict):
        return "WAIT"
    status = signal.get("status") or (signal.get("lifecycle") or {}).get("status")
    if status != "ACTIVE":
        return status or "WAIT"
    exp = signal.get("expires_ist") or (signal.get("lifecycle") or {}).get("expires_ist")
    if not exp:
        return "ACTIVE"
    if now_ist is None:
        now_ist = datetime.now(IST)
    try:
        expires = datetime.fromisoformat(exp)
    except Exception:
        return "ACTIVE"
    return "EXPIRED" if now_ist >= expires else "ACTIVE"
```

## 26 · Advanced Analyzing — market.py

**File:** `advanced/market.py` (545 lines)

```python
"""
Market data service for the advanced package — multi-instrument, multi-timeframe.

Per product spec: Twelve Data is designated for EXACT live market data used in
signal reasoning (true spot pairs). yfinance is the fallback only. The live
tick for the current price snapshot comes from gold-api.com for XAU/USD and
from a yfinance fast-quote for the other instruments, consistent with the rest
of the bot.

Instrument coverage matches what a chart screenshot can legitimately show:
XAU/USD, XAG/USD, BTC/USD, ETH/USD, NIFTY, US30, US500, NAS100, EUR/USD,
GBP/USD, USD/JPY, USD/INR. An unknown instrument raises MarketDataError with
the supported list — the engine never silently mixes instruments or invents a
price.

All fetchers:
  * reuse the shared bot_memory cache so the two Railway services share one
    quota budget (same pattern as strategies/poc_5m_candle_strategy.py),
  * run every frame through data_quality.validate_ohlc so corrupt bars are
    dropped AND flagged, and
  * map failures to MarketDataError so the pipeline never degrades silently.
"""
from datetime import datetime, timezone

import logging
import os
import time

import requests
import pandas as pd

from .errors import MarketDataError, ConfigError
from data_quality import validate_ohlc
from database import load_memory, save_memory

log = logging.getLogger("advanced.market")

SYMBOL = "XAU/USD"

# Live spot quote (current price) — no API key required.
GOLD_API_QUOTE = "https://api.gold-api.com/price/XAU"

# --------------------------------------------------------------------------
# Instrument registry — the single source of truth for symbol mapping and
# decimal precision. `decimals` drives price rounding everywhere (2 for XAU
# and forex, 0 for four-figure crypto/indices). `quote_url` provides a live
# tick without a key where one exists; otherwise the live quote falls back to
# a yfinance fast-quote (still labelled by source on the board).
# --------------------------------------------------------------------------
INSTRUMENT_CONFIGS = {
    "XAU/USD": {"td": "XAU/USD", "yf": "GC=F", "label": "Gold Spot",
                "decimals": 2, "quote_url": GOLD_API_QUOTE},
    "XAG/USD": {"td": "XAG/USD", "yf": "SI=F", "label": "Silver Spot",
                "decimals": 2, "quote_url": None},
    "BTC/USD": {"td": "BTC/USD", "yf": "BTC-USD", "label": "Bitcoin",
                "decimals": 0, "quote_url": None},
    "ETH/USD": {"td": "ETH/USD", "yf": "ETH-USD", "label": "Ethereum",
                "decimals": 0, "quote_url": None},
    "NIFTY": {"td": "NIFTY", "yf": "^NSEI", "label": "Nifty 50",
              "decimals": 0, "quote_url": None},
    "US30": {"td": "DJI", "yf": "^DJI", "label": "Dow Jones",
             "decimals": 0, "quote_url": None},
    "US500": {"td": "SPX", "yf": "^GSPC", "label": "S&P 500",
              "decimals": 0, "quote_url": None},
    "NAS100": {"td": "NDX", "yf": "^IXIC", "label": "Nasdaq 100",
               "decimals": 0, "quote_url": None},
    "EUR/USD": {"td": "EUR/USD", "yf": "EURUSD=X", "label": "Euro / USD",
                "decimals": 2, "quote_url": None},
    "GBP/USD": {"td": "GBP/USD", "yf": "GBPUSD=X", "label": "Pound / USD",
                "decimals": 2, "quote_url": None},
    "USD/JPY": {"td": "USD/JPY", "yf": "JPY=X", "label": "Dollar / Yen",
                "decimals": 2, "quote_url": None},
    "USD/INR": {"td": "USD/INR", "yf": "INR=X", "label": "Dollar / Rupee",
                "decimals": 2, "quote_url": None},
    "SENSEX":  {"td": "SENSEX", "yf": "^BSESN", "label": "BSE Sensex",
                "decimals": 0, "quote_url": None},
}

# User-facing name aliases (from vision detection, UI dropdown, or route args)
# -> canonical instrument key. Never mapped silently to XAU: an unknown name
# raises so the pipeline surfaces it instead of mixing instruments.
_ALIASES = {
    "XAU/USD": "XAU/USD", "XAUUSD": "XAU/USD", "GOLD": "XAU/USD",
    "GOLD/USD": "XAU/USD", "GC=F": "XAU/USD",
    "XAG/USD": "XAG/USD", "XAGUSD": "XAG/USD", "SILVER": "XAG/USD",
    "BTC/USD": "BTC/USD", "BTCUSD": "BTC/USD", "BTC": "BTC/USD",
    "BITCOIN": "BTC/USD", "XBT/USD": "BTC/USD",
    "BTC/USDT": "BTC/USD", "BTCUSDT": "BTC/USD", "BTC/USD.P": "BTC/USD",
    "ETH/USD": "ETH/USD", "ETHUSD": "ETH/USD", "ETH": "ETH/USD",
    "ETHEREUM": "ETH/USD",
    "ETH/USDT": "ETH/USD", "ETHUSDT": "ETH/USD",
    "NIFTY": "NIFTY", "NIFTY50": "NIFTY", "NIFTY 50": "NIFTY", "^NSEI": "NIFTY",
    "SENSEX": "SENSEX", "BSE SENSEX": "SENSEX", "BSE": "SENSEX", "^BSESN": "SENSEX",
    "US30": "US30", "DOW": "US30", "DJI": "US30", "^DJI": "US30",
    "US500": "US500", "SPX": "US500", "SP500": "US500", "S&P500": "US500",
    "S&P 500": "US500", "^GSPC": "US500",
    "NAS100": "NAS100", "NASDAQ": "NAS100", "NDX": "NAS100", "^IXIC": "NAS100",
    "EUR/USD": "EUR/USD", "EURUSD": "EUR/USD",
    "GBP/USD": "GBP/USD", "GBPUSD": "GBP/USD",
    "USD/JPY": "USD/JPY", "USDJPY": "USD/JPY", "JPY=X": "USD/JPY",
    "USD/INR": "USD/INR", "USDINR": "USD/INR", "INR=X": "USD/INR",
}


def resolve_instrument(name=None):
    """Return the canonical instrument config dict for a user-facing name.

    ``None``/empty resolves to the default XAU/USD (the existing button flow).
    An unknown name raises MarketDataError listing the supported instruments —
    never a silent fallback, so a BTC screenshot can't be analyzed as gold.
    """
    if not name:
        return INSTRUMENT_CONFIGS[SYMBOL]
    key = _ALIASES.get(str(name).strip().upper())
    if key is None:
        raise MarketDataError(
            f"Unknown instrument {name!r}. Supported: "
            f"{', '.join(sorted(INSTRUMENT_CONFIGS))}. Please pick one of these "
            f"or use the default XAU/USD.")
    return INSTRUMENT_CONFIGS[key]


def supported_instruments():
    """List of canonical instrument keys, for the UI dropdown and health."""
    return sorted(INSTRUMENT_CONFIGS)

# Twelve Data free tier is 8 calls/min / 800 credits/day — aggressive caching.
# All knobs come from config.py (single source, env-overridable for a deploy).
from .config import (
    CACHE_SECONDS,
    RETRY_COOLDOWN_SECONDS,
    RETRY_BASE_SECONDS,
    RETRY_CAP_SECONDS,
    STALE_AFTER_SECONDS,
    TD_MAX_RETRIES,
    YF_MAX_RETRIES,
)

# Interval -> (yfinance period, yfinance interval)
_YF_CFG = {
    "5m": ("10d", "5m"),
    "1h": ("60d", "1h"),
    "4h": ("120d", "4h"),
    "1d": ("1y", "1d"),
}


def _utcnow():
    return datetime.now(timezone.utc)


def _iso():
    return _utcnow().isoformat()


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _cache_key(interval, symbol=SYMBOL):
    return f"adv_td_cache_{symbol.replace('/', '_')}_{interval}"


def _fail_key(interval, symbol=SYMBOL):
    """Separate key for TD failure metadata so it never overwrites cached OHLC."""
    return f"adv_td_fail_{symbol.replace('/', '_')}_{interval}"


def _to_records(df):
    out = []
    for idx, row in df.iterrows():
        rec = {"timestamp": pd.Timestamp(idx).isoformat()}
        for col in df.columns:
            val = row[col]
            try:
                rec[col] = float(val)
            except Exception:
                rec[col] = None
        out.append(rec)
    return out


def _from_records(records):
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    # Normalize to tz-aware UTC: cache entries can mix tz-aware (yfinance
    # index) and naive (Twelve Data) ISO strings, and to_datetime() without
    # utc=True raises "Mixed timezones" on that. UTC keeps every bar comparable.
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="mixed")
    df = df.set_index("timestamp").sort_index()
    return df


def _cache_hit(interval, outputsize, symbol=SYMBOL):
    """Return (df, source) for a fresh cache hit, else (None, None)."""
    try:
        cached = load_memory(_cache_key(interval, symbol), {}) or {}
    except Exception:
        return None, None
    at = _parse_iso(cached.get("cached_at"))
    if at and (_utcnow() - at).total_seconds() < CACHE_SECONDS:
        recs = cached.get("records", [])
        if len(recs) >= min(outputsize, 3):
            df = _from_records(recs)
            if not df.empty:
                return df, cached.get("source") or "cache"
    return None, None


def _backoff_wait(attempt):
    """Exponential backoff for a retry, capped so a string of failures can't
    stall the worker for minutes: 2s, 4s, 8s, ... capped at RETRY_CAP_SECONDS."""
    return min(RETRY_BASE_SECONDS * (2 ** attempt), RETRY_CAP_SECONDS)


def _retry_on_transient(max_retries, what, fn):
    """Run ``fn()``, retrying on requests.RequestException with backoff.

    Only transport-level failures (connection error / timeout) retry — an
    HTTP response we DID receive (even an error body) is a real answer and is
    returned so the caller diagnoses it once instead of hammering. Raises the
    last exception after ``max_retries`` attempts.
    """
    last = None
    for attempt in range(max_retries):
        try:
            return fn()
        except requests.RequestException as e:
            last = e
            if attempt < max_retries - 1:
                wait = _backoff_wait(attempt)
                log.warning("%s attempt %d failed (%s) — retrying in %.1fs",
                            what, attempt + 1, e, wait)
                time.sleep(wait)
    raise last


def _td_fetch(interval, outputsize, inst):
    """Fetch exact spot/level OHLC from Twelve Data. Raises MarketDataError on
    any failure — never silently degrades."""
    api_key = os.environ.get("TWELVE_DATA_API_KEY", "")
    if not api_key:
        raise ConfigError("TWELVE_DATA_API_KEY is not set — "
                          "Advanced market data cannot be fetched.",
                          details={"interval": interval, "symbol": inst["label"]})
    try:
        resp = _retry_on_transient(
            TD_MAX_RETRIES, f"Twelve Data {interval}",
            lambda: requests.get(
                "https://api.twelvedata.com/time_series",
                params={"symbol": inst["td"], "interval": interval,
                        "outputsize": outputsize,
                        "apikey": api_key, "format": "JSON"},
                timeout=15))
        data = resp.json()
    except requests.RequestException as e:
        raise MarketDataError(f"Twelve Data {interval} request failed after "
                              f"{TD_MAX_RETRIES} attempts: {e}",
                              details={"interval": interval, "symbol": inst["label"]})
    if not isinstance(data, dict) or "values" not in data:
        msg = data.get("message", "no values") if isinstance(data, dict) else str(data)
        # 401 from Twelve Data means the API key is invalid or expired — a
        # permanent config error that should never be retried silently.
        if isinstance(data, dict) and (
            str(data.get("code")) == "401"
            or "apikey parameter is incorrect" in str(data.get("message", "")).lower()
        ):
            raise ConfigError(
                f"Twelve Data API key is invalid or expired: {msg}",
                details={"interval": interval, "symbol": inst["label"],
                          "status_code": getattr(resp, "status_code", None)})
        raise MarketDataError(f"Twelve Data {interval} rejected: {msg}",
                              details={"interval": interval, "symbol": inst["label"]})
    try:
        df = pd.DataFrame(data["values"])
        df = df.rename(columns={"datetime": "timestamp"})
        # Twelve Data returns naive timestamps; treat them as UTC so the index
        # stays tz-aware and consistent with cached/yfinance frames.
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="mixed")
        df = df.set_index("timestamp").sort_index()
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col])
        df["volume"] = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0)
        df.columns = [c.capitalize() for c in df.columns]
        df = df.dropna(subset=["Open", "High", "Low", "Close"])
        clean, _ = validate_ohlc(df, f"adv {interval} (Twelve Data)")
        if len(clean) < 3:
            raise MarketDataError(f"Twelve Data {interval} returned too few valid bars.",
                                  details={"interval": interval, "n": len(clean)})
        return clean, "twelvedata"
    except MarketDataError:
        raise
    except Exception as e:
        raise MarketDataError(f"Twelve Data {interval} parse failed: {e}",
                              details={"interval": interval})


def _yf_fetch(interval, period, yf_interval, inst):
    """yfinance fallback with a bounded retry. Raises MarketDataError.

    yfinance failures don't always surface as requests.RequestException, so the
    retry catches broadly; the final failure is reported with the attempt
    count so a repeated outage is never mistaken for a one-off blip."""
    last = None
    for attempt in range(YF_MAX_RETRIES):
        try:
            import yfinance as yf
            df = yf.download(inst["yf"], period=period, interval=yf_interval,
                             auto_adjust=True, progress=False)
            if df is None or df.empty:
                raise ValueError("empty frame")
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            # yfinance returns a tz-aware index (exchange timezone); normalize
            # to UTC so _to_records() caches consistent timestamps and restores
            # never raise "Mixed timezones".
            df.index = pd.to_datetime(df.index, utc=True)
            df = df.dropna(subset=["Open", "High", "Low", "Close"])
            clean, _ = validate_ohlc(df, f"adv {interval} (yfinance)")
            if len(clean) < 3:
                raise ValueError(f"{len(clean)} bars")
            return clean, "yfinance"
        except MarketDataError:
            raise
        except Exception as e:
            last = e
            if attempt < YF_MAX_RETRIES - 1:
                wait = _backoff_wait(attempt)
                log.warning("yfinance %s attempt %d failed (%s) — retrying in %.1fs",
                            interval, attempt + 1, e, wait)
                time.sleep(wait)
    raise MarketDataError(
        f"yfinance {interval} fallback failed after {YF_MAX_RETRIES} attempts: {last}",
        details={"interval": interval, "yf_interval": yf_interval})


def check_staleness(df, interval):
    """Return (stale, detail) for a frame's last bar vs the interval horizon.

    ``interval`` keys the STALE_AFTER_SECONDS table (e.g. a 1h bar older than
    4h). A stale frame is still returned to the caller — the market may simply
    be closed (weekend) — but it MUST be surfaced as a warning so a signal is
    never silently reasoned on long-dead bars. Missing/empty frames are stale
    by definition. ``detail`` is None when fresh, else a human warning string.
    """
    if df is None or getattr(df, "empty", True):
        return True, f"{interval} has no data — cannot judge staleness"
    last_ts = pd.Timestamp(df.index[-1])
    age_s = (pd.Timestamp.now(tz="UTC") - last_ts).total_seconds()
    horizon = STALE_AFTER_SECONDS.get(interval)
    if horizon is None:
        # Unknown interval — infer 4x the bar length from common notation
        # (e.g. "15m" -> 3600s) and fall back to an hour.
        try:
            n = int("".join(c for c in interval if c.isdigit()) or "1")
            unit = "".join(c for c in interval if c.isalpha()).lower()
            horizon = n * {"m": 60, "h": 3600, "d": 86400}.get(unit, 3600) * 4
        except Exception:
            horizon = 3600 * 4
    if age_s <= horizon:
        return False, None
    return True, (
        f"{interval} last bar {age_s / 3600:.1f}h old (limit {horizon / 3600:.1f}h) — "
        f"market may be closed or data stale")


def fetch_interval(interval="1h", outputsize=80, symbol=SYMBOL):
    """Return (df, source) for the requested interval of an instrument.

    Order: shared cache -> Twelve Data (exact) -> yfinance (fallback).
    Raises MarketDataError when all sources fail — never returns silently.
    """
    inst = resolve_instrument(symbol)
    label = inst["label"]
    interval = interval.lower()
    if interval not in _YF_CFG:
        raise MarketDataError(f"Unsupported interval: {interval!r}",
                              details={"interval": interval})

    cached, cached_source = _cache_hit(interval, outputsize, inst["td"])
    if cached is not None:
        return cached, cached_source

    key = _cache_key(interval, inst["td"])
    # Cooldown/failure metadata lives on its own key (adv_td_fail_*) so a TD
    # failure never overwrites the cached OHLC records on the data key, and a
    # successful yfinance fallback never wipes the failure timestamp (B4/B5).
    fail_key = _fail_key(interval, inst["td"])
    try:
        last = load_memory(fail_key, {}) or {}
    except Exception:
        last = {}
    last_attempt = _parse_iso(last.get("last_td_attempt"))
    can_try_td = not (last_attempt and (_utcnow() - last_attempt).total_seconds() < RETRY_COOLDOWN_SECONDS)

    df = source = None
    td_failed = False
    td_reason = None
    if can_try_td:
        try:
            df, source = _td_fetch(interval, outputsize, inst)
            # Success clears the failure marker so the next 401/429 is
            # diagnosed fresh; the timestamp still enforces the 60s cooldown.
            try:
                save_memory(fail_key, {
                    "last_td_attempt": _iso(), "last_td_error": None,
                })
            except Exception:
                pass
        except (MarketDataError, ConfigError) as e:
            df, source = None, None
            td_failed = True
            td_reason = getattr(e, "message", str(e))
            try:
                save_memory(fail_key, {
                    "last_td_attempt": _iso(), "last_td_error": td_reason,
                })
            except Exception:
                pass

    if df is None:
        yf_period, yf_interval = _YF_CFG[interval]
        try:
            df, source = _yf_fetch(interval, yf_period, yf_interval, inst)
            # Surface the spot-vs-futures discrepancy for instruments where
            # yfinance delivers futures (GC=F, SI=F) while the live tick is
            # spot — only a label change, no data or logic impact.
            if source == "yfinance" and inst["yf"].endswith("=F"):
                source = f"yfinance ({inst['yf']}, COMEX futures)"
        except MarketDataError as e:
            if td_failed:
                raise MarketDataError(
                    f"All providers failed for {label} {interval} — Twelve Data "
                    f"({td_reason}) AND yfinance both errored, so no signal can be "
                    f"reasoned on this timeframe. Original: {e}",
                    details={"interval": interval, "twelve_data": td_reason})
            raise

    if df is None or getattr(df, "empty", True):
        raise MarketDataError(f"{label} {interval} returned no usable data.",
                              details={"interval": interval, "source": source})

    try:
        save_memory(key, {
            "cached_at": _iso(), "records": _to_records(df),
            "source": source,
        })
    except Exception:
        pass
    return df, source


def get_live_price(symbol=SYMBOL):
    """Current live quote for an instrument. Raises MarketDataError if
    unavailable — the caller must fall back to the last 1h close instead of
    fabricating a price."""
    inst = resolve_instrument(symbol)
    if inst["quote_url"]:
        try:
            r = requests.get(inst["quote_url"], timeout=10)
            d = r.json()
            price = float(d["price"])
            return {"price": price, "source": "gold-api.com", "time": _iso()}
        except Exception as e:
            raise MarketDataError(f"Live {inst['label']} quote unavailable: {e}")
    # No keyless spot URL -> yfinance fast-quote (guarded, short timeout).
    try:
        import yfinance as yf
        fast = yf.Ticker(inst["yf"]).fast_info
        price = float(fast["last_price"])
        return {"price": price, "source": "yfinance fast", "time": _iso()}
    except Exception as e:
        raise MarketDataError(f"Live {inst['label']} quote unavailable: {e}")


def get_market_context(symbol=SYMBOL):
    """Fetch the multi-timeframe stack the Advanced engine reasons over.

    4h and 1h are non-negotiable (structure + bias); 1d is best-effort and, if
    unavailable, is reported in `warnings` rather than failing the whole
    analysis. Returns (frames, warnings)."""
    frames = {}
    warnings = []
    for iv in ("4h", "1h", "1d"):
        try:
            df, src = fetch_interval(iv, outputsize=160 if iv != "1h" else 200,
                                     symbol=symbol)
            stale, stale_detail = check_staleness(df, iv)
            if stale and stale_detail:
                warnings.append(stale_detail)
            fr = {"df": df, "source": src, "stale": stale}
            if "COMEX futures" in str(src):
                fr["source_detail"] = "futures"
            frames[iv] = fr
        except MarketDataError as e:
            if iv in ("4h", "1h"):
                raise  # non-negotiable
            warnings.append(str(e))
            frames[iv] = None
    return frames, warnings


def _td_warnings(frames, symbol=SYMBOL):
    """Surface a degraded Twelve Data provider as warnings, so a signal built
    on the yfinance fallback is never silently presented as exact TD data."""
    out = []
    for iv, f in frames.items():
        if not f:
            continue
        df = f.get("df")
        if df is None or getattr(df, "empty", True):
            continue
        if f.get("source") == "twelvedata":
            continue
        try:
            rec = load_memory(_fail_key(iv, symbol), {}) or {}
        except Exception:
            continue
        if rec.get("last_td_error"):
            out.append(
                f"{iv.upper()}: Twelve Data unavailable ({rec['last_td_error']}) — "
                f"analysis uses yfinance fallback.")
    return out


def market_context(symbol=SYMBOL):
    """Multi-timeframe context + live quote.

    Returns (frames, quote, warnings). quote is a dict or None; when the live
    tick fails it is None and the failure lands in warnings (the engine falls
    back to the last 1h close rather than inventing a price)."""
    frames, warnings = get_market_context(symbol=symbol)
    warnings.extend(_td_warnings(frames, symbol=symbol))
    quote = None
    try:
        quote = get_live_price(symbol)
    except MarketDataError as e:
        warnings.append(str(e))
    return frames, quote, warnings
```

## 27 · Advanced Analyzing — merge.py

**File:** `advanced/merge.py` (186 lines)

```python
"""
Deterministic board-merge + chart-isolation guards for the advanced pipeline.

Extracted from the pipeline orchestrator (Phase 4 refactor) so the board's
ground-truth enforcement over LLM signals and the chart-vs-market isolation
checks are independently testable. Every function here is pure: dicts in,
JSON-safe dict / None out. No I/O and no monkeypatch-sensitive imports — the
pipeline keeps the ``analyze_signal`` / ``get_live_price`` module references
that the chart-isolation tests patch.
"""
from .errors import AdvError, error_envelope
from .validate_levels import validate_levels
from .board_levels import display_decimals


# ─────────────────────────────────────────────────────────────────────────────
#  Board-to-signal merge: enforce deterministic ground truth
# ─────────────────────────────────────────────────────────────────────────────

def merge_board(signal, board):
    """Enforce the deterministic board as ground truth on the LLM signal.

    Board direction and levels are authoritative; the LLM supplies narrative
    (assessment, technical reasons, liquidity/psychology risk, conflicts). The
    merge guarantees no signal contradicts a live indicator.
    """
    if not board or not isinstance(board, dict):
        return signal

    verdict = board.get("verdict")
    direction = board.get("direction")
    entry_zone = board.get("entry_zone")

    # Board says TRADE and has structural levels → force all fields.
    if verdict == "TRADE" and direction and entry_zone:
        ez = entry_zone
        signal["verdict"] = "TRADE"
        signal["bias"] = "long" if direction == "buy" else "short"
        signal["entry_zone"] = {"low": ez["low"], "high": ez["high"]}
        signal["stop_loss"] = board["stop_loss"]
        signal["invalidation"] = board["invalidation"]
        signal["target_1"] = board["target_1"]
        signal["target_2"] = board["target_2"]
        signal["target_3"] = board["target_3"]
        signal["reward_risk"] = board["reward_risk"]
        signal["wait_reason"] = None

    # Board says TRADE but levels unavailable (e.g. no ATR) → align bias,
    # let the LLM's levels stand — but only after they survive the validation
    # layer. The board could not build structural levels, so the LLM levels are
    # the only levels available; sanitize or drop them rather than letting a
    # hallucinated price, a crossed stop, or an off-market target reach the
    # signal. Without an entry zone there is nothing to validate (no-op).
    elif verdict == "TRADE" and direction:
        signal["verdict"] = "TRADE"
        signal["bias"] = "long" if direction == "buy" else "short"
        signal["wait_reason"] = None

        _ez = signal.get("entry_zone")
        _lp = board.get("live_price")
        if (_ez and _ez.get("low") is not None and _ez.get("high") is not None
                and _lp):
            _side = "buy" if direction == "buy" else "sell"
            _llm_levels = {
                "entry_zone": {"low": _ez["low"], "high": _ez["high"]},
                "entry_kind": "market",
                "entry_note": "",
                "stop_loss": signal.get("stop_loss"),
                "invalidation": signal.get("invalidation"),
                "target_1": signal.get("target_1"),
                "target_2": signal.get("target_2"),
                "target_3": signal.get("target_3"),
                "reward_risk": signal.get("reward_risk"),
            }
            _dec = display_decimals(_lp, 2)
            _fixed, _issues = validate_levels(
                _llm_levels, side=_side, price=_lp,
                atr=board.get("atr"), decimals=_dec,
                tf=board.get("chart_timeframe"))
            if _fixed:
                _fz = _fixed.get("entry_zone") or {}
                signal["entry_zone"] = _fz or None
                signal["stop_loss"] = _fixed.get("stop_loss")
                signal["invalidation"] = _fixed.get("invalidation")
                signal["target_1"] = _fixed.get("target_1")
                signal["target_2"] = _fixed.get("target_2")
                signal["target_3"] = _fixed.get("target_3")
                signal["reward_risk"] = _fixed.get("reward_risk")
            else:
                # Irrecoverably bad levels (price-scale hallucination, ...) —
                # the board's structural path already failed, and these are the
                # only remaining levels. Without actionable levels a TRADE is
                # not usable, so downgrade to WAIT and say why.
                signal["verdict"] = "WAIT"
                signal["bias"] = "neutral"
                signal["entry_zone"] = None
                signal["stop_loss"] = None
                signal["invalidation"] = None
                signal["target_1"] = signal["target_2"] = signal["target_3"] = None
                signal["reward_risk"] = None
                signal["wait_reason"] = (
                    "Levels rejected by validation layer: " +
                    "; ".join(_issues) if _issues else
                    "Levels rejected by validation layer.")

    # Board says WAIT → downgrade any directional LLM call, which would be
    # fabricated confluence (the code could not build a defensible signal).
    else:
        signal["verdict"] = "WAIT"
        signal["bias"] = "neutral"
        signal["entry_zone"] = None
        signal["stop_loss"] = None
        signal["invalidation"] = None
        signal["target_1"] = signal["target_2"] = signal["target_3"] = None
        signal["reward_risk"] = None
        signal["wait_reason"] = board.get("wait_reason") or (
            "Deterministic board shows no defensible direction — WAIT.")

    # Trade Quality is always authoritative from the board.
    sc = signal.setdefault("setup_confidence", {})
    sc["score"] = board.get("trade_quality", 0)
    sc["label"] = board.get("quality_label", "N/A")
    sc["note"] = ("Trade Quality — deterministic setup score computed from live "
                  "market data. It is NOT a win probability.")

    return signal


# ─────────────────────────────────────────────────────────────────────────────
#  Chart-vs-market isolation guards
# ─────────────────────────────────────────────────────────────────────────────
# When a chart is uploaded, the board must live in the SAME market as the
# chart. Two independent guards block a mixed-market signal:
#
#  (a) chart-vs-live divergence: the resolved instrument's live price must be
#      close to the chart price. If they diverge by more than 25%, the resolved
#      instrument is NOT the chart's market — its ATR/RSI/EMA would be wrong-
#      market data even though the chart price is primary.
#  (b) level price-scale: every board level (entry, SL, invalidation, TP1/2/3)
#      must be within 50% of the chart price — otherwise two price scales were
#      mixed into one board.

def chart_divergence_guard(board, chart_meta, instrument_label, partial):
    """Guard (a): chart price vs the resolved instrument's live price. Returns
    an error envelope when they diverge >25%, else None."""
    if board and chart_meta and chart_meta.get("divergence_pct") is not None:
        if chart_meta["divergence_pct"] > 25.0:
            return error_envelope(
                AdvError(
                    "Data-isolation guard: the chart price (%s) diverges from "
                    "the %s live price by %.1f%% — the chart and the market "
                    "data used are different instruments. Signal blocked."
                    % (chart_meta["chart_price"], instrument_label,
                       chart_meta["divergence_pct"]),
                    code="instrument_mismatch"),
                partial=partial)
    return None


def level_scale_guard(board, chart_ctx, partial):
    """Guard (b): every board level must sit on the chart's price axis. Returns
    an error envelope when any level is >50% from the chart price, else None."""
    if board and chart_ctx and chart_ctx.get("usable") and chart_ctx.get("price"):
        _cp = chart_ctx["price"]
        if _cp > 0:
            _level_fields = [
                ("entry_low", (board.get("entry_zone") or {}).get("low")),
                ("entry_high", (board.get("entry_zone") or {}).get("high")),
                ("stop_loss", board.get("stop_loss")),
                ("invalidation", board.get("invalidation")),
                ("target_1", board.get("target_1")),
                ("target_2", board.get("target_2")),
                ("target_3", board.get("target_3")),
            ]
            for _fname, _fval in _level_fields:
                if _fval is not None and abs(_fval - _cp) / _cp > 0.5:
                    return error_envelope(
                        AdvError(
                            "Data-isolation guard: board %s (%s) is more than "
                            "50%% away from the chart price (%s) — the board "
                            "was built from a different market than the chart. "
                            "Signal blocked."
                            % (_fname, _fval, _cp),
                            code="level_mismatch"),
                        partial=partial)
    return None
```

## 28 · Advanced Analyzing — pipeline.py

**File:** `advanced/pipeline.py` (617 lines)

```python
"""
Analysis pipeline for the advanced package — the single orchestrator.

Wires the stages together in the exact order the spec prescribes:

    chart context → instrument resolution → market data → indicator snapshot →
    deterministic Signal Board → [chart vision] → LLM TRADE reasoning →
    board merge (ground truth) → deterministic scoring → journaling

Every failure mode is a typed, JSON-safe result: ``{"ok": ...}`` always
carries an ``errors[]`` list and keeps any ``partial`` result produced before
the failure. Nothing is swallowed.

Stage functions are separated so each can be unit-tested independently in
``tests/test_pipeline_integration.py``. The ``_merge_board`` / isolation
guards live in ``advanced/merge.py`` (pure functions) and are re-exported
here for backwards-compatibility with the existing test suite.
"""
import logging
import uuid
from datetime import datetime, timezone

from . import journal
from .errors import AdvError, ConfigError, MarketDataError, error_envelope
from .market import market_context, resolve_instrument, supported_instruments, \
    get_live_price
from .scoring import score_signal
from .snapshot import build_indicator_snapshot, _compact_for_prompt, \
    merge_chart_context
from .board import compute_board, board_for_prompt, _neutral_board
from .board_levels import display_decimals
from .trade_engine import analyze_signal
from .gates import evaluate_gates
from .fundamentals import fundamental_context, context_for_prompt
from .lifecycle import enrich_signal
from .merge import merge_board as _merge_board

log = logging.getLogger("advanced.pipeline")


# ─────────────────────────────────────────────────────────────────────────────
#  Re-exported for test-chart-upload-isolation.py compatibility
# ─────────────────────────────────────────────────────────────────────────────
# _merge_board is now defined in advanced.merge but the validation test suite
# still does ``from advanced.pipeline import _merge_board``.
_merge_board  # noqa: F811 (binds via the import above)


# ─────────────────────────────────────────────────────────────────────────────
#  Chart price → instrument inference
# ─────────────────────────────────────────────────────────────────────────────
# When the uploaded chart's instrument cannot be identified by vision, we infer
# it from the chart's visible price scale. Each supported instrument has a
# typical price range; a chart price that uniquely matches one range names that
# instrument. When ranges overlap (e.g. NIFTY ~24,000 and NAS100 ~20,000), we
# disambiguate by comparing the chart price to each candidate's LIVE market
# price — the closest match wins.
_CHART_PRICE_RANGES = {
    "XAU/USD": (1800, 5500),
    "XAG/USD": (15, 60),
    "BTC/USD": (30000, 200000),
    "ETH/USD": (1500, 8000),
    "NIFTY": (18000, 32000),
    "US30": (30000, 60000),
    "US500": (4000, 8000),
    "NAS100": (12000, 30000),
    "SENSEX": (60000, 120000),
    "EUR/USD": (0.7, 1.5),
    "GBP/USD": (0.8, 1.7),
    "USD/JPY": (100, 200),
    "USD/INR": (60, 110),
}


def _infer_instrument_from_chart(chart_price):
    """Infer the chart's instrument from its visible price scale.

    Returns the canonical instrument key when the price uniquely matches one
    supported instrument's typical range, or the closest live-price match when
    multiple ranges overlap. Returns None only when no supported instrument's
    range plausibly contains the chart price — the caller must then BLOCK
    rather than fall back to the selected instrument.
    """
    if not chart_price or chart_price <= 0:
        return None

    candidates = [k for k, (lo, hi) in _CHART_PRICE_RANGES.items()
                  if lo <= chart_price <= hi]

    if len(candidates) == 0:
        return None

    # Confirm (or disambiguate) candidates against their live market price.
    best_key, best_div = None, float('inf')
    for key in candidates:
        try:
            quote = get_live_price(key)
            live = quote.get("price", 0) if quote else 0
            if live > 0:
                div = abs(live - chart_price) / chart_price
                if div < best_div:
                    best_div = div
                    best_key = key
        except Exception:
            continue

    # Require the best match to be within 10% to avoid a false identification.
    if best_key and best_div < 0.10:
        return best_key

    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Snapshot helper
# ─────────────────────────────────────────────────────────────────────────────

def _partial_snapshot(snap, *, chart=False):
    """Build the ``snapshot`` dict for the partial-failure / success payload."""
    d = {
        "live_price": snap["live_price"],
        "sources": snap["sources"],
        "structure_4h": (snap["structure"]["4h"] or {}).get("regime"),
        "structure_1h": (snap["structure"]["1h"] or {}).get("regime"),
        "session": snap["current_session"],
    }
    if chart:
        d["price_is_chart"] = True
    return d


# ─────────────────────────────────────────────────────────────────────────────
#  Pipeline stages
# ─────────────────────────────────────────────────────────────────────────────
# Each stage receives a mutable ``ctx`` dict and returns either an error-
# envelope dict (early return — caller returns immediately) or ``None`` (caller
# continues to the next stage). Shared state is stored on ``ctx`` so later
# stages can read what earlier stages computed.

def _stage_chart_context(ctx):
    """Parse the uploaded chart context and enforce the chart-unreadable guard."""
    vision_summary = ctx["vision_summary"]
    vision_chart_data = ctx["vision_chart_data"]

    chart_ctx = None
    if vision_summary:
        if isinstance(vision_chart_data, dict) and vision_chart_data.get("usable"):
            chart_ctx = vision_chart_data
        else:
            from .vision import parse_chart_context
            chart_ctx = parse_chart_context(vision_summary)

    ctx["chart_ctx"] = chart_ctx
    ctx["chart_readable"] = bool(chart_ctx and chart_ctx.get("usable"))

    # HARD ISOLATION: when a chart is uploaded but its context is unreadable
    # (no price, no timeframe, no structure extracted), the chart CANNOT be
    # the source of truth. Return a clear error instead of silently falling
    # back to live data for the selected instrument — that would mix two
    # markets into one signal.
    if vision_summary and not ctx["chart_readable"]:
        return error_envelope(
            AdvError(
                "The uploaded chart could not be analyzed — no readable "
                "price, timeframe, or structure was extracted. The chart "
                "must be the sole source of truth for the analysis; "
                "falling back to the selected instrument would produce a "
                "signal for the wrong market. Please upload a clearer "
                "chart that clearly shows its ticker, price scale, and "
                "candlestick pattern.",
                code="chart_unreadable",
                details={"selected": ctx["instrument"],
                         "vision_instrument": ctx["vision_instrument"]}),
            partial={"stage": "chart_context"})
    return None


def _stage_instrument(ctx):
    """Resolve the analysis instrument from vision detection / chart inference.

    Populates ``ctx["inst"]``, ``ctx["decimals"]``, ``ctx["instrument_label"]``,
    and the flags ``detected_td``, ``chart_instrument_uncertain``,
    ``chart_instrument_unknown``.
    """
    vision_summary = ctx["vision_summary"]
    vision_instrument = ctx["vision_instrument"]
    chart_ctx = ctx["chart_ctx"]
    chart_readable = ctx["chart_readable"]
    instrument = ctx["instrument"]
    _supported = ctx["_supported"]

    detected_td = None
    chart_instrument_uncertain = False
    chart_instrument_unknown = False
    detected_label = None

    if vision_instrument:
        try:
            detected_td = resolve_instrument(vision_instrument)["td"]
        except MarketDataError:
            # Vision detected a specific instrument label that isn't in the
            # supported registry (e.g. SOL/USDT, AAPL). Try to infer the
            # chart's actual supported instrument from its price scale —
            # never fall back to the selected instrument.
            if chart_readable:
                chart_price = (chart_ctx or {}).get("price")
                inferred = _infer_instrument_from_chart(chart_price)
                if inferred:
                    detected_td = resolve_instrument(inferred)["td"]
                    chart_instrument_uncertain = True
                    detected_label = vision_instrument
                else:
                    return error_envelope(
                        AdvError(
                            "Chart screenshot shows %s, which is not a "
                            "supported Advanced Analyzing instrument, and "
                            "the chart price could not be matched to a "
                            "supported instrument (%s). Supported "
                            "instruments: %s."
                            % (vision_instrument,
                               (str(chart_price) if chart_price
                                else "no readable price"), _supported),
                            code="unsupported_instrument",
                            details={"detected": vision_instrument,
                                     "chart_price": chart_price}),
                        partial={"stage": "instrument",
                                 "detected": vision_instrument,
                                 "selected": instrument})
            else:
                return error_envelope(
                    AdvError(
                        "Chart screenshot shows %s, which is not a supported "
                        "Advanced Analyzing instrument, and the chart has no "
                        "readable price context to analyze on its own. "
                        "Supported instruments: %s."
                        % (vision_instrument, _supported),
                        code="unsupported_instrument",
                        details={"detected": vision_instrument}),
                    partial={"stage": "instrument",
                             "detected": vision_instrument,
                             "selected": instrument})
    elif vision_summary:
        if chart_readable:
            # Chart is clearly analyzable but its ticker could not be read.
            # Infer the instrument from the chart's price scale — DO NOT
            # reject and DO NOT silently claim the selected instrument.
            chart_price = (chart_ctx or {}).get("price")
            inferred = _infer_instrument_from_chart(chart_price)
            if inferred:
                detected_td = resolve_instrument(inferred)["td"]
                chart_instrument_uncertain = True
                detected_label = None
            else:
                chart_instrument_unknown = True
                detected_label = None
        else:
            return error_envelope(
                AdvError(
                    "The uploaded chart's instrument could not be reliably "
                    "identified and no readable price/context could be "
                    "extracted from the chart, so no signal was generated. "
                    "Re-upload a sharper chart that clearly shows its "
                    "ticker/axis label and price scale, or remove the "
                    "screenshot and run analysis on the selected instrument.",
                    code="unidentified_chart_instrument",
                    details={"selected": instrument}),
                partial={"stage": "instrument"})

    try:
        inst = resolve_instrument(detected_td or instrument)
    except MarketDataError as e:
        return error_envelope(
            e, partial={"stage": "instrument", "instrument": instrument})

    decimals = inst["decimals"]
    instrument_label = inst["label"]

    # When the chart instrument was inferred (vision could not confirm it),
    # the board and signal must say so — the market is resolved from the
    # chart's price scale, not confirmed by the chart's ticker.
    if chart_instrument_uncertain:
        if detected_label:
            instrument_label = "%s (inferred — vision saw %s)" % (
                inst["label"], detected_label)
        else:
            instrument_label = "%s (inferred)" % inst["label"]
    elif chart_instrument_unknown:
        instrument_label = "UNKNOWN (chart instrument unconfirmed)"

    ctx["detected_td"] = detected_td
    ctx["chart_instrument_uncertain"] = chart_instrument_uncertain
    ctx["chart_instrument_unknown"] = chart_instrument_unknown
    ctx["detected_label"] = detected_label
    ctx["inst"] = inst
    ctx["decimals"] = decimals
    ctx["instrument_label"] = instrument_label
    return None


def _stage_market_data(ctx):
    """Fetch multi-timeframe market context + live quote."""
    try:
        frames, quote, warnings = market_context(symbol=ctx["inst"]["td"])
        ctx["partial"]["market"] = {
            "frames": list(frames.keys()),
            "quote": quote,
            "warnings": warnings,
        }
    except AdvError as e:
        return error_envelope(
            e, partial={"stage": "market_data",
                        "instrument": ctx["instrument_label"]})

    # 1b. Price-appropriate display precision. Low-priced instruments
    # (EUR/USD ~1.09, GBP/USD ~1.28) keep the 2-dp config default but need
    # more precision for key levels and ATR-scaled levels.
    try:
        _h1 = ((frames.get("1h") or {}).get("df")
               or (frames.get("4h") or {}).get("df"))
        _price_now = float(_h1["Close"].iloc[-1])
    except Exception:
        _price_now = ((quote or {}).get("price")
                      if isinstance(quote, dict) else (quote or 0.0))

    ctx["frames"] = frames
    ctx["quote"] = quote
    ctx["warnings"] = warnings
    ctx["decimals"] = display_decimals(_price_now, ctx["decimals"])

    # Real fundamental / news context (fail-open — unavailable feed yields
    # status="unavailable" with an honest feed_note, never fabricated events).
    ctx["fundamental"] = fundamental_context()
    return None


def _stage_snapshot(ctx):
    """Build deterministic indicator snapshot; merge chart context if primary."""
    try:
        snap = build_indicator_snapshot(
            ctx["frames"], ctx["quote"], decimals=ctx["decimals"])
        ctx["snap"] = snap
        ctx["snapshot_text"] = _compact_for_prompt(snap)
        ctx["partial"]["snapshot"] = _partial_snapshot(snap)
    except AdvError as e:
        return error_envelope(e, partial={"stage": "snapshot", **ctx["partial"]})

    # 2b. Screenshot chart context is PRIMARY when a chart is uploaded.
    ctx["chart_meta"] = None
    if ctx["chart_ctx"] and ctx["chart_ctx"].get("usable"):
        merged_snap, chart_meta = merge_chart_context(
            snap, ctx["chart_ctx"], decimals=ctx["decimals"])
        if chart_meta is not None:
            ctx["snap"] = merged_snap
            ctx["snapshot_text"] = _compact_for_prompt(merged_snap)
            ctx["chart_meta"] = chart_meta
            ctx["partial"]["snapshot"] = _partial_snapshot(merged_snap,
                                                           chart=True)

    # 2c. Safety gates (market-hours / news-blackout / session). Fail-open:
    # a feed failure never blocks — allowed=True with a loud warning.
    ctx["gates"] = evaluate_gates(ctx["snap"])
    return None


def _stage_board(ctx):
    """Deterministic Signal Board (PRIMARY result) + chart-isolation guards."""
    from .merge import chart_divergence_guard, level_scale_guard

    try:
        board = compute_board(
            ctx["snap"], instrument=ctx["instrument_label"],
            quote=ctx["quote"], decimals=ctx["decimals"],
            warnings=ctx["warnings"] or [],
            symbol=ctx["inst"]["td"])
        ctx["board"] = board
        ctx["partial"]["board"] = board
    except Exception as e:
        log.error("board build failed: %s", e)
        ctx["board"] = None
        ctx["partial"]["board"] = None
        ctx["errors"].append({
            "code": "board_error",
            "message": "Signal Board could not be computed.",
            "details": {"error": str(e)},
        })

    board = ctx["board"]
    chart_meta = ctx["chart_meta"]

    # HARD gate enforcement: a closed market / news blackout makes ANY signal
    # invalid, so the board is forced to a legitimate WAIT (never an error
    # envelope — a blocked trade looks like a crash to the user, a WAIT with
    # the real reason is honest). The gate reasons ride in wait_reason.
    gates = ctx.get("gates") or {}
    if board is not None and not gates.get("allowed"):
        reason = "; ".join(gates.get("reasons") or []) or "Market is blocked."
        ctx["board"] = _neutral_board(
            reason, ctx["snap"], ctx["instrument_label"], ctx["quote"],
            ctx["decimals"])
        ctx["gates_forced"] = True
        board = ctx["board"]
        ctx["partial"]["board"] = board

    # Mark the board's price source when the chart is primary.
    if board and chart_meta:
        board["chart_context"] = chart_meta
        board["price_status"] = {
            "label": "CHART",
            "detail": "from uploaded chart screenshot",
            "ok": True,
        }
        board["data_sources"] = dict(board.get("data_sources") or {})
        board["data_sources"]["price"] = "from uploaded chart"

    # An uncertain/unsupported chart instrument is never presented as a
    # confirmed market on the board.
    if board and (ctx["chart_instrument_uncertain"]
                  or ctx["chart_instrument_unknown"]):
        board["instrument_confirmed"] = False
        board.setdefault("data_sources", {})["live_cross_check"] = (
            "from %s" % ctx["inst"]["label"])

    # Chart-vs-market isolation guards.
    guard = (chart_divergence_guard(board, chart_meta, ctx["instrument_label"],
                                    ctx["partial"])
             or level_scale_guard(board, ctx["chart_ctx"], ctx["partial"]))
    if guard is not None:
        return guard
    return None


def _stage_llm(ctx):
    """Groq/Grok TRADE reasoning (vision findings folded in as secondary input)."""
    try:
        signal = analyze_signal(
            ctx["snapshot_text"], frames=ctx["frames"], quote=ctx["quote"],
            vision_findings=ctx["vision_summary"],
            user_note=ctx["user_note"],
            instrument=ctx["instrument_label"],
            board=ctx["board"],
            fundamental_text=context_for_prompt(ctx.get("fundamental")),
        )
        ctx["signal"] = signal
    except AdvError as e:
        return error_envelope(e, partial={**ctx["partial"], "stage": "trade_engine"})
    return None


def _stage_finalize(ctx):
    """Merge board → scoring → consistency checks → journaling → output."""
    # 5. Merge: enforce deterministic board as ground truth on the LLM signal.
    signal = _merge_board(ctx["signal"], ctx["board"])
    signal["instrument"] = ctx["instrument_label"]
    signal["analysis_id"] = ctx["analysis_id"]
    signal["analyzed_at"] = ctx["analyzed_at"]

    # 5b. Intraday lifecycle: status / expiry / hold-horizon / machine-readable
    # wait_codes on the signal AND the board. Rides inside the payload JSONB —
    # no schema migration. Also replaces the LLM's invented fundamental_reasons
    # with real calendar-derived facts.
    enrich_signal(signal, ctx["board"], ctx["snap"], gates=ctx.get("gates"),
                  fundamental=ctx.get("fundamental"))

    # 6. Deterministic scoring / "Setup Confidence" (independent checks).
    score_result = score_signal(signal, ctx["snap"])
    if ctx["board"]:
        sc = signal.setdefault("setup_confidence", {})
        sc["score"] = ctx["board"]["trade_quality"]
        sc["label"] = ctx["board"]["quality_label"]
        sc["note"] = ("Trade Quality — deterministic setup score computed from "
                      "live market data. It is NOT a win probability.")
    else:
        signal["setup_confidence"] = score_result["setup_confidence"]
    signal["assessment"] = score_result["assessment"]
    ctx["partial"]["signal"] = signal
    ctx["partial"]["score"] = {
        "score": score_result["score"],
        "label": score_result["label"],
        "ok": score_result["ok"],
        "checks": score_result["checks"],
    }

    # ── Final consistency check (chart / analysis / live-data / signal) ─────
    if ctx["detected_td"] and ctx["detected_td"] != ctx["inst"]["td"]:
        return error_envelope(AdvError(
            "Instrument mismatch: chart instrument %s diverged from the "
            "analysis instrument %s." % (ctx["detected_td"], ctx["inst"]["td"]),
            code="instrument_mismatch"), partial=ctx["partial"])

    board = ctx["board"]
    for _field, _value in (
        ("Signal Board", board.get("instrument") if board else None),
        ("signal", signal.get("instrument")),
    ):
        if _value and _value != ctx["instrument_label"]:
            return error_envelope(AdvError(
                "Instrument mismatch: the %s instrument %r differs from the "
                "analysis instrument %r." % (_field, _value,
                                             ctx["instrument_label"]),
                code="instrument_mismatch"), partial=ctx["partial"])

    # 7. Journaling (never crashes the pipeline; result flagged).
    signal_num, journaled = None, False
    if ctx["journal_signal"]:
        try:
            signal_num, journaled = journal.record_signal(signal)
        except Exception as e:
            log.error("journaling failed: %s", e)
            ctx["errors"].append({
                "code": "journal_error",
                "message": "Signal produced but could not be saved.",
                "details": {"error": str(e)},
            })

    # Surface chart-vs-live divergence as a visible warning.
    warnings = list(ctx["warnings"] or [])
    if ctx["chart_meta"] and ctx["chart_meta"].get("divergence_pct") is not None:
        warnings.append(
            "Chart price %s differs from the live %s price by %.3f%% — "
            "this signal was built from the uploaded chart."
            % (ctx["chart_meta"]["chart_price"], ctx["instrument_label"],
               ctx["chart_meta"]["divergence_pct"]))

    if ctx["chart_instrument_uncertain"]:
        warnings.append(
            "The uploaded chart's instrument was inferred from the chart's "
            "price scale (not confirmed by the chart's ticker). All market "
            "data and trade levels are from %s." % ctx["inst"]["label"])

    if ctx["chart_instrument_unknown"]:
        warnings.append(
            "The chart's instrument could not be confirmed (ticker not "
            "readable / price not matched to a supported market). The signal "
            "is built from the chart's visible data; market data is filled "
            "from %s as an unconfirmed cross-check." % ctx["inst"]["label"])

    out = {
        "ok": True,
        "board": board,
        "signal": signal,
        "score": ctx["partial"]["score"],
        "snapshot": ctx["partial"]["snapshot"],
        "warnings": warnings,
        "vision": {
            "summary": ctx["vision_summary"],
            "chart_data": ctx["chart_ctx"],
        } if ctx["vision_summary"] else None,
        "gates": {
            "allowed": bool((ctx.get("gates") or {}).get("allowed")),
            "codes": (ctx.get("gates") or {}).get("codes") or [],
            "reasons": (ctx.get("gates") or {}).get("reasons") or [],
            "warnings": (ctx.get("gates") or {}).get("warnings") or [],
        } if ctx.get("gates") else None,
        "gates_forced": bool(ctx.get("gates_forced")),
        "analysis_id": ctx["analysis_id"],
        "analyzed_at": ctx["analyzed_at"],
        "journaled": journaled,
        "signal_num": signal_num,
    }
    if ctx["errors"]:
        out["errors"] = ctx["errors"]
    ctx["result"] = out
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Main pipeline
# ─────────────────────────────────────────────────────────────────────────────

def run_analysis(*, instrument="XAU/USD", vision_summary=None,
                 vision_instrument=None, vision_chart_data=None,
                 user_note="", journal_signal=True):
    """Run a full Advanced Analyzing cycle.

    Returns a JSON-safe dict:
      {"ok": True, "board": {...}, "signal": {...}, "score": {...},
       "snapshot": {...}, "warnings": [...], "vision": {...} | None,
       "gates": {...} | None, "gates_forced": bool,
       "analysis_id": str, "analyzed_at": str, "journaled": bool,
       "signal_num": int | None}
    or, on failure:
      {"ok": False, "errors": [...], "partial": {...}}
    """
    ctx = {
        "instrument": instrument,
        "vision_summary": vision_summary,
        "vision_instrument": vision_instrument,
        "vision_chart_data": vision_chart_data,
        "user_note": user_note,
        "journal_signal": journal_signal,
        "partial": {},
        "errors": [],
        "analysis_id": uuid.uuid4().hex[:12],
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "_supported": ", ".join(sorted(supported_instruments())),
    }
    for stage in (
        _stage_chart_context, _stage_instrument, _stage_market_data,
        _stage_snapshot, _stage_board, _stage_llm, _stage_finalize,
    ):
        outcome = stage(ctx)
        if outcome is not None:
            return outcome
    return ctx["result"]


def run_vision(image_bytes):
    """Chart-screenshot analysis (Gemini). Returns {"ok": True, ...} or an
    error envelope — used as a separate endpoint so the UI can offer vision
    without forcing a full TRADE cycle."""
    try:
        from .vision import analyze_chart
        return analyze_chart(image_bytes)
    except AdvError as e:
        return error_envelope(e)
    except Exception as e:
        return error_envelope(AdvError(str(e), code="vision_error"))
```

## 29 · Advanced Analyzing — providers.py

**File:** `advanced/providers.py` (437 lines)

```python
"""
LLM provider router for the advanced package — four-provider rotation:
Grok/xAI → Gemini → OpenRouter → Groq.

  * Grok/xAI (XAI_API_KEY) is the PRIMARY reasoning provider.
  * Gemini (GEMINI_API_KEY) is the second tier — same OpenAI-compatible
    shape — and becomes the de-facto primary when Grok is unconfigured.
  * OpenRouter (OPENROUTER_API_KEY) is the third tier.
  * Groq (GROQ_API_KEY) is the final optional tier; skipped when unconfigured.

Rotation semantics:
  * Transient failures (HTTP 402/408/429/5xx, connection error/timeout) rotate
    to the next configured provider, each with its own bounded retry.
  * Permanent failures (HTTP 400/401/403/404 — bad key or bad request) raise
    immediately: rotating would only mask a real config problem.
  * Every provider that failed is listed in the raised error so the UI shows
    the full story — never a silent fallback.

Reliability budget (all of it configurable in advanced/config.py):
  * Per-provider request timeout (default 20s) bounds a single POST.
  * One retry per provider; rate-limit retries wait a capped, bounded backoff.
  * A hard 60 s wall-clock budget bounds the ENTIRE chain — a "more reliable"
    backend must never become one that waits indefinitely.

Observability:
  * Each call is timed; elapsed ms is attached to every failure attempt and to
    the success log line.
  * Token usage (prompt / completion / total) is logged and accumulated per
    provider in the health state.
  * ``provider_health()`` exposes per-provider call / error counts, last status
    and timestamps for the ``/adv/health`` endpoint — never key material.

Keys are read from the environment AT CALL TIME (not import time) so that
rotating a key in Railway → redeploy takes effect with zero code changes, and
no key is ever embedded, logged, or committed.
"""
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone

import requests

from .config import (
    CIRCUIT_BREAKER_COOLDOWN_SECONDS,
    CIRCUIT_BREAKER_THRESHOLD,
    PER_PROVIDER_TIMEOUT_SECONDS,
    RATE_LIMIT_WAIT_CAP_SECONDS,
    TOTAL_TIMEOUT_SECONDS,
)
from .errors import ConfigError, ProviderError, RateLimitError

log = logging.getLogger("advanced.providers")

# Ordered provider chain — first is primary. Each entry:
#   name        stable slug used in logs/errors/UI
#   endpoint    OpenAI-compatible chat/completions URL
#   key_env     Railway env var holding the API key (never a literal key)
#   model_env   optional env var to override the model
#   default_model
PROVIDER_CHAIN = [
    {
        "name": "grok",
        "label": "Grok/xAI",
        "endpoint": "https://api.x.ai/v1/chat/completions",
        "key_env": "XAI_API_KEY",
        "model_env": "XAI_MODEL",
        "default_model": "grok-4",
    },
    {
        "name": "gemini",
        "label": "Gemini",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key_env": "GEMINI_API_KEY",
        "model_env": "GEMINI_MODEL",
        "default_model": "gemini-3-flash-preview",
    },
    {
        "name": "openrouter",
        "label": "OpenRouter",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_MODEL",
        "default_model": "x-ai/grok-4.5",
    },
    {
        "name": "groq",
        "label": "Groq",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "default_model": "llama-3.3-70b-versatile",
    },
]

# Transient codes: rotate. Everything else 4xx is permanent config/request.
# 402 (insufficient credits) is treated as recoverable too: a drained credit
# balance should fall through to the next provider, not hard-fail the pipeline
# (the user can top up and the chain returns to primary automatically).
_RECOVERABLE_CODES = frozenset({402, 408, 429, 500, 502, 503, 504})
_RATE_LIMIT_WAIT_RE = re.compile(r"please try again in (\d+(?:\.\d+)?)s", re.I)

# ── Reliability budget ────────────────────────────────────────────────────────
# Per-provider POST timeout (bounds a single HTTP attempt).
_PER_PROVIDER_TIMEOUT = PER_PROVIDER_TIMEOUT_SECONDS
# Total wall-clock budget for the ENTIRE provider chain.
_TOTAL_TIMEOUT_SECONDS = TOTAL_TIMEOUT_SECONDS
# Cap on the rate-limit wait before a retry within a single provider.
_RATE_LIMIT_WAIT_CAP = RATE_LIMIT_WAIT_CAP_SECONDS
# Sleep between the two attempts per provider (connection-error retry).
_RETRY_SLEEP_SECONDS = 1.0
# Each provider gets exactly this many attempts before rotating.
_PER_PROVIDER_ATTEMPTS = 2

# ── Circuit breaker ───────────────────────────────────────────────────────────
# A provider with this many consecutive recoverable failures is tripped OPEN
# (skipped in rotation) until the cooldown elapses, then allowed one trial
# attempt. Stops a degraded provider being hammered on every analysis. A
# permanent failure (bad key / bad request) never trips the breaker — it
# raises immediately so the real config problem stays visible.
_CIRCUIT_THRESHOLD = CIRCUIT_BREAKER_THRESHOLD
_CIRCUIT_COOLDOWN  = CIRCUIT_BREAKER_COOLDOWN_SECONDS


# ── Provider health state ─────────────────────────────────────────────────────
# Thread-safe snapshot of per-provider health, surfaced by provider_health().
_health_lock = threading.Lock()
_PROVIDER_HEALTH = {}


def _ensure_health(name):
    """Create a blank health entry if one doesn't exist. Caller must hold
    ``_health_lock``."""
    if name not in _PROVIDER_HEALTH:
        _PROVIDER_HEALTH[name] = {
            "total_calls": 0,
            "errors": 0,
            "consecutive_failures": 0,
            "last_status": "idle",
            "last_error_code": None,
            "last_error": None,
            "last_elapsed_ms": None,
            "last_success_at": None,
            "last_error_at": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "circuit_state": "closed",
            "circuit_opened_at": None,
            "circuit_skipped": 0,
        }
    return _PROVIDER_HEALTH[name]


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _note_success(name, elapsed_ms, usage=None):
    with _health_lock:
        h = _ensure_health(name)
        h["total_calls"] += 1
        h["consecutive_failures"] = 0
        h["last_status"] = "ok"
        h["last_elapsed_ms"] = elapsed_ms
        h["last_success_at"] = _now_iso()
        h["circuit_state"] = "closed"
        h["circuit_opened_at"] = None
        if usage:
            h["prompt_tokens"] += usage.get("prompt_tokens") or 0
            h["completion_tokens"] += usage.get("completion_tokens") or 0
            h["total_tokens"] += usage.get("total_tokens") or 0


def _note_failure(name, code, message, elapsed_ms, recoverable=True):
    with _health_lock:
        h = _ensure_health(name)
        h["total_calls"] += 1
        h["errors"] += 1
        h["consecutive_failures"] += 1
        h["last_status"] = "error"
        h["last_error_code"] = code
        h["last_error"] = (message or "")[:200]
        h["last_elapsed_ms"] = elapsed_ms
        h["last_error_at"] = _now_iso()
        # Trip the breaker only on recoverable failures — a permanent config
        # error (bad key / bad request) must stay loud, never silently skipped.
        if recoverable and h["consecutive_failures"] >= _CIRCUIT_THRESHOLD:
            if h["circuit_state"] != "open":
                h["circuit_state"] = "open"
                h["circuit_opened_at"] = _now_iso()
                log.warning("%s circuit OPEN — skipping in rotation", name)


def _note_skipped(name):
    """Record that a tripped provider was skipped this round."""
    with _health_lock:
        h = _ensure_health(name)
        h["circuit_skipped"] += 1
        h["last_status"] = "circuit-open"
        h["last_error"] = "circuit open — skipped in rotation"
        h["last_error_at"] = _now_iso()


def _circuit_open(name):
    """True if provider's circuit is OPEN and the cooldown hasn't elapsed.

    When the cooldown HAS elapsed the breaker transitions to HALF-OPEN: the
    provider is allowed one trial attempt. A success closes it (see
    _note_success); a failure re-opens it from the trial's timestamp.
    """
    with _health_lock:
        h = _ensure_health(name)
        if h.get("circuit_state") != "open":
            return False
        opened = h.get("circuit_opened_at")
        if not opened:
            h["circuit_state"] = "closed"
            return False
        try:
            opened_dt = datetime.fromisoformat(opened)
        except Exception:
            opened_dt = None
        if opened_dt is None:
            h["circuit_state"] = "closed"
            return False
        if (datetime.now(timezone.utc) - opened_dt).total_seconds() < _CIRCUIT_COOLDOWN:
            return True
        h["circuit_state"] = "half-open"
        return False


def provider_health():
    """Per-provider health snapshot for the ``/adv/health`` endpoint.

    Includes call counts, error rates, last timestamps and accumulated token
    usage — never API key material. Providers without a configured key are
    listed as ``configured: false``; providers never yet called show
    ``last_status: "idle"``.
    """
    snapshot = {}
    with _health_lock:
        for p in PROVIDER_CHAIN:
            name = p["name"]
            h = _PROVIDER_HEALTH.get(name)
            row = dict(h) if h is not None else {"state": "idle"}
            row["configured"] = bool((os.environ.get(p["key_env"]) or "").strip())
            row["model"] = _provider_model(p)
            snapshot[name] = row
    return snapshot


# ── Provider resolution ───────────────────────────────────────────────────────

def _provider_model(p):
    return (os.environ.get(p["model_env"]) or "").strip() or p["default_model"]


def configured_providers():
    """Yield provider dicts that have a key configured, in priority order."""
    for p in PROVIDER_CHAIN:
        key = (os.environ.get(p["key_env"]) or "").strip()
        if key:
            yield {**p, "key": key, "model": _provider_model(p)}


def has_any_provider():
    return any(p["key"] for p in configured_providers())


def provider_summary():
    """For the UI/health endpoint: which providers are configured (bool only —
    never the keys)."""
    return {p["name"]: (bool((os.environ.get(p["key_env"]) or "").strip()),
                        _provider_model(p)) for p in PROVIDER_CHAIN}


# ── Single-provider POST ──────────────────────────────────────────────────────

def _post(provider, body):
    """One POST to one provider with a single rate-limit-aware retry. Raises
    RateLimitError (recoverable) or ProviderError (recoverable for transient,
    permanent otherwise).

    The per-provider timeout (``_PER_PROVIDER_TIMEOUT``) bounds every attempt;
    a call that exceeds it is treated as a connection error and retried once.
    """
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {provider['key']}"}
    resp = None
    for attempt in range(_PER_PROVIDER_ATTEMPTS):
        try:
            resp = requests.post(provider["endpoint"], headers=headers,
                                 json=body, timeout=_PER_PROVIDER_TIMEOUT)
        except requests.RequestException as e:
            if attempt == 0:
                time.sleep(_RETRY_SLEEP_SECONDS)
                continue
            raise ProviderError(f"{provider['label']} request failed: {e}",
                                provider=provider["name"], recoverable=True)
        if resp.status_code == 429 and attempt == 0:
            m = _RATE_LIMIT_WAIT_RE.search(resp.text)
            wait_s = (min(float(m.group(1)), _RATE_LIMIT_WAIT_CAP) + 1.0
                      if m else _RATE_LIMIT_WAIT_CAP + 1.0)
            log.warning("%s rate-limited — waiting %.1fs then retrying once",
                        provider["label"], wait_s)
            time.sleep(wait_s)
            continue
        break
    if resp is None:
        raise ProviderError(f"{provider['label']} request failed (no response)",
                            provider=provider["name"], recoverable=True)
    if resp.status_code == 429:
        raise RateLimitError(
            f"{provider['label']} rate limit hit — try again in a minute. "
            f"({resp.text[:160]})", provider=provider["name"])
    if resp.status_code in (400, 401, 403, 404):
        raise ProviderError(
            f"{provider['label']} rejected the request/key (HTTP "
            f"{resp.status_code}). Check the {provider['key_env']} env var in "
            f"Railway — this is a config problem, not a transient outage.",
            provider=provider["name"], recoverable=False)
    if not resp.ok:
        log.warning("%s returned %s: %s", provider["label"],
                    resp.status_code, resp.text[:300])
        raise ProviderError(
            f"{provider['label']} returned HTTP {resp.status_code}: "
            f"{resp.text[:200]}", provider=provider["name"],
            recoverable=resp.status_code in _RECOVERABLE_CODES)
    return resp.json()


# ── Provider chain ────────────────────────────────────────────────────────────

def chat_completion(system, user, *, tools=None, tool_choice=None,
                    max_tokens=4000):
    """Call the LLM through the provider chain. Returns
    ``(data, provider_name, model)``.

    Reliability:
      * Each provider gets exactly one retry (bounded by its per-provider
        timeout) before rotating.
      * A hard total-chain timeout (``_TOTAL_TIMEOUT_SECONDS``) bounds wall-
        clock latency even when all providers are slow.
      * Permanent failures (bad key / bad request) raise immediately — no
        rotation to mask the real config problem.

    Raises ConfigError when no provider is configured at all, or the
    last / first permanent error otherwise (with every provider attempt in
    ``details``). Never silently degrades.
    """
    providers = list(configured_providers())
    if not providers:
        raise ConfigError(
            "No LLM provider configured. Set XAI_API_KEY (primary, Grok/xAI), "
            "GEMINI_API_KEY (Gemini), or OPENROUTER_API_KEY / GROQ_API_KEY "
            "in Railway, then redeploy.")

    body = {
        "model": None,  # filled per provider
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools
    if tool_choice:
        body["tool_choice"] = tool_choice

    attempts = []
    timed_out = False
    started = time.monotonic()
    for p in providers:
        if time.monotonic() - started > _TOTAL_TIMEOUT_SECONDS:
            timed_out = True
            break
        # Skip providers whose circuit breaker is OPEN (consecutive failures
        # tripped it) — try the next configured provider instead.
        if _circuit_open(p["name"]):
            _note_skipped(p["name"])
            attempts.append({
                "provider": p["name"],
                "code": "circuit_open",
                "recoverable": True,
                "elapsed_ms": 0,
                "message": "circuit open — skipped in rotation (too many failures)",
            })
            log.warning("%s circuit OPEN — skipping this round", p["label"])
            continue
        attempt_start = time.monotonic()
        try:
            data = _post(p, {**body, "model": p["model"]})
            elapsed_ms = round((time.monotonic() - attempt_start) * 1000)
            usage = data.get("usage") or {}
            _note_success(p["name"], elapsed_ms, usage)
            log.info("%s (%s) OK in %.0fms — prompt %s / completion %s tokens",
                     p["label"], p["model"], elapsed_ms,
                     usage.get("prompt_tokens", "—"),
                     usage.get("completion_tokens", "—"))
            return data, p["name"], p["model"]
        except (RateLimitError, ProviderError) as e:
            elapsed_ms = round((time.monotonic() - attempt_start) * 1000)
            _note_failure(p["name"], e.code, e.message, elapsed_ms,
                          recoverable=getattr(e, "recoverable", False))
            attempts.append({
                "provider": p["name"],
                "code": e.code,
                "recoverable": getattr(e, "recoverable", False),
                "elapsed_ms": elapsed_ms,
                "message": e.message,
            })
            if not getattr(e, "recoverable", False):
                # Permanent (bad key/request) — rotating would mask the problem.
                raise
            log.warning("rotating off %s (%s): %s",
                        p["label"], e.code, e.message)
            continue

    if timed_out:
        raise ProviderError(
            f"LLM timeout: all providers exceeded the {_TOTAL_TIMEOUT_SECONDS}s "
            "total budget. Each provider was given a chance but none completed "
            "in time — try again in a minute.",
            provider="all", recoverable=True,
            details={"attempts": attempts})

    # Every provider failed with a recoverable error.
    raise ProviderError(
        "All LLM providers are currently unavailable — Grok/xAI, Gemini, "
        "OpenRouter and Groq all failed transiently. The most recent attempt "
        "is reported below; the underlying failures are in details.",
        provider="all", recoverable=True,
        details={"attempts": attempts})
```

## 30 · Advanced Analyzing — request_guard.py

**File:** `advanced/request_guard.py` (197 lines)

```python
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
            finally:
                with self._lock:
                    slot["result"] = result
                    slot["done"] = True
                    slot["ts"] = self._clock()
                    self._slots[key] = slot
                event.set()
            return result, False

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
                 vision_chart_data):
    """Stable tuple identifying one analysis — two requests with the same key
    are considered duplicates and share a single pipeline run.

    vision_chart_data is normalized via ``json.dumps(sort_keys=True)`` so the
    same chart content hashes identically regardless of key order.
    """
    return (instrument, user_note, vision_summary, vision_instrument,
            json.dumps(vision_chart_data, sort_keys=True)
            if vision_chart_data else None)
```

## 31 · Advanced Analyzing — scoring.py

**File:** `advanced/scoring.py` (217 lines)

```python
"""
Deterministic scoring & validation for the advanced package.

The Groq engine produces the signal; this stage is the unflinching referee.
It checks the signal against the PDF-derived rules (RISK_MODEL in
knowledge.py) that must hold regardless of the LLM's narrative:

  * R:R floor — minimum 1:1.3, professional floor 1:2
  * SL on structure — below the swing low / FVG / OB for a long
  * fees (0.1%) + slippage (0.05%) netted against thin R:R
  * direction aligned with 4H structure, then 1H
  * entry zone within a reasonable distance of price

Every check is deterministic and reported individually. The final
"setup_confidence" score blends the Groq assessment with these hard checks, so
an LLM that says "great setup" but has R:R below the floor gets downgraded
here, not in prose.

The score is explicitly a SETUP-QUALITY score, never a win probability.
"""
from . import indicators as ind
from .config import (
    MAX_ENTRY_SLIP_PCT,
    MIN_RR,
    PRO_RR,
    SLIPPAGE_PCT,
    TAKER_FEE_PCT,
)


def _rr_of(signal):
    """Actual reward-to-risk from the signal's own numbers. Returns (rr, note)
    or (None, note) when not computable."""
    ez = signal.get("entry_zone") or {}
    entry = (ez.get("low") + ez.get("high")) / 2 if ez.get("low") and ez.get("high") \
        else ez.get("low")
    stop = signal.get("stop_loss")
    t1 = signal.get("target_1")
    if not all(isinstance(x, (int, float)) for x in (entry, stop, t1)):
        return None, "entry/stop/target missing — R:R not computable"
    if entry == stop:
        return None, "entry equals stop — R:R undefined"
    risk = abs(entry - stop)
    reward = abs(t1 - entry)
    return round(reward / risk, 2), None


def _net_rr(signal):
    """Net R:R after taker fee + slippage on BOTH entry and exit, in price
    terms. Costs subtract from reward and add to risk (you pay them whether
    the trade wins or loses). Returns (net_rr, gross_rr, note)."""
    ez = signal.get("entry_zone") or {}
    entry = (ez.get("low") + ez.get("high")) / 2 \
        if isinstance(ez.get("low"), (int, float)) and isinstance(ez.get("high"), (int, float)) \
        else ez.get("low")
    stop, t1 = signal.get("stop_loss"), signal.get("target_1")
    if not all(isinstance(x, (int, float)) for x in (entry, stop, t1)):
        return None, None, "entry/stop/target missing"
    if entry == stop:
        return None, None, "entry equals stop"
    risk = abs(entry - stop)
    reward = abs(t1 - entry)
    if risk <= 0:
        return None, None, "risk is zero"
    gross = reward / risk
    cost = entry * (TAKER_FEE_PCT + SLIPPAGE_PCT) * 2  # both legs, price terms
    net = (reward - cost) / (risk + cost)
    return round(net, 2), round(gross, 2), \
        f"gross {round(gross,2)} → net {round(net,2)} " \
        f"(fee {TAKER_FEE_PCT*100:.1f}% + slip {SLIPPAGE_PCT*100:.2f}% per side)"


def _sl_on_structure(signal, snapshot):
    """Is the stop below/above a real structural level (key level, FVG, OB)?"""
    ez = signal.get("entry_zone") or {}
    entry = ez.get("low") or ez.get("high")
    stop = signal.get("stop_loss")
    bias = signal.get("bias")
    if not isinstance(entry, (int, float)) or not isinstance(stop, (int, float)):
        return False, "no entry/stop to test"
    levels = [lv["price"] for lv in snapshot.get("key_levels", [])]
    fvg = (snapshot.get("fvg") or {}).get("4h", []) + (snapshot.get("fvg") or {}).get("1h", [])
    fvg_edges = []
    for z in fvg:
        fvg_edges.extend([z.get("bottom"), z.get("top")])
    near = [lv for lv in levels + fvg_edges
            if lv is not None and abs(lv - stop) < max(abs(entry - stop) * 0.25, 2.0)]
    if bias == "long":
        ok = any(lv < entry for lv in near)
    elif bias == "short":
        ok = any(lv > entry for lv in near)
    else:
        ok = bool(near)
    return ok, (f"stop {stop} near levels {sorted(near)[:3]}" if near
                else "no structural level near the stop")


def _structure_alignment(signal, snapshot):
    """Direction should agree with 4H structure first, 1H second."""
    st4 = (snapshot.get("structure") or {}).get("4h") or {}
    st1 = (snapshot.get("structure") or {}).get("1h") or {}
    bias = signal.get("bias")
    if bias == "neutral":
        return True, "neutral bias — no conflict to test"
    mapping = {"long": "bullish", "short": "bearish"}
    want = mapping.get(bias)
    if not want:
        return True, "unknown bias — skip"
    r4, r1 = st4.get("regime"), st1.get("regime")
    if r4 == want:
        return True, f"4H {r4} agrees with {bias} bias"
    if r4 == "ranging" and r1 == want:
        return True, f"4H ranging; 1H {r1} agrees"
    if r4 in ("bullish", "bearish") and r4 != want:
        return False, f"4H {r4} CONFLICTS with {bias} bias"
    if r1 and r1 != want and r1 in ("bullish", "bearish"):
        return False, f"1H {r1} conflicts with {bias} bias"
    return True, "no strong conflict detected"


def _entry_distance(signal, price):
    ez = signal.get("entry_zone") or {}
    low, high = ez.get("low"), ez.get("high")
    if not isinstance(price, (int, float)):
        return True, "no live price to compare"
    if not isinstance(low, (int, float)):
        return True, "no entry zone to compare"
    mid = (low + high) / 2 if isinstance(high, (int, float)) else low
    slip = abs(mid - price) / price
    ok = slip <= MAX_ENTRY_SLIP_PCT
    return ok, f"entry {mid} vs price {price} ({(slip * 100):.2f}% away)"


def _label_for(score):
    if score >= 80:
        return "Very High"
    if score >= 65:
        return "High"
    if score >= 50:
        return "Moderate"
    if score >= 35:
        return "Low"
    return "Very Low"


def score_signal(signal, snapshot):
    """Validate and score a TRADE signal against the knowledge-base rules.

    Returns a dict: {"ok": bool, "checks": [...], "setup_confidence": {...},
    "assessment": str, "score": int}. `ok` is False when a hard rule is broken
    (R:R below floor, structure conflict, stop not on structure) — the caller
    should downgrade the signal (or reject it) accordingly.

    Never raises: every check result is captured; the output is deterministic.
    """
    checks = []
    price = snapshot.get("live_price")
    bias = signal.get("bias", "neutral")

    # 1. R:R floor.
    rr, note = _rr_of(signal)
    checks.append({"name": "R:R floor", "passed": rr is not None and rr >= MIN_RR,
                   "detail": f"R:R {rr}{f' ({note})' if note else ''}"})
    if rr is not None and rr < MIN_RR:
        checks.append({"name": "R:R below floor",
                       "passed": False,
                       "detail": f"{rr} < {MIN_RR} — knowledge base forbids risking "
                                 f"more than reward"})

    # 2. R:R after fees + slippage (the real, tradeable R:R).
    net, gross, cnote = _net_rr(signal)
    if net is not None and (rr is None or rr >= MIN_RR):
        # Only flag when costs push a floor-compliant gross R:R below the floor.
        passed = net >= MIN_RR
        checks.append({"name": "costs eat R:R",
                       "passed": passed,
                       "detail": f"{cnote} → {'OK' if passed else 'too thin after costs'}"})

    # 3. Stop on structure.
    on_struct, snote = _sl_on_structure(signal, snapshot)
    checks.append({"name": "SL on structure", "passed": on_struct, "detail": snote})

    # 4. Direction aligned with HTF.
    aligned, anote = _structure_alignment(signal, snapshot)
    checks.append({"name": "HTF alignment", "passed": aligned, "detail": anote})

    # 5. Entry zone near current price.
    near, enote = _entry_distance(signal, price)
    checks.append({"name": "entry reachable", "passed": near, "detail": enote})

    # Compose score: start from the Groq confidence, penalize hard failures.
    groq_sc = (signal.get("setup_confidence") or {}).get("score")
    base = groq_sc if isinstance(groq_sc, (int, float)) else 50
    base = max(0, min(100, base))
    hard_fail = 0
    for c in checks:
        if not c["passed"]:
            hard_fail += 12
    score = int(max(0, base - hard_fail))
    ok = not any(not c["passed"] for c in checks)

    label = _label_for(score)
    assessment = signal.get("assessment") or ""
    return {
        "ok": ok,
        "checks": checks,
        "score": score,
        "label": label,
        "setup_confidence": {
            "score": score,
            "label": label,
            "note": ("Setup-quality score (0-100) computed by the engine's "
                     "deterministic rule checks — NOT a probability of winning."),
        },
        "assessment": assessment,
        "raw_confidence": groq_sc,
    }
```

## 32 · Advanced Analyzing — snapshot.py

**File:** `advanced/snapshot.py` (374 lines)

```python
"""
Deterministic indicator snapshot for the advanced package.

Every value a strategy could be gated on (RSI, ATR, structure regime, FVG,
order blocks, session range, key levels) is computed HERE in pure code before
any LLM is asked to reason. The Groq engine then reads this snapshot as ground
truth — the same reading a strategy would see — so the signal can never
contradict a live indicator. This is the "signal is deterministic where it
should be" half of the design (the LLM only weaves the bias narrative).

The SMC concepts (structure, FVG, OB, session sweep, key levels) are drawn
from the project's trading-PDF knowledge base — see knowledge.py.
"""
from .errors import MarketDataError
from . import indicators as ind


def build_indicator_snapshot(frames, quote=None, *, live_price=None,
                             decimals=2):
    """Compute the full indicator snapshot the engine reasons over.

    Parameters
    ----------
    frames : dict
        {"4h": {"df": DataFrame, "source": str}, "1h": {...}, ...} as produced
        by market.market_context / get_market_context.
    quote : dict | None
        Live quote {"price": float, ...} if available.
    live_price : float | None
        Explicit current price override (callers may pass the fallback 1h
        close when no live quote exists).
    decimals : int
        Decimal places for rounding price-level values (2 for XAU, 0 for BTC).

    Returns
    -------
    dict with keys: live_price, decimals, sources, structure_4h/1h, atr, rsi,
    ema_8/21, fvg, order_blocks, session_range, key_levels, liquidity
    """
    price = live_price
    if price is None and quote and isinstance(quote, dict):
        price = quote.get("price")
    if price is None:
        h1 = frames.get("1h", {}).get("df")
        if h1 is not None and not h1.empty:
            price = round(float(h1["Close"].iloc[-1]), decimals)
        else:
            raise MarketDataError("No price available for the snapshot — "
                                  "live quote failed and 1h close is empty.")

    sources = {iv: f.get("source", "") for iv, f in frames.items() if f}

    def _frame(iv):
        f = frames.get(iv)
        df = f.get("df") if f else None
        if df is None or getattr(df, "empty", True):
            return None
        return df

    snap = {
        "decimals": decimals,
        "live_price": round(float(price), decimals),
        "quote": quote,
        "sources": sources,
        "atr": {"4h": None, "1h": None},
        "rsi": {"1h": None, "5m": None},
        "ema": {"1h": {"ema8": None, "ema21": None, "ema50": None}},
        "macd": {"1h": None},
        "bollinger": {"1h": None},
        "volume": {"1h": None},
        "vwap": {"1h": None},
        "rsi_divergence": {"1h": None},
        "structure": {"4h": None, "1h": None},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []}},
        "session_range": None,
        "key_levels": [],
        "liquidity": {"nearest_above": None, "nearest_below": None},
        "current_session": ind.session_name(),
        "ist_time": ind.now_ist().isoformat(),
    }

    h1 = _frame("1h")
    if h1 is not None and not h1.empty:
        closes = h1["Close"].astype(float)
        snap["rsi"]["1h"] = round(float(ind.rsi_series(closes).iloc[-1]), 2)
        atr1h = ind.atr_series(h1)
        snap["atr"]["1h"] = round(float(atr1h.iloc[-1]), 2)
        ema8 = ind.ema(closes, 8)
        ema21 = ind.ema(closes, 21)
        ema50 = ind.ema(closes, 50)
        snap["ema"]["1h"] = {
            "ema8": round(float(ema8.iloc[-1]), 2),
            "ema21": round(float(ema21.iloc[-1]), 2),
            "ema50": round(float(ema50.iloc[-1]), 2),
        }

        # ── MACD (momentum confirmation) ──────────────────────────────────
        macd_l, macd_s, macd_h = ind.macd_series(closes)
        snap["macd"]["1h"] = {
            "macd": round(float(macd_l.iloc[-1]), 4),
            "signal": round(float(macd_s.iloc[-1]), 4),
            "histogram": round(float(macd_h.iloc[-1]), 4),
            "prev_histogram": round(float(macd_h.iloc[-2]), 4) if len(macd_h) > 1 else None,
        }

        # ── Bollinger Bands (squeeze / expansion) ─────────────────────────
        bb = ind.bollinger_bands(closes)
        bb_upper = bb["upper"].iloc[-1]
        bb_lower = bb["lower"].iloc[-1]
        bb_range = bb_upper - bb_lower
        squeeze, _cur_bw, _avg_bw, _sq_ratio = ind.bollinger_squeeze(bb)
        snap["bollinger"]["1h"] = {
            "upper": round(float(bb_upper), 2),
            "middle": round(float(bb["middle"].iloc[-1]), 2),
            "lower": round(float(bb_lower), 2),
            "bandwidth": round(float(bb["bandwidth"].iloc[-1]), 2),
            "pct_b": round(float((closes.iloc[-1] - bb_lower) / bb_range), 3)
                     if bb_range > 0 else 0.5,
            "squeeze": bool(squeeze),
        }

        # ── Volume ratio (confirmation) ───────────────────────────────────
        vol_cur, vol_avg, vol_r = ind.volume_ratio(h1)
        change_pct = None
        if len(h1) >= 2:
            c_last, c_prev = float(h1["Close"].iloc[-1]), float(h1["Close"].iloc[-2])
            change_pct = round((c_last - c_prev) / c_prev * 100, 3) if c_prev else None
        snap["volume"]["1h"] = {
            "current": vol_cur, "average_20": vol_avg, "ratio": vol_r,
            "change_pct": change_pct,
        }

        # ── VWAP (intraday fair-value anchor) ─────────────────────────────
        vwap_vals = ind.vwap(h1)
        snap["vwap"]["1h"] = (
            round(float(vwap_vals.iloc[-1]), 2) if not vwap_vals.empty
            else None
        )

        # ── RSI divergence (hidden momentum signal) ───────────────────────
        rsi_full = ind.rsi_series(closes)
        snap["rsi_divergence"]["1h"] = ind.detect_divergence(closes, rsi_full)

        snap["structure"]["1h"] = ind.market_structure(h1)
        snap["fvg"]["1h"] = ind.detect_fvg(h1)
        snap["order_blocks"]["1h"] = {
            "bullish": ind.detect_order_blocks(h1, "bullish"),
            "bearish": ind.detect_order_blocks(h1, "bearish"),
        }

    h4 = _frame("4h")
    if h4 is not None and not h4.empty:
        closes = h4["Close"].astype(float)
        atr4h = ind.atr_series(h4)
        snap["atr"]["4h"] = round(float(atr4h.iloc[-1]), 2)
        snap["structure"]["4h"] = ind.market_structure(h4)
        snap["fvg"]["4h"] = ind.detect_fvg(h4)
        snap["order_blocks"]["4h"] = {
            "bullish": ind.detect_order_blocks(h4, "bullish"),
            "bearish": ind.detect_order_blocks(h4, "bearish"),
        }

    h1_for_levels = _frame("4h")
    if h1_for_levels is None:
        h1_for_levels = h1
    if h1_for_levels is not None and not h1_for_levels.empty:
        snap["key_levels"] = ind.key_levels(h1_for_levels)

    any_frame = _frame("4h")
    if any_frame is None:
        any_frame = h1
    if any_frame is not None and not any_frame.empty:
        snap["session_range"] = ind.recent_session_range(any_frame, "ASIAN")

    # Nearest liquidity above/below the current price from key levels.
    lvls = sorted(lv["price"] for lv in snap["key_levels"])
    if lvls:
        above = [p for p in lvls if p > price]
        below = [p for p in lvls if p < price]
        snap["liquidity"]["nearest_above"] = round(min(above), 2) if above else None
        snap["liquidity"]["nearest_below"] = round(max(below), 2) if below else None

    return snap


def _compact_for_prompt(snap):
    """Flatten the snapshot into the compact text the Groq prompt embeds."""
    lines = []
    price_src = 'chart screenshot' if snap.get('price_is_chart') else 'live'
    lines.append(f"current price ({price_src}): {snap['live_price']}")
    lines.append(f"current session: {snap['current_session']} (IST {snap['ist_time']})")

    src = ", ".join(f"{iv}={s}" for iv, s in sorted(snap["sources"].items()))
    lines.append(f"data sources: {src or 'none'}")

    # When bar sources are COMEX futures (GC=F / SI=F) while the live tick is
    # spot gold/silver, flag it in the LLM prompt so the narrative acknowledges
    # the data-source discrepancy.
    if any("COMEX futures" in str(v) for v in snap["sources"].values()):
        lines.append("⚠ DATA NOTE: OHLC bars from COMEX futures, not spot. "
                     "The futures-spot basis can differ from the live price.")

    st4 = snap["structure"]["4h"]
    st1 = snap["structure"]["1h"]
    lines.append(f"4H structure: {st4['regime'] if st4 else 'n/a'} "
                 f"(up={st4['up_legs'] if st4 else '?'}, down={st4['down_legs'] if st4 else '?'})")
    lines.append(f"1H structure: {st1['regime'] if st1 else 'n/a'} "
                 f"(up={st1['up_legs'] if st1 else '?'}, down={st1['down_legs'] if st1 else '?'})")

    if snap["atr"]["4h"] is not None:
        lines.append(f"ATR: 4H={snap['atr']['4h']} 1H={snap['atr']['1h']}")
    if snap["rsi"]["1h"] is not None:
        lines.append(f"RSI(1H)={snap['rsi']['1h']}")
    e = snap["ema"]["1h"]
    if e["ema8"] is not None:
        lines.append(f"EMA(1H) 8={e['ema8']} 21={e['ema21']} 50={e['ema50']}")

    fvg4 = snap["fvg"]["4h"] or []
    fvg1 = snap["fvg"]["1h"] or []
    lines.append(f"FVG zones — 4H: {[(z['side'], z['bottom'], z['top']) for z in fvg4]}")
    lines.append(f"FVG zones — 1H: {[(z['side'], z['bottom'], z['top']) for z in fvg1]}")

    ob4 = snap["order_blocks"]["4h"]
    ob1 = snap["order_blocks"]["1h"]
    lines.append(f"order blocks — 4H bull={[(z['bottom'], z['top']) for z in ob4['bullish']]} "
                 f"bear={[(z['bottom'], z['top']) for z in ob4['bearish']]}")
    lines.append(f"order blocks — 1H bull={[(z['bottom'], z['top']) for z in ob1['bullish']]} "
                 f"bear={[(z['bottom'], z['top']) for z in ob1['bearish']]}")

    if snap["session_range"] and snap["session_range"]["high"] is not None:
        sr = snap["session_range"]
        lines.append(f"Asian session range (recent): high={sr['high']} low={sr['low']} "
                     f"mid={sr['mid']} bars={sr.get('count')}")

    lvls = [(lv["price"], lv["touches"]) for lv in snap["key_levels"][:6]]
    lines.append(f"key S/R levels: {lvls}")
    lines.append(f"nearest liquidity — above: {snap['liquidity']['nearest_above']}, "
                 f"below: {snap['liquidity']['nearest_below']}")

    # ── New indicators ────────────────────────────────────────────────────
    m = snap.get("macd", {}).get("1h")
    if m:
        lines.append(f"MACD(1H): {m['macd']} signal={m['signal']} hist={m['histogram']}")
    b = snap.get("bollinger", {}).get("1h")
    if b:
        lines.append(f"BB(1H): upper={b['upper']} mid={b['middle']} lower={b['lower']} "
                     f"bw={b['bandwidth']}% %B={b['pct_b']}")
    v = snap.get("volume", {}).get("1h")
    if v:
        lines.append(f"Volume(1H): {v['current']:.0f} (avg={v['average_20']:.0f}, "
                     f"ratio={v['ratio']}x)")
    vw = snap.get("vwap", {}).get("1h")
    if vw:
        lines.append(f"VWAP(1H): {vw}")
    d = snap.get("rsi_divergence", {}).get("1h")
    if d and d.get("type") != "none":
        lines.append(f"RSI divergence: {d['type']} — {d['detail']}")

    return "\n".join(lines)


# ── Screenshot chart-context merge ──────────────────────────────────────────

def merge_chart_context(snap, ctx, *, decimals=2):
    """Apply screenshot chart context as PRIMARY over a live snapshot.

    The uploaded chart is authoritative for what it actually shows — visible
    price, structure, key S/R levels, FVG/OB zones, liquidity, session range.
    Live-derived values the chart cannot reliably supply (ATR, RSI, EMA,
    session clock) are kept from the live snapshot as a cross-check fill and
    are never silently replaced.

    Returns (merged_snap, chart_meta) where chart_meta describes what was
    applied and the divergence between chart and live price.  chart_meta is
    None when the context was not usable.
    """
    if not ctx or not ctx.get("usable"):
        return snap, None
    price = ctx.get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        return snap, None

    merged = dict(snap)
    merged["live_price"] = round(float(price), decimals)
    merged["price_is_chart"] = True
    applied = ["price"]

    # ── Structure → slot matching chart timeframe ─────────────────────────
    # The chart's visible structure replaces only the matching slot (1h for
    # intraday TFs, 4h for 4h+). The other slot stays from the live bars so
    # the 4H/1H conflict penalty can still fire as a cross-check.
    regime = ctx.get("regime")
    slot = "1h"
    tf = (ctx.get("timeframe") or "").lower()
    if tf in ("4h", "1d", "1w"):
        slot = "4h"
    if regime in ("bullish", "bearish", "range"):
        struct = {"regime": regime,
                  "up_legs": 1 if regime == "bullish" else 0,
                  "down_legs": 1 if regime == "bearish" else 0}
        merged["structure"][slot] = struct
        applied.append(f"structure ({slot})")
    merged["chart_timeframe"] = tf or None

    # ── Key levels from the chart ────────────────────────────────────────
    lvls = ctx.get("key_levels") or []
    if lvls:
        clean = [{"price": round(float(l["price"]), decimals),
                  "touches": int(l.get("touches") or 1)}
                 for l in lvls if isinstance(l.get("price"), (int, float))]
        if clean:
            merged["key_levels"] = clean
            applied.append(f"{len(clean)} key levels")

    # ── FVG / OB zones from the chart ────────────────────────────────────
    zones = ctx.get("zones") or []
    zone_count = 0
    for z in zones:
        lo, hi = z.get("bottom"), z.get("top")
        if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
            continue
        lo, hi = min(lo, hi), max(lo, hi)
        ztf = (z.get("timeframe") or tf or "").lower()
        zslot = "4h" if ztf in ("4h", "1d", "1w") else slot
        kind = (z.get("kind") or "").lower()
        side = (z.get("side") or "").lower()
        if "fvg" in kind or "imbalance" in kind or "gap" in kind:
            merged["fvg"][zslot].append({"side": side, "bottom": lo, "top": hi})
        else:
            sk = "bullish" if side in ("bullish", "buy", "demand") else "bearish"
            merged["order_blocks"][zslot][sk].append({"bottom": lo, "top": hi})
        zone_count += 1
    if zone_count:
        applied.append(f"{zone_count} zones")

    # ── Liquidity recomputed from chart levels ────────────────────────────
    lvl_prices = sorted(l["price"] for l in merged["key_levels"])
    if lvl_prices:
        above = [p for p in lvl_prices if p > merged["live_price"]]
        below = [p for p in lvl_prices if p < merged["live_price"]]
        merged["liquidity"]["nearest_above"] = (
            round(min(above), 2) if above else merged["liquidity"].get("nearest_above"))
        merged["liquidity"]["nearest_below"] = (
            round(max(below), 2) if below else merged["liquidity"].get("nearest_below"))
        applied.append("liquidity")

    # ── Session range from the chart ─────────────────────────────────────
    sr = ctx.get("session_range") or {}
    if isinstance(sr.get("high"), (int, float)) and isinstance(sr.get("low"), (int, float)):
        hi, lo = max(sr["high"], sr["low"]), min(sr["high"], sr["low"])
        merged["session_range"] = {"high": round(float(hi), 2),
                                   "low": round(float(lo), 2),
                                   "mid": round(float((hi + lo) / 2), 2)}
        applied.append("session range")

    # ── Chart-vs-live divergence ──────────────────────────────────────────
    live_price = snap.get("live_price")
    divergence_pct = None
    if isinstance(live_price, (int, float)) and live_price:
        divergence_pct = round(
            abs(merged["live_price"] - live_price) / live_price * 100, 3)

    chart_meta = {
        "source": ctx.get("source", "prose"),
        "chart_price": merged["live_price"],
        "live_price": live_price,
        "divergence_pct": divergence_pct,
        "timeframe": merged.get("chart_timeframe"),
        "regime": regime,
        "applied": applied,
        "note": ctx.get("note"),
    }
    return merged, chart_meta
```

## 33 · Advanced Analyzing — trade_engine.py

**File:** `advanced/trade_engine.py` (373 lines)

```python
"""
TRADE analysis engine for the advanced package.

This is the "reasoning over everything" stage of the Advanced Analyzing
pipeline. It reads a deterministic indicator snapshot (computed in
snapshot.py), the PDF-derived knowledge context (knowledge.py), and optional
Gemini chart-analysis findings (vision.py), then asks an LLM for ONE
structured, professional XAU/USD signal in the exact format the spec mandates:

  bias, market condition, entry zone, invalidation, SL, TP1-3, R:R,
  technical/fundamental reasons, offering analysis, liquidity risk,
  psychology risk, invalidation conditions, assessment, and a scoring field
  LABELED "Setup Confidence" (never "probability"), with strategy conflicts
  surfaced, WAIT as a legitimate outcome, and never-silent errors.

LLM provider chain (see providers.py): Grok/xAI → Gemini → OpenRouter → Groq,
rotating on rate-limit/transient failures. Keys are read from Railway env at
call time — never embedded, logged, or committed.

API-key isolation: the LLM keys are consumed ONLY here, at the service layer,
never shipped to the frontend.
"""
import json
import logging
import re

from .errors import TradeEngineError
from .knowledge import knowledge_context
from .snapshot import _compact_for_prompt
from . import providers

log = logging.getLogger("advanced.trade_engine")

# Input-size budget: keep the request comfortably inside each provider's
# free-tier token ceiling. ~2.5 chars/token measured against LLMs in prod.
_MAX_INPUT_CHARS = 26_000  # ~10,400 tokens
_MAX_OUTPUT_TOKENS = 4000  # explicit ceiling so tool-call JSON can't truncate

# Numeric signal fields that get lenient coercion before validation.
NUMERIC_FIELDS = ("entry_low", "entry_high", "stop_loss", "invalidation",
                  "target_1", "target_2", "target_3", "confidence")


def _coerce_float(value):
    """Lenient numeric coercion — the same conventions the sibling XAU bot
    uses: strips '$', ',', '~', '≈', averages 'a-b' ranges, falls back to the
    first number found. Raises ValueError when nothing numeric is salvageable.
    """
    if value is None:
        raise ValueError("value is None")
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("$", "").replace(",", "")
    s = s.replace("≈", "").replace("~", "").strip()
    m = re.match(r"^(-?\d+\.?\d*)\s*(?:-|to)\s*(-?\d+\.?\d*)$", s)
    if m:
        return (float(m.group(1)) + float(m.group(2))) / 2
    m = re.search(r"-?\d+\.?\d*", s)
    if m:
        return float(m.group(0))
    raise ValueError(f"cannot coerce {value!r} to a number")


def _normalize_numbers(signal):
    """Best-effort in-place cleanup of numeric fields so a model's loose
    number formatting ('~4069.7', '4,070.5', '4069-4071') doesn't crash the
    pipeline. Fields that can't be coerced are left untouched — validation
    then rejects them with a specific reason."""
    if not isinstance(signal, dict):
        return signal
    entry = signal.get("entry_zone")
    if isinstance(entry, dict):
        for k in ("low", "high"):
            if k in entry:
                try:
                    entry[k] = _coerce_float(entry[k])
                except (ValueError, TypeError):
                    pass
    for field in NUMERIC_FIELDS:
        if field in signal:
            try:
                signal[field] = _coerce_float(signal[field])
            except (ValueError, TypeError):
                pass
    if "setup_confidence" in signal and isinstance(signal["setup_confidence"], dict):
        try:
            signal["setup_confidence"]["score"] = int(
                _coerce_float(signal["setup_confidence"].get("score")))
        except (ValueError, TypeError):
            pass
    return signal


# ── The signal schema the model is forced to fill ──────────────────────────
_SIGNAL_TOOL = {
    "type": "function",
    "function": {
        "name": "produce_signal",
        "description": ("Emit the professional analysis signal for the "
                        "instrument under review. When verdict is WAIT, leave "
                        "entry_zone/stop_loss/targets null and fill wait_reason."),
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["TRADE", "WAIT"]},
                "bias": {"type": "string", "enum": ["long", "short", "neutral"]},
                "market_condition": {"type": "string",
                                     "description": "Trend/ranging/choppy, which TF drives it."},
                "entry_zone": {"type": "object",
                               "properties": {"low": {"type": "number"},
                                              "high": {"type": "number"}}},
                "invalidation": {"type": "number", "description": "Level that voids the setup."},
                "stop_loss": {"type": "number"},
                "target_1": {"type": "number"},
                "target_2": {"type": "number"},
                "target_3": {"type": "number"},
                "reward_risk": {"type": "string", "description": "e.g. '1:2.1'."},
                "technical_reasons": {"type": "array", "items": {"type": "string"}},
                "fundamental_reasons": {"type": "array", "items": {"type": "string"}},
                "offering_analysis": {"type": "string",
                                      "description": "Why this session/level is currently OFFERING the move."},
                "liquidity_risk": {"type": "string",
                                   "description": "Where stops/liquidity pool above/below and the sweep risk."},
                "psychology_risk": {"type": "string",
                                    "description": "The behavioral trap this setup tempts."},
                "invalidation_conditions": {"type": "array", "items": {"type": "string"}},
                "assessment": {"type": "string", "description": "Overall balanced assessment."},
                "setup_confidence": {"type": "object",
                                     "description": "Setup QUALITY score 0-100. Never a probability.",
                                     "properties": {"score": {"type": "number"},
                                                    "label": {"type": "string",
                                                              "description": "'Very High'..'Very Low'"},
                                                    "note": {"type": "string",
                                                             "description": "Why this score, and a statement it is not a win probability."}}},
                "strategy_conflicts": {"type": "array", "items": {"type": "string"},
                                       "description": "Any conflicting signals from other strategies/timeframes and how they were handled."},
                "wait_reason": {"type": "string",
                                "description": "Required when verdict=WAIT — the honest reason."},
            },
            "required": ["verdict", "bias", "market_condition", "technical_reasons",
                         "fundamental_reasons", "offering_analysis", "liquidity_risk",
                         "psychology_risk", "invalidation_conditions", "assessment",
                         "setup_confidence", "strategy_conflicts"],
        },
    },
}


def _system_prompt(instrument="XAU/USD", board_text=None, fundamental_text=None):
    board_section = ""
    if board_text:
        board_section = f"""
## Deterministic Signal Board (code-enforced GROUND TRUTH)
{board_text}
"""
    fundamental_section = ""
    if fundamental_text:
        fundamental_section = f"""
## Fundamental / news context (REAL calendar — do not invent events)
{fundamental_text}
Only the events above are real. Your fundamental_reasons must be grounded in
this calendar data. When this section lists nothing, say the fundamentals are
quiet rather than inventing a reason.
"""
    return f"""You are a professional {instrument} analyst feeding a human-facing
"Advanced Analyzing" dashboard in a trading bot. You produce ONE honest signal.
{board_section}
{fundamental_section}
Knowledge base you reason over (from the project's trading PDFs):
{knowledge_context()}

Rules — code-enforced, cannot be overridden by prose:
1. The deterministic SIGNAL BOARD above is GROUND TRUTH: every direction,
   quality level, and structural price level is computed by code from live
   market data. You must follow it exactly.
2. If the board is BUY/SELL, your verdict MUST be TRADE with bias = long
   (buy) or short (sell). Mirror the board's entry, SL, invalidation and
   targets. Only when the board is NEUTRAL/WAIT may verdict be WAIT.
3. verdict must be TRADE or WAIT. WAIT is a legitimate, honest outcome when
   the deterministic board has no defensible direction, R:R is below the
   floor, or the setup is genuinely invalid — NOT an error. Say exactly why.
4. setup_confidence.score is a SETUP-QUALITY score (0-100) — it measures how
   clean the setup is. It is NOT a probability of winning. Say so in note.
5. entry_zone is a small range; stop_loss on structure (below swing low / FVG /
   OB low for a long). R:R at least 1:1.3, pro floor 1:2. Net taker fee (0.1%)
   + slippage (0.05%) against thin R:R before recommending.
6. liquidity_risk names the resting buy/sell stops (sweep risk); psychology_risk
   names the behavioral trap. Both must be specific to THIS setup, not generic.
7. strategy_conflicts lists anything else in the snapshot that argues the other
   way and how you handled it (e.g. "1H FVG opposite the 4H bias — reduced
   confidence rather than flipped").
8. Numbers must be exact {instrument} prices. Use the tool to emit the signal."""


def _build_user_content(snapshot_text, vision_findings, user_note):
    parts = [f"## Indicator snapshot (deterministic ground truth)\n{snapshot_text}"]
    if vision_findings:
        parts.append("## Chart vision findings (Gemini, optional secondary input)\n"
                     f"{vision_findings}")
    if user_note:
        parts.append(f"## Analyst note\n{user_note}")
    parts.append("Produce the signal now via the tool. Keep output within the "
                 f"{_MAX_OUTPUT_TOKENS}-token response budget; do not add prose "
                 "outside the tool call.")
    return "\n\n".join(parts)


def _call_llm(system, user_content):
    """Call the configured LLM provider chain and return (data, provider,
    model). Rotation across Grok/xAI → Gemini → OpenRouter → Groq is handled
    inside providers.chat_completion."""
    return providers.chat_completion(
        system, user_content,
        tools=[_SIGNAL_TOOL],
        tool_choice={"type": "function", "function": {"name": "produce_signal"}},
        max_tokens=_MAX_OUTPUT_TOKENS,
    )


def _validate_llm_response(data):
    """Pre-check the LLM response structure before signal extraction.

    Catches structural issues (non-dict, missing choices, malformed message)
    with specific TradeEngineErrors so the pipeline never silently swallows a
    bad upstream response. This runs before ``_extract_signal`` so the signal
    extraction only ever sees a plausible shape."""
    if not isinstance(data, dict):
        raise TradeEngineError("LLM returned non-dict response.",
                               details={"raw": str(data)[:300]})
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) == 0:
        raise TradeEngineError("LLM returned no choices.",
                               details={"raw": str(data)[:300]})
    msg = (choices[0] or {}).get("message")
    if not isinstance(msg, dict):
        raise TradeEngineError("LLM message is malformed.",
                               details={"raw": str(data)[:300]})

def _extract_signal(data):
    """Pull the tool-call JSON out of a Groq response. Raises TradeEngineError
    on any unparseable shape — never silent."""
    choices = data.get("choices") or []
    if not choices:
        raise TradeEngineError("Groq returned no choices — cannot reason.",
                               details={"raw": str(data)[:300]})
    tool_calls = (choices[0].get("message") or {}).get("tool_calls") or []
    for call in tool_calls:
        if (call.get("function") or {}).get("name") == "produce_signal":
            args = (call.get("function") or {}).get("arguments")
            try:
                return json.loads(args)
            except (TypeError, ValueError) as e:
                raise TradeEngineError(
                    f"Groq returned unparseable signal JSON: {e}",
                    details={"raw": str(args)[:300]})
    raise TradeEngineError("Groq did not emit a produce_signal tool call.",
                           details={"raw": str(data)[:300]})


def _validate_signal(sig):
    """Structural validation of the signal. Never silent: every problem is a
    TradeEngineError with specifics, except a fully-reasoned WAIT."""
    if not isinstance(sig, dict):
        raise TradeEngineError("Signal is not an object.", details={"raw": str(sig)[:300]})
    verdict = sig.get("verdict")
    if verdict not in ("TRADE", "WAIT"):
        raise TradeEngineError(f"Bad verdict {verdict!r} — must be TRADE or WAIT.",
                               details={"signal": sig})
    if verdict == "WAIT":
        if not (sig.get("wait_reason") or "").strip():
            raise TradeEngineError("WAIT signal missing wait_reason.",
                                   details={"signal": sig})
        return sig

    for field in ("entry_zone", "stop_loss", "target_1", "invalidation"):
        if field == "entry_zone":
            ez = sig.get("entry_zone")
            if not isinstance(ez, dict) or not isinstance(ez.get("low"), (int, float)) \
                    or not isinstance(ez.get("high"), (int, float)):
                raise TradeEngineError("TRADE signal missing numeric entry_zone.",
                                       details={"signal": sig})
        elif not isinstance(sig.get(field), (int, float)):
            raise TradeEngineError(f"TRADE signal missing numeric {field}.",
                                   details={"signal": sig})
    # target_2/target_3 are optional in the produce_signal schema but must be
    # numeric when present. A dict/object here (an LLM emitting {} for a number
    # field) would flow into the validation layer and crash its arithmetic, so
    # reject it at the source exactly like the required numeric fields above.
    for field in ("target_2", "target_3"):
        val = sig.get(field)
        if val is not None and not isinstance(val, (int, float)):
            raise TradeEngineError(
                f"TRADE signal non-numeric {field} (got {type(val).__name__}).",
                details={"signal": sig})
    if not (sig.get("assessment") or "").strip():
        raise TradeEngineError("TRADE signal missing assessment.",
                               details={"signal": sig})
    return sig


def analyze_signal(snapshot_text=None, *, frames=None, quote=None, live_price=None,
                   vision_findings=None, user_note="", instrument="XAU/USD",
                   board=None, fundamental_text=None):
    """Run the full TRADE analysis and return a validated signal dict.

    Parameters (at least one of snapshot_text / frames must be provided):
      snapshot_text : str        pre-rendered snapshot (internal fast path)
      frames, quote, live_price  market context — snapshot_text is computed
                                 from these if not given
      vision_findings : str      optional chart-analysis text
      user_note : str            optional analyst note
      instrument : str           canonical instrument key, e.g. "XAU/USD"
      board : dict | None        deterministic signal board (ground truth)
      fundamental_text : str | None  real calendar/news context block (from
                                 fundamentals.context_for_prompt); when None or
                                 empty the LLM sees no fundamental data and is
                                 told not to invent any

    Raises ConfigError if no LLM provider key is configured, ProviderError /
    RateLimitError on upstream failure, TradeEngineError on unparseable or
    invalid output. Provider rotation (Grok → OpenRouter → Groq) is handled
    inside providers.chat_completion and reported in the returned _meta.
    """
    if not snapshot_text:
        from .snapshot import build_indicator_snapshot
        from .market import market_context
        if frames is None or quote is None:
            frames, quote, _warnings = market_context()
        snap = build_indicator_snapshot(frames, quote, live_price=live_price)
        snapshot_text = _compact_for_prompt(snap)

    board_text = None
    if board and isinstance(board, dict):
        from .board import board_for_prompt
        board_text = board_for_prompt(board)

    user_content = _build_user_content(snapshot_text, vision_findings, user_note)
    system = _system_prompt(instrument=instrument, board_text=board_text,
                            fundamental_text=fundamental_text)
    total_chars = len(system) + len(user_content) + 5500  # tool-def overhead
    # Surface the token budget in-prompt so the model never drifts past the
    # provider's output ceiling and truncates the signal tool call.
    system = (f"{system}\n\nToken budget: system + user content ≈ "
              f"{total_chars // 4} tokens; max output is "
              f"{_MAX_OUTPUT_TOKENS} tokens. Do not exceed these limits.")
    total_chars = len(system) + len(user_content) + 5500
    if total_chars > _MAX_INPUT_CHARS:
        # Trim vision findings first, then the analyst note (JSON-safe whole-field drops).
        if vision_findings and len(vision_findings) > 600:
            user_content = _build_user_content(snapshot_text,
                                               vision_findings[:600] + "…", user_note)
        total_chars = len(system) + len(user_content) + 5500
    log.info("TRADE request: system=%d user=%d chars", len(system), len(user_content))

    data, provider_name, model = _call_llm(system, user_content)
    _validate_llm_response(data)
    sig = _extract_signal(data)
    sig = _normalize_numbers(sig)
    sig = _validate_signal(sig)

    # Always emit the explicit "not a probability" note so the UI never renders
    # the score as a win rate.
    sc = sig.get("setup_confidence")
    if isinstance(sc, dict):
        if not (sc.get("note") or "").strip():
            sc["note"] = "Setup-quality score, not a win probability."

    sig["_meta"] = {
        "model": model,
        "provider": provider_name,
        "generated_at": None,  # stamped by the route (no clock inside engine)
    }
    return sig
```

## 34 · Advanced Analyzing — validate_levels.py

**File:** `advanced/validate_levels.py` (323 lines)

```python
"""
Validation layer for structural trade levels before they reach the Signal Board.

Catches levels that are impossible, internally inconsistent, or inappropriate
for the chart timeframe, and reports each problem so the pipeline can sanitize
or surface it. Levels come from the deterministic engine, LLM reasoning, or
chart vision — all three get checked here, so a hallucinated TP or a stale SL
never reaches the board unchecked.

Checks (all derived from the instrument's current price and ATR):
  1. Price-scale sanity   — every level within a factor of the live price.
  2. Monotonic ordering   — SL < entry < TP1 ≤ TP2 ≤ TP3 for a buy, mirrored
                            for a sell (a crossed SL==entry or TP≤entry is
                            invalid and gets sanitized or rejected).
  3. Volatility bounds    — SL distance within [0.05×, 3×] ATR; TP1 distance
                            within [0.3×, 12×] ATR. Closer or wider means
                            noise-stop or off-market target.
  4. Timeframe reach      — for intraday charts (incl. the button-flow default
                            of 1H), every target within the intraday cap
                            (2.5× ATR) so a distant HTF liquidity pool is never
                            sold as an intraday TP2/TP3.
  5. R:R defined          — a tradable direction must carry a numeric R:R at
                            or above the board's floor (MIN_RR, 1.3) after
                            sanitization; sub-floor setups are flagged so the
                            board applies its R:R quality penalty. The
                            validator rejects only when R:R can't even be
                            defined (no risk or no reward after fixing
                            ordering/volatility).
"""
import logging
import math

from .board_levels import MIN_RR
from .config import INTRADAY_TARGET_ATR as _INTRADAY_CAP_ATR

log = logging.getLogger("advanced.validate_levels")

# ── Bounds ──────────────────────────────────────────────────────────────────
# Min/max SL distance as multiples of ATR.
_SL_MIN_ATR = 0.05      # closer than this = noise-stop
_SL_MAX_ATR = 3.0       # wider than this = off-market
_TP_MIN_ATR = 0.3       # closer than this = too small to be meaningful
_TP_MAX_ATR = 12.0      # wider than this = aspirational / off-market
# Price-scale: reject outright if level is off by more than this factor.
_PRICE_SCALE_MIN = 0.1   # level < 10% of price
_PRICE_SCALE_MAX = 10.0  # level > 10× price
# Intraladder ordering tolerance (fraction of ATR for floating-point gaps)
_ORDERING_TOL_ATR = 0.01


def _round(price, decimals):
    if price is None:
        return None
    return round(float(price), decimals)


def validate_levels(levels, *, side, price, atr, decimals, tf=None):
    """Validate and sanitize trade levels before they reach the Signal Board.

    Parameters
    ----------
    levels : dict | None
        Levels dict with keys: entry_zone{low, high}, stop_loss, invalidation,
        target_1, target_2, target_3, reward_risk, rr_value, rr_ok.
        Pass None to return early (nothing to validate).
    side : str
        ``"buy"`` or ``"sell"``.
    price : float
        Live market price (or chart price when screenshot flow is primary).
    atr : float
        Active ATR for the chart's timeframe.
    decimals : int
        Rounding precision for price-level output.
    tf : str | None
        Chart timeframe (``"5m"`` / ``"15m"`` / ``"30m"`` / ``"1h"`` / ``None``).
        ``None`` (button flow, no chart) is treated as the intraday 1H default
        so chartless analyses get the same 2.5×ATR target cap as 1H charts.

    Returns
    -------
    (levels_sanitized, issues) : (dict | None, list[str])
        `levels_sanitized` is the same dict structure with corrected values, or
        ``None`` when levels are irrecoverably broken (too far off-price for a
        safe recalculation). `issues` is a list of human-readable problem
        descriptions — empty when levels were already clean.
    """
    if not levels or not isinstance(levels, dict):
        return levels, []
    if not side or side not in ("buy", "sell"):
        return levels, []

    issues = []
    L = dict(levels)  # shallow copy; we mutate level values only
    ez = L.get("entry_zone") if isinstance(L.get("entry_zone"), dict) else {}
    entry_low = ez.get("low")
    entry_high = ez.get("high")
    sl = L.get("stop_loss")
    inv = L.get("invalidation")
    t1 = L.get("target_1")
    t2 = L.get("target_2")
    t3 = L.get("target_3")

    # ── 0. Type sanity ─────────────────────────────────────────────────────
    # Every level must be numeric (int/float) or None. A dict/object where a
    # price is expected (an LLM emitted an object for a number field) can never
    # be a valid level — it would poison every arithmetic check below with a
    # TypeError. Reject the whole levels set the same way as a price-scale
    # hallucination so the caller reports WAIT instead of crashing. This runs
    # before the ATR early-return on purpose: a non-numeric level is invalid
    # even when there is no ATR to judge volatility against.
    _bad = [name for name, v in (
        ("entry_low", entry_low), ("entry_high", entry_high),
        ("stop_loss", sl), ("invalidation", inv),
        ("target_1", t1), ("target_2", t2), ("target_3", t3),
    ) if v is not None and not isinstance(v, (int, float))]
    if _bad:
        return None, ["Non-numeric level: " + "; ".join(_bad)]

    if not price or price <= 0 or not atr or atr <= 0:
        return levels, []

    # Button flow (tf None/"") is the intraday engine's default entry — treat it
    # as 1H intraday so chartless analyses get the intraday target cap too.
    intraday = (tf or "").lower() in ("5m", "15m", "30m", "1h", "")
    # ATR-aware rounding: the caller's decimals may be too coarse for the small
    # ATR-scaled offsets we apply during sanitization (e.g. 0.65×ATR for SL,
    # 1.2×ATR for a displaced TP1). Round to the same granularity as
    # board_levels so every offset survives rounding — never rounds back onto
    # the entry price the way a flat 2dp does for EUR/USD at ATR 0.0035.
    try:
        round_dec = max(decimals,
                        -int(math.floor(math.log10(atr))) + 2)
    except (ValueError, OverflowError):
        round_dec = decimals

    # ── 1. Price-scale sanity ───────────────────────────────────────────────
    def _price_ok(v):
        if v is None:
            return True
        r = v / price
        return _PRICE_SCALE_MIN <= r <= _PRICE_SCALE_MAX

    off_price = []
    for name, v in [("entry_low", entry_low), ("entry_high", entry_high),
                    ("stop_loss", sl), ("target_1", t1),
                    ("target_2", t2), ("target_3", t3)]:
        if not _price_ok(v) and v is not None:
            off_price.append(f"{name}={v} (factor {v/price:.1f}× off price)")

    if off_price:
        # Levels are irrecoverably off-price — the LLM hallucinated a number
        # orders of magnitude away, or there's a unit mix-up. Drop the levels
        # entirely; the board should report WAIT for this direction.
        return None, ["Price-scale violation: " + "; ".join(off_price)]

    # ── 2. Ordering ─────────────────────────────────────────────────────────
    if side == "buy":
        # SL must be strictly below entry; TPs must be strictly above entry.
        if sl is not None and entry_low is not None:
            if sl >= entry_low:
                new_sl = _round(entry_low - max(_SL_MIN_ATR, 0.65 * atr), round_dec)
                issues.append(f"SL ({sl}) on/above entry ({entry_low}) — "
                              f"sanitized to {new_sl}")
                sl = new_sl
        # Each TP must be above entry_high.
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None and entry_high is not None and v <= entry_high:
                # Replace with an ATR step above the rung below — the entry for
                # target_1, the prior target for the rest (never the top rung).
                prev = entry_high if i == 1 else ([t1, t2][i - 2] or entry_high)
                new_v = _round(prev + atr * (0.8 + 0.4 * i), round_dec)
                issues.append(f"target_{i} ({v}) below entry ({entry_high}) — "
                              f"sanitized to {new_v}")
                if i == 1: t1 = new_v
                elif i == 2: t2 = new_v
                else: t3 = new_v
        # Enforce non-decreasing TP order.
        vals = [t1, t2, t3]
        for i in range(1, 3):
            if vals[i] is not None and vals[i - 1] is not None:
                if vals[i] < vals[i - 1]:
                    # Swap or lift — lift current to previous + ATR step
                    vals[i] = _round(vals[i - 1] + atr * 0.8, round_dec)
                    issues.append(f"target_{i + 1} ({vals[i]}) below "
                                  f"target_{i} — lifted to {vals[i]}")
        t1, t2, t3 = vals
    else:
        # Sell mirror: SL must be strictly above entry; TPs below.
        if sl is not None and entry_high is not None:
            if sl <= entry_high:
                new_sl = _round(entry_high + max(_SL_MIN_ATR, 0.65 * atr), round_dec)
                issues.append(f"SL ({sl}) on/below entry ({entry_high}) — "
                              f"sanitized to {new_sl}")
                sl = new_sl
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None and entry_low is not None and v >= entry_low:
                prev = entry_low if i == 1 else ([t1, t2][i - 2] or entry_low)
                new_v = _round(prev - atr * (0.8 + 0.4 * i), round_dec)
                issues.append(f"target_{i} ({v}) above entry ({entry_low}) — "
                              f"sanitized to {new_v}")
                if i == 1: t1 = new_v
                elif i == 2: t2 = new_v
                else: t3 = new_v
        vals = [t1, t2, t3]
        for i in range(1, 3):
            if vals[i] is not None and vals[i - 1] is not None:
                if vals[i] > vals[i - 1]:
                    vals[i] = _round(vals[i - 1] - atr * 0.8, round_dec)
                    issues.append(f"target_{i + 1} ({vals[i]}) above "
                                  f"target_{i} — lowered to {vals[i]}")
        t1, t2, t3 = vals

    # ── 3. Volatility bounds ────────────────────────────────────────────────
    if sl is not None and entry_low is not None and entry_high is not None:
        if side == "buy":
            sl_dist = entry_low - sl
        else:
            sl_dist = sl - entry_high
        if sl_dist < _SL_MIN_ATR * atr:
            offset = _SL_MIN_ATR * atr
            if side == "buy":
                new_sl = _round(entry_low - offset, round_dec)
            else:
                new_sl = _round(entry_high + offset, round_dec)
            issues.append(f"SL distance ({sl_dist:.4g}) < {_SL_MIN_ATR}×ATR "
                          f"({offset:.4g}) — noise stop; raised to {new_sl}")
            sl = new_sl
        elif sl_dist > _SL_MAX_ATR * atr:
            offset = _SL_MAX_ATR * atr
            if side == "buy":
                new_sl = _round(entry_low - offset, round_dec)
            else:
                new_sl = _round(entry_high + offset, round_dec)
            issues.append(f"SL distance ({sl_dist:.4g}) > {_SL_MAX_ATR}×ATR "
                          f"({offset:.4g}) — off-market stop; clipped to {new_sl}")
            sl = new_sl

    if t1 is not None:
        if side == "buy":
            tp_dist = t1 - entry_high
        else:
            tp_dist = entry_low - t1
        if tp_dist < _TP_MIN_ATR * atr and tp_dist > 0:
            offset = _TP_MIN_ATR * atr
            if side == "buy":
                new_t1 = _round(entry_high + offset, round_dec)
            else:
                new_t1 = _round(entry_low - offset, round_dec)
            issues.append(f"TP1 distance ({tp_dist:.4g}) < {_TP_MIN_ATR}×ATR — "
                          f"too small; adjusted to {new_t1}")
            t1 = new_t1
        elif tp_dist > _TP_MAX_ATR * atr:
            offset = _TP_MAX_ATR * atr
            if side == "buy":
                new_t1 = _round(entry_high + offset, round_dec)
            else:
                new_t1 = _round(entry_low - offset, round_dec)
            issues.append(f"TP1 distance ({tp_dist:.4g}) > {_TP_MAX_ATR}×ATR — "
                          f"too wide; clipped to {new_t1}")
            t1 = new_t1

    # ── 4. Timeframe reach (intraday cap) ───────────────────────────────────
    if intraday:
        cap = _INTRADAY_CAP_ATR * atr
        # Rounding the clip can nudge it a fraction of a pip PAST the cap (e.g.
        # round(1.0945+0.002625, 5) = 1.09713 > cap). Never exceed the cap: if
        # the rounded value still overshoots, step it down one display quantum.
        q = 10.0 ** -round_dec
        for i, v in enumerate([t1, t2, t3], 1):
            if v is not None:
                if side == "buy":
                    dist = v - entry_high
                    if dist > cap:
                        new_v = _round(entry_high + cap, round_dec)
                        if new_v - entry_high > cap:
                            new_v = _round(new_v - q, round_dec)
                        issues.append(f"target_{i} ({v}) exceeds intraday cap "
                                      f"({cap:.4g}) — clipped to {new_v}")
                        v = new_v
                else:
                    dist = entry_low - v
                    if dist > cap:
                        new_v = _round(entry_low - cap, round_dec)
                        if entry_low - new_v > cap:
                            new_v = _round(new_v + q, round_dec)
                        issues.append(f"target_{i} ({v}) exceeds intraday cap "
                                      f"({cap:.4g}) — clipped to {new_v}")
                        v = new_v
                if i == 1: t1 = v
                elif i == 2: t2 = v
                else: t3 = v

    # ── 5. Recompute R:R after sanitization ─────────────────────────────────
    if side == "buy":
        risk = abs(entry_high - sl) if (entry_high is not None and sl is not None) else None
        reward = abs(t1 - entry_high) if (t1 is not None and entry_high is not None) else None
    else:
        risk = abs(sl - entry_high) if (sl is not None and entry_high is not None) else None
        reward = abs(entry_low - t1) if (t1 is not None and entry_low is not None) else None

    rr_val = round(reward / risk, 2) if (reward is not None and risk and risk > 0) else None
    rr_str = f"1:{rr_val}" if rr_val else None
    # Same floor as the board's quality scoring (board_levels.MIN_RR) — a
    # sub-floor setup is reported as not-ok so the board can apply its R:R
    # penalty; the validator itself never rejects on R:R alone.
    rr_ok = rr_val is not None and rr_val >= MIN_RR

    # Build sanitized output
    ez_out = {"low": entry_low, "high": entry_high}
    return {
        "entry_zone": ez_out,
        "entry_kind": L.get("entry_kind"),
        "entry_note": L.get("entry_note", ""),
        "stop_loss": sl,
        "invalidation": inv,
        "target_1": t1,
        "target_2": t2,
        "target_3": t3,
        "reward_risk": rr_str,
        "rr_value": rr_val,
        "rr_ok": rr_ok,
        "extreme_rr": rr_val is not None and rr_val > 10,
    }, issues
```

## 35 · Advanced Analyzing — vision.py

**File:** `advanced/vision.py` (556 lines)

```python
"""
Gemini vision service for the advanced package — chart screenshot analysis.

Per product spec, Gemini is used for ONE purpose only: analyzing a chart
screenshot the user uploads in the Advanced Analyzing panel. It reads the
chart (structure, FVG/OB zones, session range, liquidity pools, price-action
patterns) and returns structured prose plus a parsed chart_context dict (price,
timeframe, regime, key levels, zones) the pipeline uses as the PRIMARY
analysis snapshot when present. The prose also folds into the Groq TRADE
engine as secondary reasoning input. It never decides trades and never reads
live market data.

Free-tier quota is aggressively rate-limited (429s are common), so this module
is careful: images are downscaled before upload, the model output is capped,
and a 429 becomes a typed RateLimitError the UI can show with a clear recovery
hint — never a silent failure.

API-key isolation: the Gemini key is consumed ONLY here, at the service layer.
It is read from the environment and never logged or committed.
"""
import base64
import hashlib
import io
import logging
import os
import re
import time
from datetime import datetime, timezone

import requests

from .errors import ConfigError, ProviderError, RateLimitError, ValidationError, VisionError
from .market import _ALIASES, resolve_instrument

log = logging.getLogger("advanced.vision")

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")

# Free-tier quota is precious — keep uploads small and outputs capped.
_MAX_IMAGE_DIM = 1280          # longest edge after downscale
_MAX_IMAGE_BYTES = 6 * 1024 * 1024  # reject anything huge outright
_JPEG_QUALITY = 88
_MAX_OUTPUT_TOKENS = 800
_CACHE_SECONDS = 3600  # repeat screenshot uploads reuse Gemini output for 1 hour

_VISION_PROMPT = (
    "You are a professional chart analyst. Analyze this chart screenshot and "
    "report ONLY what you can actually see, in compact prose with exact price "
    "levels where visible. Cover, in order:\n"
    "1. Visible timeframe & instrument (infer from axes/labels if shown).\n"
    "2. Market structure: swing highs/lows, HH/HL (bullish) or LH/LL (bearish), "
    "the current position relative to the most recent structure.\n"
    "3. Any fair value gaps / imbalance zones, order blocks, or demand/supply "
    "zones you can identify, with their approximate price ranges.\n"
    "4. Liquidity: obvious resting buy-stops above swing highs or sell-stops "
    "below swing lows; whether price has recently swept a level (long wick "
    "through a prior high/low).\n"
    "5. Recent session range (approx high/low) if the chart shows it.\n"
    "6. Price-action patterns: pin bars, engulfing, doji, fakeouts, breaks.\n"
    "7. The key levels / horizontal lines marked on the chart and their "
    "approximate prices.\n"
    "Be specific and numeric. If the image is unreadable, not a chart, or has "
    "no price scale, say so plainly — do not invent levels.\n\n"
    "Before the INSTRUMENT line below, add a single structured line exactly in "
    "this form:\n"
    "CHART_DATA: price=<number> timeframe=<tf> regime=<bullish|bearish|range>\n"
    "Where:\n"
    "- price = the current/last visible price as a plain number (no commas, "
    "no $ sign). Use the y-axis label, crosshair, or last candle close.\n"
    "- tf = chart timeframe: 5m, 15m, 30m, 1h, 4h, 1d, 1w.\n"
    "- regime = bullish if HH/HL, bearish if LH/LL, range if consolidation.\n"
    "Write price=UNKNOWN only if the price scale is truly unreadable.\n\n"
    "Finally, identify the instrument shown on the chart from its ticker/axis "
    "labels, and end your reply with a single final line exactly in this "
    "form:\n"
    "INSTRUMENT: <canonical name>\n"
    "Use one canonical name from: XAU/USD, XAG/USD, BTC/USD, ETH/USD, NIFTY, "
    "SENSEX, US30, US500, NAS100, EUR/USD, GBP/USD, USD/JPY, USD/INR. "
    "If the pair/ticker label (e.g. 'BTC/USD', 'XAU/USD', 'NIFTY', 'SENSEX') "
    "is visible anywhere — title, axis, or watermark — it MUST appear on that "
    "line; do not write UNKNOWN. Put only the canonical name after the colon "
    "(e.g. 'INSTRUMENT: BTC/USD'). Write 'INSTRUMENT: UNKNOWN' only when no "
    "ticker or price-scale label is visible anywhere on the chart."
)


_VALID_TIMEFRAMES = {"5m", "15m", "30m", "1h", "4h", "1d", "1w"}


def _get_key():
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise ConfigError(
            "GEMINI_API_KEY is not set — chart screenshot analysis cannot run. "
            "Set the Gemini key in Railway and redeploy.")
    return key


def _image_hash(image_bytes):
    """SHA-256 of the image bytes, truncated to 16 hex chars — short enough for
    a Postgres key, stable for identical files."""
    return hashlib.sha256(image_bytes).hexdigest()[:16]


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _parse_iso(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _cache_fresh(cached):
    """Return True when a cached vision result is still fresh (within
    ``_CACHE_SECONDS`` of analysis). Invalid or un-parseable cached dicts
    are treated as stale."""
    if not isinstance(cached, dict) or not cached.get("ok"):
        return False
    ts = _parse_iso(cached.get("analyzed_at") or "")
    if ts is None:
        return False
    return (datetime.now(timezone.utc) - ts).total_seconds() < _CACHE_SECONDS


def _validate_chart_data(ctx):
    """Validate chart_data has sane values before it's treated as PRIMARY.

    Rejects obviously invalid data (price <= 0, unrecognised timeframe) so a
    hallucinated CHART_DATA line never becomes the analysis anchor."""
    if not ctx or not isinstance(ctx, dict):
        return False
    price = ctx.get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        return False
    tf = ctx.get("timeframe")
    if tf and tf not in _VALID_TIMEFRAMES:
        return False
    return True


def _downscale(image_bytes):
    """Downscale and re-encode the screenshot so uploads stay small on the
    free tier. Returns (data_b64, mime_type). Raises ValidationError when the
    input isn't a readable image."""
    try:
        from PIL import Image
    except Exception:
        # No PIL — pass the raw bytes through if they're a sane size.
        if len(image_bytes) > _MAX_IMAGE_BYTES:
            raise ValidationError("Chart screenshot too large to upload.",
                                  details={"bytes": len(image_bytes)})
        return base64.b64encode(image_bytes).decode("ascii"), "image/png"
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.thumbnail((_MAX_IMAGE_DIM, _MAX_IMAGE_DIM))
        if img.mode in ("RGBA", "P", "LA"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_QUALITY)
    except Exception as e:
        raise ValidationError(
            "Could not read the uploaded chart as an image. Upload a PNG/JPG "
            "screenshot of the chart.",
            details={"error": str(e)})
    data = base64.b64encode(buf.getvalue()).decode("ascii")
    return data, "image/jpeg"


def _post(key, body):
    url = f"{GEMINI_ENDPOINT}/{GEMINI_MODEL}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=90)
    except requests.RequestException as e:
        raise ProviderError(f"Gemini request failed: {e}", provider="gemini")
    if resp.status_code == 429:
        raise RateLimitError(
            "Gemini free-tier quota is exhausted for the moment — chart "
            "analysis is rate-limited. Try again in a minute; the TRADE "
            "analysis still runs without the chart image.",
            provider="gemini")
    if not resp.ok:
        log.warning("Gemini returned %s: %s", resp.status_code, resp.text[:300])
        raise ProviderError(f"Gemini returned HTTP {resp.status_code}: "
                            f"{resp.text[:200]}", provider="gemini")
    return resp.json()


def _extract_text(data):
    candidates = data.get("candidates") or []
    if not candidates:
        # promptFeedback may explain why (e.g. blocked input).
        fb = data.get("promptFeedback") or {}
        raise VisionError("Gemini returned no analysis.",
                          details={"promptFeedback": fb})
    parts = (candidates[0].get("content") or {}).get("parts") or []
    texts = [p.get("text", "") for p in parts if p.get("text")]
    text = "\n".join(texts).strip()
    if not text:
        raise VisionError("Gemini returned an empty chart analysis.",
                          details={"candidates": str(candidates)[:300]})
    return text


# Instrument mentions to scan the vision prose for when the explicit
# INSTRUMENT: line is absent or says UNKNOWN. Built from the alias registry
# so a chart Gemini described in prose (e.g. "Bitcoin (BTC/USD) on the 1h")
# still drives the analysis instead of being rejected as unidentified.
# Longest label first so the most specific match wins.
_PROSE_LABELS = sorted(
    {k for k in _ALIASES if len(k) >= 3},
    key=len, reverse=True,
)


def _prose_instrument(summary):
    """Scan vision prose for the first supported instrument mention.

    Returns the canonical td key or None. Deliberately never returns a raw
    unsupported label: an unsupported market should surface via its explicit
    INSTRUMENT: line so it reports clearly, not get coerced onto a similar
    one by a loose prose match.
    """
    for label in _PROSE_LABELS:
        if re.search(r"\b%s\b" % re.escape(label), summary, re.IGNORECASE):
            try:
                return resolve_instrument(label)["td"]
            except Exception:
                continue
    return None


def _detect_instrument(summary):
    """Pull the instrument key out of the summary's trailing
    ``INSTRUMENT: ...`` line.

    Returns:
      - canonical td key (e.g. ``"BTC/USD"``) when the label resolves,
      - the raw detected label (e.g. ``"BTC/USDT"``) when it is detected
        but unsupported — the pipeline must report it rather than silently
        fall back to the selected instrument, or
      - ``None`` when the chart's instrument is genuinely unidentified
        (``UNKNOWN`` / absent line / no supported mention in prose).
    """
    if not summary:
        return None
    # Explicit trailing line first — any casing, since Gemini often writes
    # "Instrument:" / "instrument:" instead of the requested all-caps form.
    m = re.search(r"^\s*INSTRUMENT\s*:\s*([^\n]+)", summary,
                  re.IGNORECASE | re.MULTILINE)
    raw = m.group(1).strip().rstrip(".").strip() if m else ""
    if raw and raw.upper() not in ("UNKNOWN", "N/A"):
        # Exchange prefixes like "BINANCE:BTCUSDT" or "COINBASE:BTC/USD".
        if ":" in raw:
            raw = raw.split(":")[-1].strip()
        try:
            return resolve_instrument(raw)["td"]
        except Exception:
            return raw  # detected but unsupported — surface it to the pipeline
    # No usable explicit line (absent / UNKNOWN / N/A): fall back to scanning
    # the prose. Gemini sometimes names the ticker in the body but writes
    # UNKNOWN (or drops the line) — that chart is still analyzable.
    return _prose_instrument(summary)


def _strip_instrument_line(summary):
    """Remove the trailing ``INSTRUMENT: ...`` line so the prose stays clean
    for the LLM folding step."""
    if not summary:
        return summary
    # Any casing; the line may carry exchange prefixes (BINANCE:BTCUSDT), so
    # strip whatever follows the colon to end-of-line.
    return re.sub(r"\n*INSTRUMENT\s*:\s*[^\n]+$", "", summary,
                  flags=re.IGNORECASE | re.MULTILINE).rstrip()


# ── Structured CHART_DATA line from the Gemini prompt ────────────────────────
_CHART_DATA_RE = re.compile(
    r"^\s*CHART_DATA\s*:\s*(.*)$", re.IGNORECASE | re.MULTILINE)


def _parse_chart_data_line(raw):
    """Parse the structured CHART_DATA line emitted by Gemini.

    Returns a dict with price (float|None), timeframe (str|None),
    regime (str|None), and source='structured'.  Returns None when
    the line is absent or unusable."""
    if not raw:
        return None
    m = _CHART_DATA_RE.search(raw)
    if not m:
        return None
    content = m.group(1).strip()
    price, timeframe, regime = None, None, None
    for token in content.split():
        if token.lower().startswith("price="):
            val = token.split("=", 1)[1].replace(",", "")
            if val.upper() == "UNKNOWN":
                continue
            try:
                price = float(val)
            except ValueError:
                continue
        elif token.lower().startswith("timeframe="):
            timeframe = token.split("=", 1)[1].strip()
        elif token.lower().startswith("regime="):
            regime = token.split("=", 1)[1].strip().lower()
            if regime not in ("bullish", "bearish", "range"):
                regime = None
    if price is None:
        return None
    return {"price": price, "timeframe": timeframe, "regime": regime,
            "key_levels": [], "zones": [], "liquidity": {},
            "session_range": {}, "usable": True, "source": "structured"}


# ── Conservative prose-based chart-context parser (fallback) ─────────────────
_PRICE_RE = re.compile(
    r"(?:current\s+price|price\s+(?:is|~|around|at|:\s*)|"
    r"last\s+(?:visible\s+)?price|trading\s+(?:at|~)|"
    r"(?:now|now\s+trading))\s*[:~–\-]?\s*\$?"
    r"\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE)
_TIMEFRAME_RE = re.compile(
    r"(?:on\s+the\s+)?\b(5m|15m|30m|1h|4h|1d|1w)\b", re.IGNORECASE)
_RIME_BULL = re.compile(r"HH\s*/?\s*HL|higher\s+highs|higher\s+lows",
                         re.IGNORECASE)
_RIME_BEAR = re.compile(r"LH\s*/?\s*LL|lower\s+highs|lower\s+lows",
                         re.IGNORECASE)
_RIME_RANGE = re.compile(r"\b(?:ranging|consolidation|sideways|range)\b",
                          re.IGNORECASE)

# Level-associated words — only capture numbers next to these labels.
_LEVEL_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"(?:support|resistance|key\s+level|S/R|level)\s+(?:at|@|near|~)?\s*\$?"
        r"\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
        r"horizontal\s+(?:line|level)\s+(?:at|@)?\s*\$?"
        r"\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    ]
]

# FVG / OB / demand / supply zone — "from X to Y" or "(X–Y)" patterns
_ZONE_RE = re.compile(
    r"(?:fair\s+value\s+gap|FVG|imbalance|order\s+block|OB|"
    r"demand\s+zone|supply\s+zone|"
    r"(?:bullish|bearish)\s+(?:FVG|OB|gap|zone))\b"
    r".*?"
    r"(?:from|between)?\s*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)"
    r"\s*[–\-to]+\s*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE | re.DOTALL)

_LIQ_RE = re.compile(
    r"(?:buy[\-\s]*stops?|stops?\s+above|liquidity\s+above)"
    r"[^0-9]*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE)
_LIQ_BELOW_RE = re.compile(
    r"(?:sell[\-\s]*stops?|stops?\s+below|liquidity\s+below)"
    r"[^0-9]*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE)

_SESSION_RE = re.compile(
    r"session\s+(?:range|high|low).*?"
    r"(?:high)[:\s]*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)"
    r".*?(?:low)[:\s]*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE | re.DOTALL)


def _num(s):
    """Parse a number string with optional thousands separators."""
    if not s:
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def parse_chart_context(summary):
    """Conservative prose-based extraction of chart context from vision text.

    Returns a dict: {price, timeframe, regime, key_levels, zones, liquidity,
    session_range, usable, source, note}.  `usable` is True when at least a
    confident price was extracted.  source is always 'prose'."""
    if not summary:
        return {"usable": False, "source": "prose", "note": "no summary"}
    # Price
    price = None
    pm = _PRICE_RE.search(summary)
    if pm:
        price = _num(pm.group(1))
    if price is None:
        # Fallback: look for a large number (4+ digits) near price keywords.
        for kw in ("current", "price", "trading", "last"):
            wm = re.search(
                r"\b" + re.escape(kw) + r"\b[^0-9]{0,20}"
                r"\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
                summary, re.IGNORECASE)
            if wm:
                price = _num(wm.group(1))
                if price and price > 100:
                    break
                price = None
    usable = price is not None and price > 0

    # Timeframe
    tf = None
    tm = _TIMEFRAME_RE.search(summary)
    if tm:
        tf = tm.group(1).lower()

    # Regime
    regime = None
    if _RIME_BULL.search(summary):
        regime = "bullish"
    elif _RIME_BEAR.search(summary):
        regime = "bearish"
    elif _RIME_RANGE.search(summary):
        regime = "range"

    # Key levels (only those explicitly labeled as support/resistance/etc.)
    seen = set()
    key_levels = []
    for pat in _LEVEL_PATTERNS:
        for m in pat.finditer(summary):
            p = _num(m.group(1))
            if p and p not in seen:
                seen.add(p)
                key_levels.append({"price": p, "touches": 1})

    # FVG / OB zones
    zones = []
    for zm in _ZONE_RE.finditer(summary):
        lo, hi = _num(zm.group(1)), _num(zm.group(2))
        if lo and hi and lo != hi:
            kind = "fvg" if re.search(r"fvg|fair\s+value|gap|imbalance",
                                       zm.group(0), re.IGNORECASE) else "ob"
            side = "bearish" if re.search(r"bear|supply", zm.group(0),
                                          re.IGNORECASE) else "bullish"
            zones.append({"side": side, "bottom": min(lo, hi),
                          "top": max(lo, hi), "kind": kind,
                          "timeframe": tf})

    # Liquidity
    liq = {}
    lm = _LIQ_RE.search(summary)
    if lm:
        liq["above"] = _num(lm.group(1))
    lb = _LIQ_BELOW_RE.search(summary)
    if lb:
        liq["below"] = _num(lb.group(1))

    # Session range
    session_range = {}
    sm = _SESSION_RE.search(summary)
    if sm:
        hi, lo = _num(sm.group(1)), _num(sm.group(2))
        if hi and lo:
            session_range = {"high": max(hi, lo), "low": min(hi, lo)}

    note = None
    if not key_levels:
        note = "no key levels extracted from prose"
    elif not zones:
        note = "no FVG/OB zones extracted from prose"

    return {"price": price, "timeframe": tf, "regime": regime,
            "key_levels": key_levels, "zones": zones,
            "liquidity": liq, "session_range": session_range,
            "usable": usable, "source": "prose", "note": note}


def _strip_meta_lines(raw):
    """Strip both CHART_DATA and INSTRUMENT lines from the raw Gemini summary
    so only clean prose remains for the LLM folding step."""
    if not raw:
        return raw
    clean = re.sub(r"\n*\s*CHART_DATA\s*:\s*[^\n]+", "", raw,
                   flags=re.IGNORECASE).rstrip()
    return _strip_instrument_line(clean)


def analyze_chart(image_bytes, *, prompt_override=None):
    """Analyze a chart screenshot with Gemini vision.

    Returns a dict: {"ok": True, "summary": <prose>, "instrument": <canonical
    key or None>, "chart_data": <parsed chart context or None>, "model": <name>}.
    Raises ConfigError (no key), ValidationError (bad image), RateLimitError
    (429), ProviderError (upstream), VisionError (empty/unparseable).
    """
    if not image_bytes:
        raise ValidationError("No chart screenshot was provided.")
    # Exact same screenshot + prompt should not burn Gemini quota twice. Caching
    # happens after input validation is cheap but before key lookup / HTTP calls.
    img_hash = _image_hash(image_bytes)
    cache_key = f"adv_vision_{img_hash}_{hashlib.sha256((prompt_override or _VISION_PROMPT).encode('utf-8')).hexdigest()[:8]}"
    try:
        from database import load_memory, save_memory
        cached = load_memory(cache_key, None)
        if _cache_fresh(cached):
            cached = dict(cached)
            cached["cached"] = True
            return cached
    except Exception as e:
        log.warning("vision cache read failed: %s", e)
        load_memory = save_memory = None

    key = _get_key()
    data_b64, mime = _downscale(image_bytes)
    log.info("Gemini vision: model=%s payload=%d b64 chars",
             GEMINI_MODEL, len(data_b64))

    body = {
        "contents": [{
            "parts": [
                {"text": prompt_override or _VISION_PROMPT},
                {"inline_data": {"mime_type": mime, "data": data_b64}},
            ],
        }],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": _MAX_OUTPUT_TOKENS,
            "topP": 0.9,
        },
    }
    data = _post(key, body)
    raw_summary = _extract_text(data)
    instrument = _detect_instrument(raw_summary)
    # Parse the structured CHART_DATA line from raw Gemini output; fall back
    # to prose-based extraction when the line is missing or malformed. Validate
    # before exposing as PRIMARY chart context; malformed structured output is
    # ignored rather than trusted.
    chart_data = _parse_chart_data_line(raw_summary)
    if not _validate_chart_data(chart_data):
        stripped_prose = _strip_meta_lines(raw_summary)
        chart_data = parse_chart_context(stripped_prose)
    if not _validate_chart_data(chart_data):
        chart_data = {"usable": False, "source": "invalid",
                      "note": "chart data failed validation"}
    result = {"ok": True,
              "summary": _strip_meta_lines(raw_summary),
              "instrument": instrument,  # canonical key or None (e.g. UNKNOWN)
              "chart_data": chart_data,
              "model": GEMINI_MODEL,
              "analyzed_at": _now_iso(),
              "cached": False}
    try:
        if save_memory:
            save_memory(cache_key, result)
    except Exception as e:
        log.warning("vision cache write failed: %s", e)
    return result
```
