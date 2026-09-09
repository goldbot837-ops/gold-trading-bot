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


# ── Phase 1: Health tables for silent-failure visibility ──────────────────────
def init_health_tables():
    """Create error_log and heartbeat tables for Phase 1 visibility.
    Called once at startup — idempotent (CREATE IF NOT EXISTS)."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                CREATE TABLE IF NOT EXISTS error_log (
                    id            SERIAL PRIMARY KEY,
                    module        TEXT,
                    function_name TEXT,
                    error_type    TEXT,
                    error_message TEXT,
                    severity      TEXT DEFAULT 'error',
                    created_at    TIMESTAMP DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS heartbeat (
                    id         SERIAL PRIMARY KEY,
                    agent_name TEXT UNIQUE,
                    last_seen  TIMESTAMP DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_error_log_created
                    ON error_log (created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_error_log_module
                    ON error_log (module);
            """)
        print("[DB] Health tables ready.")
    except Exception as e:
        print(f"[DB] init_health_tables error: {e}")
