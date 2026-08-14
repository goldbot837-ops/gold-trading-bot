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
_POOL_MAX = int(os.environ.get("ADV_DB_POOL_MAX", 15))
_POOL = None
_POOL_LOCK = threading.Lock()


def _get_pool():
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                params = _connection_params()
                if "dsn" in params:
                    _POOL = psycopg2.pool.ThreadedConnectionPool(
                        _POOL_MIN, _POOL_MAX,
                        params["dsn"], sslmode=params["sslmode"])
                else:
                    _POOL = psycopg2.pool.ThreadedConnectionPool(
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

_IN_MEMORY_KV_STORE = {}

def save_memory(key: str, value: dict):
    if not isinstance(value, (dict, list, str, int, float, bool, type(None))):
        return
    _IN_MEMORY_KV_STORE[key] = value
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO bot_memory (key, value, updated_at)
                VALUES (%s, %s, NOW())
                ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()
            """, (key, json.dumps(value)))
    except Exception as e:
        pass

def load_memory(key: str, default=None):
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT value FROM bot_memory WHERE key=%s", (key,))
            row = cur.fetchone()
            if row and isinstance(row[0], (dict, list, str, int, float, bool)):
                return row[0]
            return _IN_MEMORY_KV_STORE.get(key, default)
    except Exception as e:
        return _IN_MEMORY_KV_STORE.get(key, default)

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
    try:
        from advanced.config import MIN_RESOLVED_SAMPLE_SIZE
    except Exception:
        MIN_RESOLVED_SAMPLE_SIZE = 5

    window = {
        "today": "NOW() - INTERVAL '24 hours'",
        "week":  "NOW() - INTERVAL '7 days'",
        "month": "NOW() - INTERVAL '30 days'",
        "all":   "'1970-01-01'",
    }.get((period or "all").lower(), "'1970-01-01'")
    out = {
        "period": period or "all",
        "signals": 0, "resolved": 0,
        "wins": 0, "losses": 0, "decided": 0,
        "min_sample": MIN_RESOLVED_SAMPLE_SIZE,
        "sample_sufficient": False,
        "win_rate": None,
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
    wins  = int(counts.get("hit_target", 0)) + int(counts.get("target_partial", 0))
    losses = int(counts.get("hit_sl", 0)) + int(counts.get("stop_hit", 0))
    out["wins"], out["losses"] = wins, losses
    decided = wins + losses
    out["decided"] = decided
    out["sample_sufficient"] = decided >= MIN_RESOLVED_SAMPLE_SIZE
    if out["sample_sufficient"] and decided > 0:
        out["win_rate"] = round(100.0 * wins / decided, 1)
    else:
        out["win_rate"] = None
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
        if outcome in ("hit_target", "target_partial"):
            out["total"]["wins"] += 1
        elif outcome in ("hit_sl", "stop_hit"):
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
