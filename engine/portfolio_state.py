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
SIMULATION_OBSERVATION_MODE = True
INSTITUTIONAL_SPREAD_PIPS = 2.0  # Real 2.0 pip spread simulation ($0.20 on 0.01 lots)

def init_portfolio_state_table():
    """Create the portfolio_state table in Railway PostgreSQL if it doesn't exist."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                CREATE TABLE IF NOT EXISTS portfolio_state (
                    account_id          VARCHAR(64) PRIMARY KEY,
                    starting_capital    NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    current_equity      NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    realized_pnl        NUMERIC(16, 2) NOT NULL DEFAULT 0.00,
                    peak_equity         NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    max_drawdown_pct    NUMERIC(8, 4) NOT NULL DEFAULT 0.0000,
                    total_trades        INTEGER NOT NULL DEFAULT 0,
                    wins                INTEGER NOT NULL DEFAULT 0,
                    losses              INTEGER NOT NULL DEFAULT 0,
                    updated_at          TIMESTAMPTZ DEFAULT NOW()
                );
            """)
            # Also create active_execution table if not exists
            cur.execute("""
                CREATE TABLE IF NOT EXISTS active_execution (
                    id                  SERIAL PRIMARY KEY,
                    signal_num          INTEGER,
                    symbol              VARCHAR(16) DEFAULT 'XAUUSD',
                    side                VARCHAR(8),
                    entry_price         NUMERIC(16, 2),
                    stop_loss           NUMERIC(16, 2),
                    take_profit         NUMERIC(16, 2),
                    lot_size            NUMERIC(8, 2) DEFAULT 0.01,
                    status              VARCHAR(16) DEFAULT 'OPEN',
                    break_even_moved    BOOLEAN DEFAULT FALSE,
                    created_at          TIMESTAMPTZ DEFAULT NOW(),
                    closed_at           TIMESTAMPTZ,
                    closed_price        NUMERIC(16, 2),
                    realized_pnl        NUMERIC(16, 2)
                );
            """)
            cur.execute("SELECT COUNT(*) FROM portfolio_state WHERE account_id='PRIMARY_VAULT'")
            if cur.fetchone()[0] == 0:
                cur.execute("""
                    INSERT INTO portfolio_state
                    (account_id, starting_capital, current_equity, realized_pnl, peak_equity, max_drawdown_pct, total_trades, wins, losses)
                    VALUES ('PRIMARY_VAULT', 5000.00, 5000.00, 0.00, 5000.00, 0.00, 0, 0, 0)
                """)
            else:
                # Auto-migrate legacy $1M test account to $5K funded account
                cur.execute("""
                    UPDATE portfolio_state
                    SET starting_capital = 5000.00, current_equity = 5000.00, peak_equity = 5000.00
                    WHERE account_id = 'PRIMARY_VAULT' AND starting_capital > 10000.00
                """)
            log.info("[PortfolioState] $5K Funded Account table initialized successfully.")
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
                    "equity": cur_eq,
                    "balance": cur_eq,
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
        "equity": DEFAULT_STARTING_CAPITAL,
        "balance": DEFAULT_STARTING_CAPITAL,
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
    """Set or reset starting capital (e.g. $5,000.00) for the portfolio."""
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


