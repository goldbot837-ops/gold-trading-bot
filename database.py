import os
import json
import psycopg2
from datetime import datetime

def get_conn():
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
        return psycopg2.connect(database_url, sslmode="prefer")
    if os.environ.get("PGHOST"):
        return psycopg2.connect(
            host     = os.environ.get("PGHOST", "localhost"),
            port     = os.environ.get("PGPORT", "5432"),
            user     = os.environ.get("PGUSER", "postgres"),
            password = os.environ.get("PGPASSWORD", ""),
            dbname   = os.environ.get("PGDATABASE", "railway"),
        )
    raise RuntimeError(
        "No database configuration found — set DATABASE_URL (or RAILWAY_DATABASE_URL) "
        "in the environment."
    )

def init_db():
    try:
        conn = get_conn()
        cur  = conn.cursor()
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
        conn.commit()
        cur.close()
        conn.close()
        print("[DB] Tables ready.")
    except Exception as e:
        print(f"[DB] init_db error: {e}")

def save_trade(trade_data: dict):
    try:
        conn = get_conn()
        cur  = conn.cursor()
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
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[DB] save_trade error: {e}")

def get_all_trades():
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("SELECT * FROM trades ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        cur.close()
        conn.close()
        return rows
    except Exception as e:
        print(f"[DB] get_all_trades error: {e}")
        return []

def save_memory(key: str, value: dict):
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("""
            INSERT INTO bot_memory (key, value, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()
        """, (key, json.dumps(value)))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[DB] save_memory error: {e}")

def load_memory(key: str, default=None):
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key=%s", (key,))
        row = cur.fetchone()
        cur.close()
        conn.close()
        return row[0] if row else default
    except Exception as e:
        print(f"[DB] load_memory error: {e}")
        return default

def save_episode(ep: dict):
    try:
        conn = get_conn()
        cur  = conn.cursor()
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
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[DB] save_episode error: {e}")

def get_episodes():
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("SELECT * FROM episodes ORDER BY episode_num")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        cur.close()
        conn.close()
        return rows
    except Exception as e:
        print(f"[DB] get_episodes error: {e}")
        return []
