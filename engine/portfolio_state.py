"""
Portfolio State & Dynamic Equity Engine for GoldBot.

Provides a unified single source of truth for:
1. Live Account Equity & Starting Capital (stored permanently in Railway PostgreSQL).
2. Exact Dollar P&L synchronization when trade outcomes occur (TP1/2/3 hits, SL hit, manual exit).
3. Deterministic position sizing and dollar value calculation ($ risk, $ rewards) for all signal levels.
"""

import os
import json
import logging
from datetime import datetime, timezone
from typing import Dict, Any, Optional, Tuple

from database import _pool_conn

log = logging.getLogger("engine.portfolio_state")

DEFAULT_STARTING_CAPITAL = float(os.environ.get("STARTING_CAPITAL_USD", 5000.0))
DEFAULT_RISK_PER_TRADE_PCT = float(os.environ.get("RISK_PER_TRADE_PCT", 0.0075))  # 0.75% max risk ($37.50 on $5K)
DEFAULT_LOT_SIZE = 0.01  # Strictly locked to 0.01 micro-lot (1.0 oz) for $5K account preservation

# In-memory fallback dictionary for offline or local test runs
_in_memory_state = {}

def init_portfolio_state_table():
    """Create the portfolio_state table in Railway PostgreSQL if it doesn't exist."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                CREATE TABLE IF NOT EXISTS portfolio_state (
                    account_id          VARCHAR(64) PRIMARY KEY,
                    starting_capital    NUMERIC(16, 2) NOT NULL DEFAULT 1000000.00,
                    current_equity      NUMERIC(16, 2) NOT NULL DEFAULT 1000000.00,
                    realized_pnl        NUMERIC(16, 2) NOT NULL DEFAULT 0.00,
                    peak_equity         NUMERIC(16, 2) NOT NULL DEFAULT 1000000.00,
                    max_drawdown_pct    NUMERIC(8, 4) NOT NULL DEFAULT 0.0000,
                    total_trades        INTEGER NOT NULL DEFAULT 0,
                    wins                INTEGER NOT NULL DEFAULT 0,
                    losses              INTEGER NOT NULL DEFAULT 0,
                    updated_at          TIMESTAMPTZ DEFAULT NOW()
                );
            """)
            cur.execute("SELECT COUNT(*) FROM portfolio_state WHERE account_id='PRIMARY_VAULT'")
            if cur.fetchone()[0] == 0:
                cur.execute("""
                    INSERT INTO portfolio_state
                    (account_id, starting_capital, current_equity, realized_pnl, peak_equity, max_drawdown_pct, total_trades, wins, losses)
                    VALUES ('PRIMARY_VAULT', %s, %s, 0.00, %s, 0.00, 0, 0, 0)
                """, (DEFAULT_STARTING_CAPITAL, DEFAULT_STARTING_CAPITAL, DEFAULT_STARTING_CAPITAL))
            log.info("[PortfolioState] Table initialized successfully.")
    except Exception as e:
        log.error("[PortfolioState] init_portfolio_state_table error: %s", e)


