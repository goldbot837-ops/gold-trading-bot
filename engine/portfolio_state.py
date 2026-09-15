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
DEFAULT_RISK_PER_TRADE_PCT = float(os.environ.get("RISK_PER_TRADE_PCT", 0.0050))  # 0.50% max risk ($25.00 on $5K)
DEFAULT_LOT_SIZE = 0.01  # Strictly locked to 0.01 micro-lot (1.0 oz) for $5K account preservation

# =========================================================================
# OPERATION LEGIONSHIELD: CONSTANTS & RULES
# =========================================================================
LEGION_STARTING_CAPITAL = 5000.00
LEGION_PHASE_1_TARGET = 5400.00   # +$400 profit target (8%)
LEGION_PHASE_2_TARGET = 5250.00   # +$250 profit target (5%)
LEGION_DAILY_LOSS_LIMIT = 200.00  # $200.00 prop daily loss limit (4%)
LEGION_MAX_TOTAL_LOSS = 500.00    # $500.00 max total loss (hard floor at $4,500.00)
LEGION_QUALIFYING_DAY_PROFIT = 25.00 # Minimum realized profit for qualifying day
LEGION_PHASE_1_QUALIFYING_DAYS = 3
LEGION_PHASE_2_QUALIFYING_DAYS = 3
LEGION_MASTER_QUALIFYING_DAYS = 5
LEGION_PROFIT_SPLIT_PCT = 0.80    # 80% to trader
LEGION_MIN_PAYOUT_USD = 100.00
LEGION_INACTIVITY_MAX_DAYS = 30

# Guardian Protocol (User's Personal Risk Shield)
GUARDIAN_MAX_RISK_PER_TRADE = 25.00 # $25.00 max risk per trade (0.50%)
GUARDIAN_MAX_DAILY_TRADES = 3      # Maximum 3 trades per day
GUARDIAN_DAILY_LOSS_LIMIT = 75.00  # -$75.00 daily circuit breaker (leaves $125 buffer before Legion limit)

# In-memory fallback dictionaries for offline or local test runs
_in_memory_state = {}
_in_memory_cycles = {}
_in_memory_qualifying_days = {}
SIMULATION_OBSERVATION_MODE = True
INSTITUTIONAL_SPREAD_PIPS = 2.0  # Real 2.0 pip spread simulation ($0.20 on 0.01 lots)

def init_portfolio_state_table():
    """Create portfolio_state and challenge_cycles tables in Railway PostgreSQL if they don't exist."""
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
            # Create challenge_cycles table for Operation LegionShield multi-cycle tracking
            cur.execute("""
                CREATE TABLE IF NOT EXISTS challenge_cycles (
                    cycle_id            SERIAL PRIMARY KEY,
                    cycle_number        INTEGER NOT NULL,
                    stage               VARCHAR(32) NOT NULL DEFAULT 'PHASE_1',
                    status              VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
                    starting_capital    NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    current_equity      NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    target_equity       NUMERIC(16, 2) NOT NULL DEFAULT 5400.00,
                    realized_pnl        NUMERIC(16, 2) NOT NULL DEFAULT 0.00,
                    peak_equity         NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    max_drawdown_pct    NUMERIC(8, 4) NOT NULL DEFAULT 0.0000,
                    total_trades        INTEGER NOT NULL DEFAULT 0,
                    wins                INTEGER NOT NULL DEFAULT 0,
                    losses              INTEGER NOT NULL DEFAULT 0,
                    qualifying_days     INTEGER NOT NULL DEFAULT 0,
                    day_start_equity    NUMERIC(16, 2) NOT NULL DEFAULT 5000.00,
                    today_realized_pnl  NUMERIC(16, 2) NOT NULL DEFAULT 0.00,
                    today_trade_count   INTEGER NOT NULL DEFAULT 0,
                    last_trade_date     DATE,
                    all_time_payouts    NUMERIC(16, 2) NOT NULL DEFAULT 0.00,
                    started_at          TIMESTAMPTZ DEFAULT NOW(),
                    archived_at         TIMESTAMPTZ,
                    end_reason          VARCHAR(64)
                );
            """)
            # Create cycle_qualifying_days table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cycle_qualifying_days (
                    id                  SERIAL PRIMARY KEY,
                    cycle_id            INTEGER,
                    calendar_date       DATE NOT NULL,
                    daily_realized_pnl  NUMERIC(16, 2) NOT NULL DEFAULT 0.00,
                    trade_count         INTEGER NOT NULL DEFAULT 0,
                    is_qualifying       BOOLEAN DEFAULT FALSE,
                    created_at          TIMESTAMPTZ DEFAULT NOW(),
                    CONSTRAINT uq_cycle_date UNIQUE(cycle_id, calendar_date)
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
            log.info("[PortfolioState] LegionShield $5K Prop & Cycles tables initialized successfully.")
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


