"""
Dashboard repository layer — centralized database access for dashboard routes.

Extracts the repeated get_conn()/cur.execute()/cur.close(); conn.close()
pattern into reusable functions. Each function owns its connection lifecycle
and returns plain dicts/lists (no ORM, no psycopg2 objects leak to routes).
"""

import json
from database import _pool_conn, get_conn


# ── bot_memory reads (most common pattern) ───────────────────────────────────

def load_memory(key: str, default=None):
    """Read a JSONB value from bot_memory by key."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT value FROM bot_memory WHERE key=%s", (key,))
            row = cur.fetchone()
            if row and isinstance(row[0], (dict, list)):
                return row[0]
            return default if default is not None else {}
    except Exception:
        return default if default is not None else {}


def save_memory(key: str, value):
    """Upsert a JSONB value into bot_memory."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO bot_memory (key, value, updated_at)
                VALUES (%s, %s, NOW())
                ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()
            """, (key, json.dumps(value)))
        return True
    except Exception:
        return False


# ── High-frequency dashboard reads ───────────────────────────────────────────

def get_open_positions() -> dict:
    return load_memory("open_positions", {})


def get_paused_strategies() -> dict:
    return load_memory("paused_strategies", {})


def get_self_imposed_rules() -> dict:
    return load_memory("self_imposed_rules", {})


def get_circuit_breaker_state() -> dict:
    return load_memory("circuit_breaker", {})


def get_recent_trades(limit: int = 50) -> list:
    """Recent closed trades, newest first."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT trade_id, side, open_price, close_price, pnl,
                       close_reason, market_conditions, created_at
                FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                ORDER BY id DESC LIMIT %s
            """, (limit,))
            return [dict(zip(
                ["trade_id", "side", "open_price", "close_price", "pnl",
                 "close_reason", "market_conditions", "created_at"],
                row
            )) for row in cur.fetchall()]
    except Exception:
        return []


def get_all_closed_trades() -> list:
    """All closed trades with PnL."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT trade_id, side, open_price, close_price, pnl,
                       close_reason, market_conditions, created_at
                FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                ORDER BY id DESC
            """)
            return [dict(zip(
                ["trade_id", "side", "open_price", "close_price", "pnl",
                 "close_reason", "market_conditions", "created_at"],
                row
            )) for row in cur.fetchall()]
    except Exception:
        return []


def get_strategy_trade_stats() -> dict:
    """Per-strategy trade statistics from closed trades."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT market_conditions, pnl
                FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            """)
            stats = {}
            for mc, pnl in cur.fetchall():
                strat = (mc or {}).get("strategy", "unknown")
                if strat not in stats:
                    stats[strat] = {"trades": 0, "wins": 0, "losses": 0, "total_pnl": 0.0}
                stats[strat]["trades"] += 1
                stats[strat]["total_pnl"] += pnl
                if pnl >= 0:
                    stats[strat]["wins"] += 1
                else:
                    stats[strat]["losses"] += 1
            return stats
    except Exception:
        return {}


def get_today_pnl() -> list:
    """PnL values for trades closed today (UTC)."""
    try:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date()
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT pnl FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                AND created_at::date = %s
            """, (today,))
            return [r[0] for r in cur.fetchall()]
    except Exception:
        return []


def get_week_pnl() -> list:
    """PnL values for trades closed this week (UTC)."""
    try:
        from datetime import datetime, timedelta, timezone
        today = datetime.now(timezone.utc).date()
        week_start = today - timedelta(days=today.weekday())
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT pnl FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                AND created_at::date >= %s
            """, (week_start,))
            return [r[0] for r in cur.fetchall()]
    except Exception:
        return []


def get_trade_range() -> tuple:
    """Best and worst trades ever."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT MAX(pnl), MIN(pnl) FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            """)
            row = cur.fetchone()
            return (row[0] or 0, row[1] or 0) if row else (0, 0)
    except Exception:
        return (0, 0)


def get_equity_curve() -> list:
    """Running equity curve from chronological closed trades."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT pnl FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                ORDER BY close_time ASC NULLS LAST, created_at ASC
            """)
            pnls = [r[0] for r in cur.fetchall()]
            if not pnls:
                return [5000.0]
            from config import STARTING_CAPITAL_USD
            curve = [STARTING_CAPITAL_USD]
            running = STARTING_CAPITAL_USD
            for p in pnls:
                running += p
                curve.append(round(running, 2))
            return curve[-200:] if len(curve) > 200 else curve
    except Exception:
        return [5000.0]


def get_ml_readiness() -> dict:
    """Count of feature-complete vs total closed trades for ML readiness."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT count(*) FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                AND market_conditions ? 'dxy_change'
            """)
            feature_complete = cur.fetchone()[0]
            cur.execute("""
                SELECT count(*) FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            """)
            total = cur.fetchone()[0]
            return {"feature_complete": feature_complete, "total": total}
    except Exception:
        return {"feature_complete": 0, "total": 0}


def update_open_position(pos_id: str, new_sl=None, new_tp=None) -> dict:
    """Update SL/TP for an open position in the database."""
    positions = get_open_positions()
    if pos_id not in positions:
        return {"ok": False, "error": "position not found"}
    if new_sl is not None:
        positions[pos_id]["stop_loss"] = float(new_sl)
    if new_tp is not None:
        positions[pos_id]["take_profit"] = float(new_tp)
    save_memory("open_positions", positions)
    return {
        "ok": True, "sl": positions[pos_id]["stop_loss"],
        "tp": positions[pos_id]["take_profit"],
    }


def remove_open_position(pos_id: str) -> bool:
    """Remove a position from open_positions in the database."""
    positions = get_open_positions()
    if pos_id in positions:
        del positions[pos_id]
        save_memory("open_positions", positions)
        return True
    return False
