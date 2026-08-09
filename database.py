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

def save_adv_signal(sig: dict):
    """Persist an Advanced Analyzing signal with a sequential signal_num.
    Returns the assigned signal_num, or None on failure (never raises)."""
    try:
        conn = get_conn()
        cur  = conn.cursor()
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
        conn.commit()
        cur.close()
        conn.close()
        return sig_num
    except Exception as e:
        print(f"[DB] save_adv_signal error: {e}")
        return None

def get_adv_signals(limit=20):
    try:
        conn = get_conn()
        cur  = conn.cursor()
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
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        cur.close()
        conn.close()
        return rows
    except Exception as e:
        print(f"[DB] get_adv_signals error: {e}")
        return []

def save_adv_lesson(signal_num: int, outcome: str, notes: str, payload: dict):
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("""
            INSERT INTO adv_lessons (signal_num, outcome, notes, payload)
            VALUES (%s,%s,%s,%s)
        """, (signal_num, outcome, notes, json.dumps(payload, default=str)))
        conn.commit()
        cur.close()
        conn.close()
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
        conn = get_conn()
        cur = conn.cursor()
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
        cur.close()
        conn.close()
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
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("SELECT * FROM adv_lessons ORDER BY id DESC LIMIT %s",
                    (limit,))
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        cur.close()
        conn.close()
        return rows
    except Exception as e:
        print(f"[DB] get_adv_lessons error: {e}")
        return []