# =========================================================================
# OPERATION LEGIONSHIELD: MULTI-CYCLE LEDGER & GUARDIAN PROTOCOL
# =========================================================================

def _get_stage_rules(stage: str) -> dict:
    """Return the targets and requirements for a given Legion stage."""
    s = (stage or "PHASE_1").upper()
    if s == "PHASE_2":
        return {
            "stage": "PHASE_2",
            "target_profit": 250.00,
            "target_equity": LEGION_PHASE_2_TARGET,
            "required_qualifying_days": LEGION_PHASE_2_QUALIFYING_DAYS
        }
    elif s == "MASTER_FUNDED":
        return {
            "stage": "MASTER_FUNDED",
            "target_profit": 0.00,
            "target_equity": 0.00,
            "required_qualifying_days": LEGION_MASTER_QUALIFYING_DAYS
        }
    else:
        return {
            "stage": "PHASE_1",
            "target_profit": 400.00,
            "target_equity": LEGION_PHASE_1_TARGET,
            "required_qualifying_days": LEGION_PHASE_1_QUALIFYING_DAYS
        }


def get_active_cycle() -> dict:
    """
    Retrieve the current active challenge cycle.
    Creates Cycle #1 automatically if no cycle exists.
    Performs 00:00 UTC midnight snapshot checks.
    """
    init_portfolio_state_table()
    today_utc = datetime.now(timezone.utc).date()

    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                SELECT cycle_id, cycle_number, stage, status, starting_capital, current_equity,
                       target_equity, realized_pnl, peak_equity, max_drawdown_pct, total_trades,
                       wins, losses, qualifying_days, day_start_equity, today_realized_pnl,
                       today_trade_count, last_trade_date, all_time_payouts, started_at
                FROM challenge_cycles
                WHERE status = 'ACTIVE'
                ORDER BY cycle_id DESC LIMIT 1;
            """)
            row = cur.fetchone()
            if not row:
                # Seed Cycle #1
                cur.execute("""
                    INSERT INTO challenge_cycles
                    (cycle_number, stage, status, starting_capital, current_equity, target_equity,
                     realized_pnl, peak_equity, max_drawdown_pct, total_trades, wins, losses,
                     qualifying_days, day_start_equity, today_realized_pnl, today_trade_count,
                     last_trade_date, all_time_payouts, started_at)
                    VALUES (1, 'PHASE_1', 'ACTIVE', 5000.00, 5000.00, 5400.00, 0.00, 5000.00,
                            0.0000, 0, 0, 0, 0, 5000.00, 0.00, 0, %s, 0.00, NOW())
                    RETURNING cycle_id, cycle_number, stage, status, starting_capital, current_equity,
                              target_equity, realized_pnl, peak_equity, max_drawdown_pct, total_trades,
                              wins, losses, qualifying_days, day_start_equity, today_realized_pnl,
                              today_trade_count, last_trade_date, all_time_payouts, started_at;
                """, (today_utc,))
                row = cur.fetchone()

            c_id, c_num, stage, status, start_cap, cur_eq, tgt_eq, pnl, peak, dd, trades, wins, losses, q_days, day_start, today_pnl, today_count, last_date, payouts, started = row

            # Check 00:00 UTC midnight rollover
            if last_date != today_utc:
                day_start = cur_eq
                today_pnl = 0.00
                today_count = 0
                last_date = today_utc
                cur.execute("""
                    UPDATE challenge_cycles
                    SET day_start_equity = %s, today_realized_pnl = 0.00, today_trade_count = 0, last_trade_date = %s
                    WHERE cycle_id = %s;
                """, (day_start, today_utc, c_id))

            stage_rules = _get_stage_rules(stage)
            cycle_dict = {
                "cycle_id": int(c_id),
                "cycle_number": int(c_num),
                "stage": stage,
                "status": status,
                "starting_capital": float(start_cap),
                "current_equity": float(cur_eq),
                "target_equity": float(tgt_eq) if tgt_eq else stage_rules["target_equity"],
                "target_profit": stage_rules["target_profit"],
                "realized_pnl": float(pnl),
                "peak_equity": float(peak),
                "max_drawdown_pct": float(dd),
                "total_trades": int(trades),
                "wins": int(wins),
                "losses": int(losses),
                "qualifying_days": int(q_days),
                "required_qualifying_days": stage_rules["required_qualifying_days"],
                "day_start_equity": float(day_start),
                "today_realized_pnl": float(today_pnl),
                "today_trade_count": int(today_count),
                "last_trade_date": str(last_date),
                "all_time_payouts": float(payouts),
                "started_at": started.isoformat() if started else None
            }
            _in_memory_cycles[c_id] = cycle_dict
            return cycle_dict

    except Exception as e:
        log.warning("[PortfolioState] DB get_active_cycle error: %s. Using in-memory fallback.", e)

    # In-memory fallback
    active = next((c for c in _in_memory_cycles.values() if c.get("status") == "ACTIVE"), None)
    if not active:
        c_id = len(_in_memory_cycles) + 1
        active = {
            "cycle_id": c_id,
            "cycle_number": c_id,
            "stage": "PHASE_1",
            "status": "ACTIVE",
            "starting_capital": 5000.00,
            "current_equity": 5000.00,
            "target_equity": 5400.00,
            "target_profit": 400.00,
            "realized_pnl": 0.00,
            "peak_equity": 5000.00,
            "max_drawdown_pct": 0.00,
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "qualifying_days": 0,
            "required_qualifying_days": 3,
            "day_start_equity": 5000.00,
            "today_realized_pnl": 0.00,
            "today_trade_count": 0,
            "last_trade_date": str(today_utc),
            "all_time_payouts": 0.00,
            "started_at": datetime.now(timezone.utc).isoformat()
        }
        _in_memory_cycles[c_id] = active

    return active


def evaluate_guardian_circuit_breaker() -> dict:
    """
    Evaluates GoldBot's Guardian Protocol (User's Personal Risk Shield):
    1. $4,500.00 max total loss floor (Hard Breach).
    2. -$75.00 daily loss circuit breaker (1.5% stop vs Legion's 4% / $200 limit).
    3. Max 3 trades per calendar day.
    """
    cycle = get_active_cycle()
    today_trades = cycle.get("today_trade_count", 0)
    today_pnl = cycle.get("today_realized_pnl", 0.0)
    current_eq = cycle.get("current_equity", 5000.0)

    # 1. Check Legion $4,500.00 Hard Max Loss Floor
    if current_eq <= (LEGION_STARTING_CAPITAL - LEGION_MAX_TOTAL_LOSS):
        return {
            "allowed": False,
            "code": "LEGION_MAX_LOSS_BREACH",
            "reason": f"CRITICAL: Account equity dropped to ${current_eq:.2f}, breaching the $4,500.00 max total loss floor.",
            "remaining_trades": 0,
            "daily_loss_buffer": 0.0
        }

    # 2. Check -$75.00 Daily Loss Limit (Priority over trade count)
    if today_pnl <= -GUARDIAN_DAILY_LOSS_LIMIT:
        return {
            "allowed": False,
            "code": "GUARDIAN_DAILY_LOSS",
            "reason": f"Guardian Protocol: Guardian daily loss limit reached (-${abs(today_pnl):.2f}/-$75.00). Entries locked until 00:00 UTC.",
            "remaining_trades": 0,
            "daily_loss_buffer": 0.0
        }

    # 3. Check Max Daily Trades
    if today_trades >= GUARDIAN_MAX_DAILY_TRADES:
        return {
            "allowed": False,
            "code": "GUARDIAN_MAX_TRADES",
            "reason": f"Guardian Protocol: Daily trade quota reached ({today_trades}/{GUARDIAN_MAX_DAILY_TRADES}). Entries locked until 00:00 UTC.",
            "remaining_trades": 0,
            "daily_loss_buffer": max(0.0, GUARDIAN_DAILY_LOSS_LIMIT + today_pnl)
        }

    buffer_rem = round(GUARDIAN_DAILY_LOSS_LIMIT + today_pnl, 2)
    return {
        "allowed": True,
        "code": None,
        "reason": "Within Guardian and Legion limits",
        "remaining_trades": GUARDIAN_MAX_DAILY_TRADES - today_trades,
        "daily_loss_buffer": max(0.0, buffer_rem)
    }


def record_cycle_trade_pnl(dollar_pnl: float, is_win: Optional[bool] = None) -> dict:
    """
    Commit trade outcome to active challenge cycle.
    Updates daily P&L, trade counts, and assesses Qualifying Day status (+ $25.00).
    """
    pnl = round(float(dollar_pnl), 2)
    if is_win is None:
        is_win = pnl > 0.0

    today_utc = datetime.now(timezone.utc).date()
    cycle = get_active_cycle()
    c_id = cycle["cycle_id"]

    new_equity = round(max(0.0, cycle["current_equity"] + pnl), 2)
    new_realized = round(cycle["realized_pnl"] + pnl, 2)
    new_peak = round(max(cycle["peak_equity"], new_equity), 2)
    dd = round(((new_peak - new_equity) / new_peak) * 100.0, 4) if new_peak > 0 else 0.0

    trades = cycle["total_trades"] + 1
    wins = cycle["wins"] + (1 if is_win else 0)
    losses = cycle["losses"] + (0 if is_win else 1)

    today_pnl = round(cycle["today_realized_pnl"] + pnl, 2)
    today_trades = cycle["today_trade_count"] + 1

    # Check Qualifying Day: today_pnl >= +$25.00
    q_days = cycle["qualifying_days"]
    day_key = f"{c_id}:{today_utc}"
    was_already_qualifying = _in_memory_qualifying_days.get(day_key, False)

    is_today_qualifying = today_pnl >= LEGION_QUALIFYING_DAY_PROFIT
    if is_today_qualifying and not was_already_qualifying:
        q_days += 1
        _in_memory_qualifying_days[day_key] = True

    try:
        with _pool_conn(commit=True) as (conn, cur):
            # Check DB qualifying day
            cur.execute("""
                INSERT INTO cycle_qualifying_days (cycle_id, calendar_date, daily_realized_pnl, trade_count, is_qualifying)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (cycle_id, calendar_date) DO UPDATE SET
                    daily_realized_pnl = cycle_qualifying_days.daily_realized_pnl + EXCLUDED.daily_realized_pnl,
                    trade_count = cycle_qualifying_days.trade_count + 1,
                    is_qualifying = (cycle_qualifying_days.daily_realized_pnl + EXCLUDED.daily_realized_pnl) >= 25.00
                RETURNING is_qualifying;
            """, (c_id, today_utc, pnl, 1, is_today_qualifying))
            row = cur.fetchone()
            db_qual = row[0] if row else is_today_qualifying

            # Count total qualifying days from DB table
            cur.execute("SELECT COUNT(*) FROM cycle_qualifying_days WHERE cycle_id = %s AND is_qualifying = TRUE;", (c_id,))
            q_days = int(cur.fetchone()[0])

            cur.execute("""
                UPDATE challenge_cycles
                SET current_equity = %s,
                    realized_pnl = %s,
                    peak_equity = %s,
                    max_drawdown_pct = %s,
                    total_trades = %s,
                    wins = %s,
                    losses = %s,
                    qualifying_days = %s,
                    today_realized_pnl = %s,
                    today_trade_count = %s,
                    last_trade_date = %s
                WHERE cycle_id = %s;
            """, (new_equity, new_realized, new_peak, dd, trades, wins, losses, q_days, today_pnl, today_trades, today_utc, c_id))

    except Exception as e:
        log.error("[PortfolioState] record_cycle_trade_pnl DB error: %s", e)

    # In-memory update
    cycle.update({
        "current_equity": new_equity,
        "realized_pnl": new_realized,
        "peak_equity": new_peak,
        "max_drawdown_pct": dd,
        "total_trades": trades,
        "wins": wins,
        "losses": losses,
        "qualifying_days": q_days,
        "today_realized_pnl": today_pnl,
        "today_trade_count": today_trades,
        "last_trade_date": str(today_utc)
    })
    _in_memory_cycles[c_id] = cycle

    # Also keep legacy portfolio_state table synced
    update_realized_pnl_dynamic(pnl, is_win)

    # Notify if qualifying day just earned
    if is_today_qualifying and not was_already_qualifying:
        try:
            from engine.telegram_controller import send_telegram_message
            send_telegram_message(
                f"🏆 <b>LEGION QUALIFYING DAY SECURED!</b>\n"
                f"Today's Realized Profit reached <b>+${today_pnl:,.2f}</b> (Threshold: +$25.00).\n"
                f"Progress: <b>{q_days}/{cycle['required_qualifying_days']} Days</b> toward passing {cycle['stage']}."
            )
        except Exception:
            pass

    return cycle


def restart_funding_account(
    target_stage: str = "PHASE_1",
    reason: str = "USER_MANUAL_RESTART",
    force_close_active: bool = False
) -> dict:
    """
    Non-destructive restart of the funding account:
    1. Validates no active trade is running (or executes emergency close if force_close_active=True).
    2. Archives the current active cycle to history with all stats.
    3. Re-seeds a fresh active cycle at $5,000.00 with target stage.
    """
    init_portfolio_state_table()

    # 1. Active trade check
    telemetry = get_active_trade_live_pnl()
    if telemetry.get("has_active_trade"):
        if not force_close_active:
            return {
                "success": False,
                "error": f"Cannot restart funding account while active trade (Signal #{telemetry.get('signal_num')}) is OPEN. Close trade first or confirm emergency close."
            }
        else:
            close_active_trade_emergency()

    old_cycle = get_active_cycle()
    old_c_id = old_cycle["cycle_id"]
    new_num = old_cycle["cycle_number"] + 1
    stage_rules = _get_stage_rules(target_stage)
    today_utc = datetime.now(timezone.utc).date()

    # Archive old cycle
    old_cycle["status"] = "ARCHIVED_RESTARTED"
    old_cycle["end_reason"] = reason
    old_cycle["archived_at"] = datetime.now(timezone.utc).isoformat()
    _in_memory_cycles[old_c_id] = old_cycle

    new_cycle = {
        "cycle_id": old_c_id + 1,
        "cycle_number": new_num,
        "stage": stage_rules["stage"],
        "status": "ACTIVE",
        "starting_capital": LEGION_STARTING_CAPITAL,
        "current_equity": LEGION_STARTING_CAPITAL,
        "target_equity": stage_rules["target_equity"],
        "target_profit": stage_rules["target_profit"],
        "realized_pnl": 0.00,
        "peak_equity": LEGION_STARTING_CAPITAL,
        "max_drawdown_pct": 0.00,
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
        "qualifying_days": 0,
        "required_qualifying_days": stage_rules["required_qualifying_days"],
        "day_start_equity": LEGION_STARTING_CAPITAL,
        "today_realized_pnl": 0.00,
        "today_trade_count": 0,
        "last_trade_date": str(today_utc),
        "all_time_payouts": old_cycle.get("all_time_payouts", 0.00),
        "started_at": datetime.now(timezone.utc).isoformat()
    }
    _in_memory_cycles[new_cycle["cycle_id"]] = new_cycle

    try:
        with _pool_conn(commit=True) as (conn, cur):
            # Archive old in DB
            cur.execute("""
                UPDATE challenge_cycles
                SET status = 'ARCHIVED_RESTARTED',
                    end_reason = %s,
                    archived_at = NOW()
                WHERE cycle_id = %s;
            """, (reason, old_c_id))

            # Insert new cycle in DB
            cur.execute("""
                INSERT INTO challenge_cycles
                (cycle_number, stage, status, starting_capital, current_equity, target_equity,
                 realized_pnl, peak_equity, max_drawdown_pct, total_trades, wins, losses,
                 qualifying_days, day_start_equity, today_realized_pnl, today_trade_count,
                 last_trade_date, all_time_payouts, started_at)
                VALUES (%s, %s, 'ACTIVE', 5000.00, 5000.00, %s, 0.00, 5000.00,
                        0.0000, 0, 0, 0, 0, 5000.00, 0.00, 0, %s, %s, NOW())
                RETURNING cycle_id;
            """, (new_num, stage_rules["stage"], stage_rules["target_equity"], today_utc, old_cycle.get("all_time_payouts", 0.00)))
            new_id = cur.fetchone()[0]
            new_cycle["cycle_id"] = int(new_id)
            _in_memory_cycles[new_cycle["cycle_id"]] = new_cycle

            # Sync portfolio_state primary vault
            cur.execute("""
                UPDATE portfolio_state
                SET starting_capital = 5000.00,
                    current_equity = 5000.00,
                    realized_pnl = 0.00,
                    peak_equity = 5000.00,
                    max_drawdown_pct = 0.00,
                    total_trades = 0,
                    wins = 0,
                    losses = 0,
                    updated_at = NOW()
                WHERE account_id = 'PRIMARY_VAULT';
            """)

    except Exception as e:
        log.error("[PortfolioState] restart_funding_account DB error: %s", e)

    # Sync legacy in-memory state
    set_starting_capital(5000.00, account_id="PRIMARY_VAULT")

    # Send Telegram broadcast
    try:
        from engine.telegram_controller import send_telegram_message
        send_telegram_message(
            f"🔄 <b>FUNDING ACCOUNT RESTARTED (CYCLE #{new_num})</b>\n"
            f"Archived Cycle #{old_cycle['cycle_number']} ({old_cycle['stage']}) with ${old_cycle['current_equity']:,.2f}.\n"
            f"Active Challenge re-initialized with <b>$5,000.00 USD</b>.\n"
            f"Current Stage: <b>{stage_rules['stage']}</b> (Target: ${stage_rules['target_equity']:,.2f} | Req Days: {stage_rules['required_qualifying_days']})."
        )
    except Exception:
        pass

    return {
        "success": True,
        "message": f"Funding account restarted to {stage_rules['stage']}.",
        "active_cycle": new_cycle,
        "archived_cycle": old_cycle
    }


def request_master_payout() -> dict:
    """
    Simulates LegionFunding 80/20 profit payout request in MASTER_FUNDED stage.
    Requires at least $100 profit and 5 qualifying days.
    """
    cycle = get_active_cycle()
    if cycle["stage"] != "MASTER_FUNDED":
        return {"success": False, "error": f"Payouts only available in MASTER_FUNDED stage. Current stage is {cycle['stage']}."}

    profit = round(cycle["current_equity"] - cycle["starting_capital"], 2)
    if profit < LEGION_MIN_PAYOUT_USD:
        return {"success": False, "error": f"Minimum payout is ${LEGION_MIN_PAYOUT_USD:.2f}. Current profit is ${profit:.2f}."}

    if cycle["qualifying_days"] < LEGION_MASTER_QUALIFYING_DAYS:
        return {"success": False, "error": f"Requires {LEGION_MASTER_QUALIFYING_DAYS} qualifying days. Current: {cycle['qualifying_days']}/{LEGION_MASTER_QUALIFYING_DAYS}."}

    trader_share = round(profit * LEGION_PROFIT_SPLIT_PCT, 2)
    firm_share = round(profit * (1.0 - LEGION_PROFIT_SPLIT_PCT), 2)
    new_payouts = round(cycle.get("all_time_payouts", 0.0) + trader_share, 2)

    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                UPDATE challenge_cycles
                SET current_equity = 5000.00,
                    all_time_payouts = %s,
                    qualifying_days = 0
                WHERE cycle_id = %s;
            """, (new_payouts, cycle["cycle_id"]))
            cur.execute("""
                UPDATE portfolio_state
                SET current_equity = 5000.00, realized_pnl = 0.00
                WHERE account_id = 'PRIMARY_VAULT';
            """)
    except Exception as e:
        log.error("[PortfolioState] request_master_payout DB error: %s", e)

    cycle["current_equity"] = 5000.00
    cycle["qualifying_days"] = 0
    cycle["all_time_payouts"] = new_payouts
    _in_memory_cycles[cycle["cycle_id"]] = cycle

    try:
        from engine.telegram_controller import send_telegram_message
        send_telegram_message(
            f"💸 <b>LEGION PAYOUT DISPATCHED</b>\n"
            f"Total Profit Withdrawn: <b>${profit:,.2f}</b>\n"
            f"Trader Share (80%): <b>${trader_share:,.2f}</b> ✅\n"
            f"Legion Share (20%): <b>${firm_share:,.2f}</b>\n"
            f"Funded pool reset to $5,000.00 baseline."
        )
    except Exception:
        pass

    return {
        "success": True,
        "requested_profit": profit,
        "trader_share_80_pct": trader_share,
        "firm_share_20_pct": firm_share,
        "all_time_payouts": new_payouts,
        "new_balance": 5000.00
    }