def get_portfolio_state(account_id: str = "PRIMARY_VAULT") -> Dict[str, Any]:
    """Retrieve the live portfolio equity, starting capital, and P&L metrics."""
    init_portfolio_state_table()
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT starting_capital, current_equity, realized_pnl, peak_equity,
                       max_drawdown_pct, total_trades, wins, losses, updated_at
                FROM portfolio_state
                WHERE account_id = %s
            """, (account_id,))
            row = cur.fetchone()
            if row:
                start_cap = float(row[0])
                cur_eq = float(row[1])
                realized = float(row[2])
                peak = float(row[3])
                dd = float(row[4])
                trades = int(row[5])
                wins = int(row[6])
                losses = int(row[7])
                updated = row[8].isoformat() if row[8] else None

                win_rate = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
                state_dict = {
                    "account_id": account_id,
                    "starting_capital": start_cap,
                    "current_equity": cur_eq,
                    "portfolio_value": cur_eq,
                    "realized_pnl": realized,
                    "total_pnl": realized,
                    "return_pct": round(((cur_eq - start_cap) / start_cap) * 100.0, 2) if start_cap > 0 else 0.0,
                    "peak_equity": peak,
                    "drawdown_pct": dd,
                    "total_trades": trades,
                    "wins": wins,
                    "losses": losses,
                    "win_rate_pct": win_rate,
                    "win_rate": round(win_rate / 100.0, 3),
                    "updated_at": updated
                }
                _in_memory_state[account_id] = state_dict
                return state_dict
    except Exception as e:
        log.warning("[PortfolioState] Failed reading state from DB: %s. Using in-memory fallback.", e)

    if account_id in _in_memory_state:
        return _in_memory_state[account_id]

    state_dict = {
        "account_id": account_id,
        "starting_capital": DEFAULT_STARTING_CAPITAL,
        "current_equity": DEFAULT_STARTING_CAPITAL,
        "portfolio_value": DEFAULT_STARTING_CAPITAL,
        "realized_pnl": 0.0,
        "total_pnl": 0.0,
        "return_pct": 0.0,
        "peak_equity": DEFAULT_STARTING_CAPITAL,
        "drawdown_pct": 0.0,
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate_pct": 0.0,
        "win_rate": 0.0,
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    _in_memory_state[account_id] = state_dict
    return state_dict


def set_starting_capital(capital_usd: float, account_id: str = "PRIMARY_VAULT") -> Dict[str, Any]:
    """Set or reset starting capital (e.g. $1,000,000) for the portfolio."""
    init_portfolio_state_table()
    capital_usd = round(max(100.0, float(capital_usd)), 2)
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                UPDATE portfolio_state
                SET starting_capital = %s,
                    current_equity = %s,
                    realized_pnl = 0.00,
                    peak_equity = %s,
                    max_drawdown_pct = 0.00,
                    total_trades = 0,
                    wins = 0,
                    losses = 0,
                    updated_at = NOW()
                WHERE account_id = %s
            """, (capital_usd, capital_usd, capital_usd, account_id))
            log.info("[PortfolioState] Starting capital updated to $%s for %s", capital_usd, account_id)
    except Exception as e:
        log.error("[PortfolioState] set_starting_capital DB error: %s", e)

    _in_memory_state[account_id] = {
        "account_id": account_id,
        "starting_capital": capital_usd,
        "current_equity": capital_usd,
        "portfolio_value": capital_usd,
        "realized_pnl": 0.0,
        "total_pnl": 0.0,
        "return_pct": 0.0,
        "peak_equity": capital_usd,
        "drawdown_pct": 0.0,
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate_pct": 0.0,
        "win_rate": 0.0,
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    return _in_memory_state[account_id]


def record_realized_trade_pnl(pnl_dollar: float, is_win: Optional[bool] = None,
                              account_id: str = "PRIMARY_VAULT") -> Dict[str, Any]:
    """
    Record a realized dollar P&L (profit or loss) directly into live portfolio equity.
    Updates current_equity, peak_equity, drawdown, and win/loss tallies.
    """
    init_portfolio_state_table()
    pnl = round(float(pnl_dollar), 2)
    if is_win is None:
        is_win = pnl > 0

    db_success = False
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                SELECT starting_capital, current_equity, realized_pnl, peak_equity,
                       max_drawdown_pct, total_trades, wins, losses
                FROM portfolio_state
                WHERE account_id = %s
                FOR UPDATE
            """, (account_id,))
            row = cur.fetchone()
            if not row:
                start_cap = DEFAULT_STARTING_CAPITAL
                cur_eq = start_cap
                realized = 0.0
                peak = start_cap
                trades, wins, losses = 0, 0, 0
            else:
                start_cap = float(row[0])
                cur_eq = float(row[1])
                realized = float(row[2])
                peak = float(row[3])
                trades = int(row[5])
                wins = int(row[6])
                losses = int(row[7])

            new_equity = round(max(0.0, cur_eq + pnl), 2)
            new_realized = round(realized + pnl, 2)
            new_peak = round(max(peak, new_equity), 2)
            dd = round(((new_peak - new_equity) / new_peak) * 100.0, 4) if new_peak > 0 else 0.0

            trades += 1
            if is_win:
                wins += 1
            else:
                losses += 1

            cur.execute("""
                INSERT INTO portfolio_state
                (account_id, starting_capital, current_equity, realized_pnl, peak_equity, max_drawdown_pct, total_trades, wins, losses, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (account_id) DO UPDATE SET
                    current_equity = EXCLUDED.current_equity,
                    realized_pnl = EXCLUDED.realized_pnl,
                    peak_equity = EXCLUDED.peak_equity,
                    max_drawdown_pct = EXCLUDED.max_drawdown_pct,
                    total_trades = EXCLUDED.total_trades,
                    wins = EXCLUDED.wins,
                    losses = EXCLUDED.losses,
                    updated_at = NOW()
            """, (account_id, start_cap, new_equity, new_realized, new_peak, dd, trades, wins, losses))

            log.info("[PortfolioState] Recorded PnL: $%+0.2f -> New Equity: $%0.2f (Trades: %d)", pnl, new_equity, trades)
            db_success = True
    except Exception as e:
        log.error("[PortfolioState] record_realized_trade_pnl error: %s", e)

    # In-memory update
    cur_state = _in_memory_state.get(account_id) or get_portfolio_state(account_id)
    start_cap = cur_state.get("starting_capital", DEFAULT_STARTING_CAPITAL)
    cur_eq = cur_state.get("current_equity", start_cap)
    realized = cur_state.get("realized_pnl", 0.0)
    peak = cur_state.get("peak_equity", start_cap)
    trades = cur_state.get("total_trades", 0)
    wins = cur_state.get("wins", 0)
    losses = cur_state.get("losses", 0)

    new_equity = round(max(0.0, cur_eq + pnl), 2)
    new_realized = round(realized + pnl, 2)
    new_peak = round(max(peak, new_equity), 2)
    dd = round(((new_peak - new_equity) / new_peak) * 100.0, 4) if new_peak > 0 else 0.0
    trades += 1
    if is_win:
        wins += 1
    else:
        losses += 1

    win_rate = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
    _in_memory_state[account_id] = {
        "account_id": account_id,
        "starting_capital": start_cap,
        "current_equity": new_equity,
        "portfolio_value": new_equity,
        "realized_pnl": new_realized,
        "total_pnl": new_realized,
        "return_pct": round(((new_equity - start_cap) / start_cap) * 100.0, 2) if start_cap > 0 else 0.0,
        "peak_equity": new_peak,
        "drawdown_pct": dd,
        "total_trades": trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate,
        "win_rate": round(win_rate / 100.0, 3),
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

    return _in_memory_state[account_id]


def calculate_signal_dollar_values(
    entry_price: float,
    stop_loss: float,
    tp1: float,
    tp2: float,
    tp3: float,
    side: str = "BUY",
    equity: Optional[float] = None,
    risk_pct: float = DEFAULT_RISK_PER_TRADE_PCT
) -> Dict[str, Any]:
    """
    Calculate the exact position size, points distance, and dollar values ($ Loss / $ Gain)
    for every level on the Signal Board based on active account equity.
    
    Standard Contract Specification:
    1 Standard Gold Lot = 100 Troy Ounces.
    A $1.00 move on 1 lot = $100.00 P&L.
    """
    if equity is None:
        state = get_portfolio_state()
        equity = state.get("current_equity", DEFAULT_STARTING_CAPITAL)

    equity = max(100.0, float(equity))
    risk_pct = max(0.001, min(0.10, float(risk_pct)))

    entry = float(entry_price) if entry_price else 2865.0
    sl = float(stop_loss) if stop_loss else (entry - 10.0 if side.upper() == "BUY" else entry + 10.0)
    
    sl_dist = abs(entry - sl)
    if sl_dist < 0.20:
        sl_dist = 5.0

    # For $5,000 funded account: lot size is strictly locked to 0.01 micro-lot (1.0 troy oz)
    lots = DEFAULT_LOT_SIZE
    total_ounces = lots * 100.0  # 0.01 * 100 = 1.0 troy ounce ($0.10/pip, $1.00/point)
    target_risk_dollars = round(sl_dist * total_ounces, 2)

    sl_dollar = -target_risk_dollars
    sl_points = -sl_dist

    tp1_price = float(tp1) if tp1 else (entry + sl_dist if side.upper() == "BUY" else entry - sl_dist)
    tp2_price = float(tp2) if tp2 else (entry + (sl_dist * 2.0) if side.upper() == "BUY" else entry - (sl_dist * 2.0))
    tp3_price = float(tp3) if tp3 else (entry + (sl_dist * 4.0) if side.upper() == "BUY" else entry - (sl_dist * 4.0))

    tp1_dist = abs(tp1_price - entry)
    tp2_dist = abs(tp2_price - entry)
    tp3_dist = abs(tp3_price - entry)

    tp1_dollar = round(tp1_dist * total_ounces, 2)
    tp2_dollar = round(tp2_dist * total_ounces, 2)
    tp3_dollar = round(tp3_dist * total_ounces, 2)

    return {
        "account_equity": equity,
        "risk_pct": round(risk_pct * 100.0, 1),
        "target_risk_dollars": target_risk_dollars,
        "lots": lots,
        "ounces": round(total_ounces, 1),
        "sl_points": round(sl_points, 2),
        "sl_dollar": sl_dollar,
        "sl_dollar_formatted": f"-${abs(sl_dollar):,.2f}",
        "sl_summary": f"-${abs(sl_dollar):,.2f} (-{risk_pct*100.0:.1f}%)",
        "tp1_points": round(tp1_dist, 2),
        "tp1_dollar": tp1_dollar,
        "tp1_dollar_formatted": f"+${tp1_dollar:,.2f}",
        "tp1_summary": f"+${tp1_dollar:,.2f} (+{(tp1_dollar/equity)*100.0:.1f}%)",
        "tp2_points": round(tp2_dist, 2),
        "tp2_dollar": tp2_dollar,
        "tp2_dollar_formatted": f"+${tp2_dollar:,.2f}",
        "tp2_summary": f"+${tp2_dollar:,.2f} (+{(tp2_dollar/equity)*100.0:.1f}%)",
        "tp3_points": round(tp3_dist, 2),
        "tp3_dollar": tp3_dollar,
        "tp3_dollar_formatted": f"+${tp3_dollar:,.2f}",
        "tp3_summary": f"+${tp3_dollar:,.2f} (+{(tp3_dollar/equity)*100.0:.1f}%)",
    }