def record_active_execution(trade_data: dict):
    """Record an active open trade in PostgreSQL."""
    init_portfolio_state_table()
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                UPDATE active_execution SET status = 'SUPERSEDED' WHERE status = 'OPEN';
            """)
            cur.execute("""
                INSERT INTO active_execution
                (signal_num, symbol, side, entry_price, stop_loss, take_profit, lot_size, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'OPEN')
            """, (
                trade_data.get("signal_num", 163),
                trade_data.get("symbol", "XAUUSD"),
                trade_data.get("side", "SELL"),
                trade_data.get("entry_price", 4385.0),
                trade_data.get("stop_loss", 4395.0),
                trade_data.get("take_profit", 4375.38),
                trade_data.get("lot_size", 0.01)
            ))
            log.info("[PortfolioState] Recorded active execution for Signal #%s", trade_data.get("signal_num"))
    except Exception as e:
        log.error("[PortfolioState] record_active_execution error: %s", e)


def get_active_trade_live_pnl() -> dict:
    """Calculate real-time pip and dollar PnL for active trade including spread and auto break-even."""
    init_portfolio_state_table()
    state = get_portfolio_state()
    cur_eq = state.get("current_equity", 5000.0)

    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT id, signal_num, side, entry_price, stop_loss, take_profit, break_even_moved
                FROM active_execution
                WHERE status = 'OPEN'
                ORDER BY id DESC LIMIT 1;
            """)
            row = cur.fetchone()
            if not row:
                return {"has_active_trade": False, "current_equity": cur_eq}

            trade_id, sig_num, side, entry, sl, tp1, be_moved = row
            entry = float(entry)
            sl = float(sl)
            tp1 = float(tp1)
            is_buy = side.upper() == "BUY"

            from engine.free_gold_feed import get_live_gold_spot
            try:
                spot, _ = get_live_gold_spot()
            except Exception:
                spot = entry

            # Raw pips
            raw_pips = (spot - entry) * 10.0 if is_buy else (entry - spot) * 10.0
            # Net pips after institutional spread
            net_pips = raw_pips - INSTITUTIONAL_SPREAD_PIPS
            dollar_pnl = round(net_pips * 0.10, 2)  # 0.01 lot = $0.10 / pip

            # Check Auto Break-Even (When TP1 is reached: 100 pips / $10)
            if not be_moved:
                tp1_hit = (spot >= tp1) if is_buy else (spot <= tp1)
                if tp1_hit:
                    with _pool_conn(commit=True) as (conn2, cur2):
                        cur2.execute("UPDATE active_execution SET stop_loss = %s, break_even_moved = TRUE WHERE id = %s", (entry, trade_id))
                    sl = entry
                    be_moved = True
                    log.info("[PortfolioState] Auto Break-Even triggered for Signal #%s @ $%s", sig_num, entry)
                    from engine.telegram_controller import send_telegram_message
                    send_telegram_message(f"🛡️ <b>AUTO BREAK-EVEN ACTIVATED</b>\nSignal #{sig_num} hit TP1. Stop Loss moved to Entry (${entry:,.2f}). Capital 100% protected.")

            return {
                "has_active_trade": True,
                "trade_id": trade_id,
                "signal_num": sig_num,
                "side": side,
                "entry": entry,
                "spot": spot,
                "sl": sl,
                "tp1": tp1,
                "pips": round(net_pips, 1),
                "dollar_pnl": dollar_pnl,
                "break_even_moved": be_moved,
                "current_equity": cur_eq
            }
    except Exception as e:
        log.error("[PortfolioState] get_active_trade_live_pnl error: %s", e)
        return {"has_active_trade": False, "current_equity": cur_eq}


def update_realized_pnl_dynamic(dollar_pnl: float, was_win: bool = True) -> float:
    """Atomic double-entry ledger realization ($5,000 -> $5,040)."""
    init_portfolio_state_table()
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                UPDATE portfolio_state
                SET current_equity = current_equity + %s,
                    realized_pnl = realized_pnl + %s,
                    peak_equity = GREATEST(peak_equity, current_equity + %s),
                    total_trades = total_trades + 1,
                    wins = wins + (CASE WHEN %s THEN 1 ELSE 0 END),
                    losses = losses + (CASE WHEN %s THEN 0 ELSE 1 END),
                    updated_at = NOW()
                WHERE account_id = 'PRIMARY_VAULT'
                RETURNING current_equity;
            """, (dollar_pnl, dollar_pnl, dollar_pnl, was_win, was_win))
            row = cur.fetchone()
            new_eq = float(row[0]) if row else 5000.0
            log.info("[PortfolioState] Realized PnL $%+.2f committed. New Vault Equity: $%.2f", dollar_pnl, new_eq)
            return new_eq
    except Exception as e:
        log.error("[PortfolioState] update_realized_pnl_dynamic error: %s", e)
        return 5000.0


def close_active_trade_emergency() -> dict:
    """Emergency close active trade and commit realized PnL."""
    telemetry = get_active_trade_live_pnl()
    if not telemetry.get("has_active_trade"):
        return {"closed": False, "error": "No active trade"}

    trade_id = telemetry["trade_id"]
    dollar_pnl = telemetry["dollar_pnl"]
    pips = telemetry["pips"]
    was_win = dollar_pnl >= 0.0

    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                UPDATE active_execution
                SET status = 'CLOSED_EMERGENCY',
                    closed_at = NOW(),
                    closed_price = %s,
                    realized_pnl = %s
                WHERE id = %s;
            """, (telemetry["spot"], dollar_pnl, trade_id))

        new_eq = update_realized_pnl_dynamic(dollar_pnl, was_win)
        return {
            "closed": True,
            "trade_id": trade_id,
            "realized_dollar": dollar_pnl,
            "pips": pips,
            "new_equity": new_eq
        }
    except Exception as e:
        log.error("[PortfolioState] close_active_trade_emergency error: %s", e)
        return {"closed": False, "error": str(e)}