def get_funding_compliance_status() -> dict:
    """Return complete Legion compliance metrics for Dashboard HUD and Telegram."""
    cycle = get_active_cycle()
    guardian = evaluate_guardian_circuit_breaker()

    start_cap = cycle.get("starting_capital", 5000.0)
    cur_eq = cycle.get("current_equity", 5000.0)
    tgt_eq = cycle.get("target_equity", 5400.0)
    tgt_profit = cycle.get("target_profit", 400.0)
    cur_profit = round(cur_eq - start_cap, 2)

    progress_pct = round((cur_profit / tgt_profit) * 100.0, 1) if tgt_profit > 0 else 100.0
    progress_pct = max(0.0, min(100.0, progress_pct))

    distance_to_floor = round(cur_eq - (start_cap - LEGION_MAX_TOTAL_LOSS), 2)

    # Inactivity tracker
    last_date_str = cycle.get("last_trade_date")
    days_inactive = 0
    if last_date_str:
        try:
            last_date = datetime.strptime(last_date_str[:10], "%Y-%m-%d").date()
            days_inactive = (datetime.now(timezone.utc).date() - last_date).days
        except Exception:
            days_inactive = 0

    return {
        "cycle_id": cycle["cycle_id"],
        "cycle_number": cycle["cycle_number"],
        "stage": cycle["stage"],
        "status": cycle["status"],
        "starting_capital": start_cap,
        "current_equity": cur_eq,
        "target_equity": tgt_eq,
        "target_profit": tgt_profit,
        "current_profit": cur_profit,
        "progress_pct": progress_pct,
        "qualifying_days": cycle["qualifying_days"],
        "required_qualifying_days": cycle["required_qualifying_days"],
        "today_realized_pnl": cycle["today_realized_pnl"],
        "today_trade_count": cycle["today_trade_count"],
        "max_daily_trades": GUARDIAN_MAX_DAILY_TRADES,
        "daily_loss_limit": GUARDIAN_DAILY_LOSS_LIMIT,
        "daily_buffer_remaining": guardian.get("daily_loss_buffer", 75.0),
        "guardian_allowed": guardian["allowed"],
        "guardian_reason": guardian["reason"],
        "max_total_loss_floor": start_cap - LEGION_MAX_TOTAL_LOSS,
        "distance_to_floor": max(0.0, distance_to_floor),
        "inactivity_days": days_inactive,
        "inactivity_limit": LEGION_INACTIVITY_MAX_DAYS,
        "all_time_payouts": cycle.get("all_time_payouts", 0.0)
    }


def get_funding_history() -> list:
    """Return all past archived challenge cycles."""
    init_portfolio_state_table()
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT cycle_id, cycle_number, stage, status, starting_capital, current_equity,
                       realized_pnl, total_trades, wins, losses, qualifying_days, all_time_payouts,
                       started_at, archived_at, end_reason
                FROM challenge_cycles
                ORDER BY cycle_id DESC;
            """)
            rows = cur.fetchall()
            history = []
            for r in rows:
                trades = int(r[7])
                wins = int(r[8])
                wr = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
                history.append({
                    "cycle_id": int(r[0]),
                    "cycle_number": int(r[1]),
                    "stage": r[2],
                    "status": r[3],
                    "starting_capital": float(r[4]),
                    "final_equity": float(r[5]),
                    "realized_pnl": float(r[6]),
                    "total_trades": trades,
                    "wins": wins,
                    "losses": int(r[9]),
                    "win_rate_pct": wr,
                    "qualifying_days": int(r[10]),
                    "all_time_payouts": float(r[11]),
                    "started_at": r[12].isoformat() if r[12] else None,
                    "archived_at": r[13].isoformat() if r[13] else None,
                    "end_reason": r[14]
                })
            return history
    except Exception as e:
        log.warning("[PortfolioState] DB get_funding_history error: %s", e)

    # In-memory history
    return list(_in_memory_cycles.values())


def compute_adaptive_lot_size(entry_price: float, stop_loss_price: float, current_equity: float = None) -> dict:
    """
    Drawdown-Adaptive Dynamic Lot Sizing & Risk Calculator for Pyke $5,000 Challenge.

    Rules:
      1. Hard Loss Floor: $4,500.00. Buffer = max(0.0, current_equity - 4500.0).
      2. Daily Loss Limit: $100.00. Buffer = max(0.0, 75.0 - abs(today_losses)).
      3. Risk per trade is dynamically capped:
         - Standard: min($25.00, daily_buffer / 2.0)
         - Defensive mode (buffer < $250.0 to floor or buffer < $40 daily): capped at $15.00 max risk, 0.01 lot.
         - Minimum buffer check: if daily buffer < $15.00 or distance to floor < $50.00, trading is blocked.
      4. XAU/USD pip / point math:
         - 1 standard lot = 100 oz.
         - 0.01 lot = $1.00 per $1.00 price move.
         - Price distance = abs(entry - stop_loss).
         - Dollar risk for lot L = L * 100 * price_dist.
      5. Output lot size clamped: min 0.01 lot, max 0.03 lot.
    """
    comp = get_funding_compliance_status()
    eq = current_equity if current_equity is not None else comp.get("current_equity", 5000.0)

    distance_to_floor = max(0.0, eq - 4500.0)
    daily_buffer = max(0.0, comp.get("daily_buffer_remaining", 75.0))

    # Pre-checks
    if daily_buffer < 15.0:
        return {
            "allowed": False,
            "lot_size": 0.0,
            "risk_dollars": 0.0,
            "reason": f"Daily loss buffer nearly exhausted (${daily_buffer:.2f} remaining < $15.00 min buffer)"
        }

    if distance_to_floor < 50.0:
        return {
            "allowed": False,
            "lot_size": 0.0,
            "risk_dollars": 0.0,
            "reason": f"Equity (${eq:.2f}) too close to $4,500.00 hard floor (${distance_to_floor:.2f} buffer)"
        }

    price_dist = abs(entry_price - stop_loss_price) if entry_price and stop_loss_price else 0.0
    if price_dist <= 0.001:
        price_dist = 2.50

    # Defensive mode trigger
    defensive_mode = (distance_to_floor < 250.0) or (daily_buffer < 40.0)

    if defensive_mode:
        risk_budget = min(15.00, daily_buffer / 2.0)
        max_allowed_lot = 0.01
    else:
        risk_budget = min(25.00, daily_buffer / 2.0)
        max_allowed_lot = 0.03

    # Calculate optimal lot size:
    # Dollar Risk = lot * 100 * price_dist => lot = risk_budget / (100 * price_dist)
    raw_lot = risk_budget / (100.0 * price_dist)

    # Clamp
    computed_lot = max(0.01, min(max_allowed_lot, round(raw_lot, 2)))
    actual_risk_dollars = round(computed_lot * 100.0 * price_dist, 2)

    return {
        "allowed": True,
        "lot_size": computed_lot,
        "risk_dollars": actual_risk_dollars,
        "risk_budget": risk_budget,
        "defensive_mode": defensive_mode,
        "distance_to_floor": distance_to_floor,
        "daily_buffer_remaining": daily_buffer,
        "price_dist": price_dist,
        "reason": f"Drawdown-Adaptive lot size: {computed_lot} lots (${actual_risk_dollars:.2f} risk on ${price_dist:.2f} SL distance)"
    }



