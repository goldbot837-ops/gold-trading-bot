import uuid
import json
import os
from datetime import datetime, timezone
from dataclasses import dataclass, asdict
from typing import Optional

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import STARTING_CAPITAL_USD, TAKER_FEE_PCT, SLIPPAGE_PCT, DB_PATH

@dataclass
class Fill:
    price_raw:    float
    slippage_amt: float
    fee_amt:      float
    price_final:  float
    direction:    str
    quantity:     float
    notional:     float
    source:       str
    fetched_at:   str

@dataclass
class Position:
    id:           str
    symbol:       str
    side:         str
    quantity:     float
    open_fill:    Fill
    open_time:    str
    stop_loss:    float
    take_profit:  float
    close_fill:   Optional[Fill] = None
    close_time:   Optional[str] = None
    pnl:          Optional[float] = None
    status:       str = "OPEN"
    close_reason: Optional[str] = None

class HonestBroker:
    def __init__(self, feed, starting_capital=STARTING_CAPITAL_USD):
        self.feed = feed
        self.cash = starting_capital
        self.starting_capital = starting_capital
        self.peak_capital = starting_capital
        self.positions = {}
        self.closed_trades = []
        self._load_state()

    def _is_valid_tick(self, tick: dict) -> bool:
        """
        A single bad tick (the feed's own failure fallback returns
        price=0.0, is_live=False) fed straight into a stop-loss check or a
        PnL calculation is catastrophic, not a minor glitch: a LONG stop
        check is `price <= stop_loss`, and 0.0 satisfies that trivially,
        immediately closing the position at a fabricated $0 exit price. A
        real trade lost $121.65 this way — 83% of this bot's entire
        realized loss — when gold-api.com had a transient failure and
        nothing downstream ever checked the price was real before using
        it. Every method here that turns a feed tick into money now goes
        through this check first.
        """
        price = tick.get("price")
        return price is not None and price > 0 and tick.get("is_live", True) is not False

    def _apply_fill(self, raw_price, direction, quantity, source, fetched_at):
        if direction == "BUY":
            price_slipped = raw_price * (1 + SLIPPAGE_PCT)
        else:
            price_slipped = raw_price * (1 - SLIPPAGE_PCT)
        notional     = price_slipped * quantity
        fee_amt      = notional * TAKER_FEE_PCT
        slippage_amt = abs(price_slipped - raw_price) * quantity
        return Fill(
            price_raw    = raw_price,
            slippage_amt = round(slippage_amt, 6),
            fee_amt      = round(fee_amt, 6),
            price_final  = round(price_slipped, 8),
            direction    = direction,
            quantity     = quantity,
            notional     = round(notional, 6),
            source       = source,
            fetched_at   = fetched_at
        )

    def open_position(self, symbol, side, fraction, stop_loss_pct, take_profit_pct):
        tick   = self.feed.get_price(symbol)
        if not self._is_valid_tick(tick):
            raise ValueError(f"Refusing to open a position on an invalid price feed tick: {tick}")
        raw_px = tick["price"]

        if side == "LONG":
            price_slipped = raw_px * (1 + SLIPPAGE_PCT)
            fee_on_one    = price_slipped * TAKER_FEE_PCT
            cost_per_unit = price_slipped + fee_on_one
            notional_target = self.cash * fraction
            quantity = notional_target / cost_per_unit
            fill = self._apply_fill(raw_px, "BUY", quantity, tick["source"], tick["fetched_at"])
            total_cost = fill.notional + fill.fee_amt
            if total_cost > self.cash:
                raise ValueError(f"Not enough cash: need ${total_cost:.2f}, have ${self.cash:.2f}")
            self.cash -= total_cost
            stop_loss   = raw_px * (1 - stop_loss_pct)
            take_profit = raw_px * (1 + take_profit_pct)

        elif side == "SHORT":
            price_slipped = raw_px * (1 - SLIPPAGE_PCT)
            fee_on_one    = price_slipped * TAKER_FEE_PCT
            cost_per_unit = price_slipped + fee_on_one
            notional_target = self.cash * fraction
            quantity = notional_target / cost_per_unit
            fill = self._apply_fill(raw_px, "SELL", quantity, tick["source"], tick["fetched_at"])
            total_cost = fill.fee_amt
            if total_cost > self.cash:
                raise ValueError(f"Not enough cash for short: need ${total_cost:.2f}")
            self.cash -= total_cost
            stop_loss   = raw_px * (1 + stop_loss_pct)
            take_profit = raw_px * (1 - take_profit_pct)
        else:
            raise ValueError(f"Invalid side: {side}. Must be LONG or SHORT.")

        pos = Position(
            id          = str(uuid.uuid4())[:8],
            symbol      = symbol,
            side        = side,
            quantity    = quantity,
            open_fill   = fill,
            open_time   = tick["fetched_at"],
            stop_loss   = stop_loss,
            take_profit = take_profit
        )
        self.positions[pos.id] = pos
        self._save_state()
        self._sync_positions_to_db()
        return pos

    def close_position(self, pos_id, reason="manual"):
        pos    = self.positions[pos_id]
        tick   = self.feed.get_price(pos.symbol)
        if not self._is_valid_tick(tick):
            raise ValueError(f"Refusing to close {pos_id} on an invalid price feed tick: {tick}")
        raw_px = tick["price"]

        if pos.side == "LONG":
            fill       = self._apply_fill(raw_px, "SELL", pos.quantity, tick["source"], tick["fetched_at"])
            proceeds   = fill.notional - fill.fee_amt
            cost_basis = pos.open_fill.notional + pos.open_fill.fee_amt
            pnl        = proceeds - cost_basis
            self.cash += proceeds

        elif pos.side == "SHORT":
            fill      = self._apply_fill(raw_px, "BUY", pos.quantity, tick["source"], tick["fetched_at"])
            entry_val = pos.open_fill.price_final * pos.quantity
            exit_val  = fill.price_final * pos.quantity
            pnl       = entry_val - exit_val - fill.fee_amt - pos.open_fill.fee_amt
            self.cash += pos.open_fill.notional + pnl

        pos.close_fill   = fill
        pos.close_time   = tick["fetched_at"]
        pos.pnl          = round(pnl, 6)
        pos.status       = "CLOSED"
        pos.close_reason = reason
        del self.positions[pos_id]
        self.closed_trades.append(pos)
        if self.cash > self.peak_capital:
            self.peak_capital = self.cash
        self._save_state()
        self._sync_positions_to_db()
        return pos

    def modify_stop(self, pos_id, new_stop_loss):
        """
        Updates an open position's stop loss in place — used by
        TradeManagerAgent for breakeven moves and trailing stops. This
        method didn't exist at all before, so every breakeven/trailing
        call TradeManagerAgent made was silently failing via its own
        try/except with no visible error, and no open position ever
        actually got its stop moved.
        """
        pos = self.positions[pos_id]
        pos.stop_loss = round(new_stop_loss, 2)
        self._sync_positions_to_db()
        return pos

    def close_partial(self, pos_id, fraction=0.5, reason="partial_tp"):
        """
        Closes `fraction` of an open position now, realizing proportional
        PnL and cash, while the remainder stays open under the same stop
        and target — used for scaling out (e.g. take 50% off at 1.5R and
        let the rest run to the original take-profit).

        Returns a new, separately-tracked CLOSED Position representing just
        the closed slice, so it gets its own row in trade history/stats.
        The original position's quantity (and its share of the original
        entry fill's notional/fee) is reduced in place, so a later full
        close (or another partial) computes PnL correctly on what's left.
        """
        pos = self.positions[pos_id]
        if not (0 < fraction < 1):
            raise ValueError(f"fraction must be between 0 and 1 (exclusive), got {fraction}")

        tick   = self.feed.get_price(pos.symbol)
        if not self._is_valid_tick(tick):
            raise ValueError(f"Refusing to partially close {pos_id} on an invalid price feed tick: {tick}")
        raw_px = tick["price"]
        partial_qty = pos.quantity * fraction

        if pos.side == "LONG":
            fill       = self._apply_fill(raw_px, "SELL", partial_qty, tick["source"], tick["fetched_at"])
            proceeds   = fill.notional - fill.fee_amt
            cost_basis = (pos.open_fill.notional + pos.open_fill.fee_amt) * fraction
            pnl        = proceeds - cost_basis
            self.cash += proceeds
        elif pos.side == "SHORT":
            fill      = self._apply_fill(raw_px, "BUY", partial_qty, tick["source"], tick["fetched_at"])
            entry_val = pos.open_fill.price_final * partial_qty
            exit_val  = fill.price_final * partial_qty
            pnl       = entry_val - exit_val - fill.fee_amt - (pos.open_fill.fee_amt * fraction)
            self.cash += (pos.open_fill.notional * fraction) + pnl
        else:
            raise ValueError(f"Invalid side: {pos.side}")

        partial_open_fill = Fill(
            price_raw=pos.open_fill.price_raw, slippage_amt=round(pos.open_fill.slippage_amt * fraction, 6),
            fee_amt=round(pos.open_fill.fee_amt * fraction, 6), price_final=pos.open_fill.price_final,
            direction=pos.open_fill.direction, quantity=round(partial_qty, 8),
            notional=round(pos.open_fill.notional * fraction, 6),
            source=pos.open_fill.source, fetched_at=pos.open_fill.fetched_at,
        )
        partial_pos = Position(
            id=f"{pos.id}_p{str(uuid.uuid4())[:6]}", symbol=pos.symbol, side=pos.side,
            quantity=round(partial_qty, 8), open_fill=partial_open_fill, open_time=pos.open_time,
            stop_loss=pos.stop_loss, take_profit=pos.take_profit,
            close_fill=fill, close_time=tick["fetched_at"], pnl=round(pnl, 6),
            status="CLOSED", close_reason=reason,
        )
        self.closed_trades.append(partial_pos)

        remaining_fraction = 1 - fraction
        pos.quantity                = round(pos.quantity - partial_qty, 8)
        pos.open_fill.notional      = round(pos.open_fill.notional * remaining_fraction, 6)
        pos.open_fill.fee_amt       = round(pos.open_fill.fee_amt * remaining_fraction, 6)
        pos.open_fill.slippage_amt  = round(pos.open_fill.slippage_amt * remaining_fraction, 6)
        pos.open_fill.quantity      = pos.quantity

        if self.cash > self.peak_capital:
            self.peak_capital = self.cash
        self._save_state()
        self._sync_positions_to_db()
        return partial_pos

    def check_stops(self):
        closed = []
        for pos_id in list(self.positions.keys()):
            pos  = self.positions[pos_id]
            tick = self.feed.get_price(pos.symbol)
            if not self._is_valid_tick(tick):
                print(f"[Broker] Skipping stop-check for {pos_id} this cycle — invalid/failed price feed tick ({tick}), will retry next cycle")
                continue
            px   = tick["price"]
            if pos.side == "LONG":
                if px <= pos.stop_loss:
                    closed.append(self.close_position(pos_id, reason="stop_loss"))
                elif px >= pos.take_profit:
                    closed.append(self.close_position(pos_id, reason="take_profit"))
            elif pos.side == "SHORT":
                if px >= pos.stop_loss:
                    closed.append(self.close_position(pos_id, reason="stop_loss"))
                elif px <= pos.take_profit:
                    closed.append(self.close_position(pos_id, reason="take_profit"))
        return closed

    def status_report(self):
        total = self.cash
        open_positions = []
        for pos in self.positions.values():
            try:
                tick = self.feed.get_price(pos.symbol)
                px = tick["price"] if self._is_valid_tick(tick) else pos.open_fill.price_final
            except Exception:
                px = pos.open_fill.price_final
            if pos.side == "LONG":
                unrealized = (px - pos.open_fill.price_final) * pos.quantity
                total += px * pos.quantity
            else:
                unrealized = (pos.open_fill.price_final - px) * pos.quantity
                total += pos.open_fill.notional + unrealized
            open_positions.append({
                "id":          pos.id,
                "symbol":      pos.symbol,
                "side":        pos.side,
                "qty":         round(pos.quantity, 8),
                "open_price":  pos.open_fill.price_final,
                "current_px":  px,
                "unrealized":  round(unrealized, 2),
                "stop_loss":   round(pos.stop_loss, 2),
                "take_profit": round(pos.take_profit, 2),
            })
        drawdown  = (self.peak_capital - total) / self.peak_capital if self.peak_capital else 0
        total_pnl = sum(t.pnl for t in self.closed_trades if t.pnl is not None)
        wins      = [t for t in self.closed_trades if t.pnl and t.pnl > 0]
        losses    = [t for t in self.closed_trades if t.pnl and t.pnl <= 0]
        return {
            "cash":             round(self.cash, 2),
            "portfolio_value":  round(total, 2),
            "starting_capital": self.starting_capital,
            "total_pnl":        round(total_pnl, 2),
            "return_pct":       round((total - self.starting_capital) / self.starting_capital * 100, 3),
            "peak_capital":     round(self.peak_capital, 2),
            "drawdown_pct":     round(drawdown * 100, 3),
            "open_positions":   open_positions,
            "total_trades":     len(self.closed_trades),
            "wins":             len(wins),
            "losses":           len(losses),
            "win_rate_pct":     round(len(wins)/len(self.closed_trades)*100,1) if self.closed_trades else 0,
            "avg_win":          round(sum(t.pnl for t in wins)/len(wins),2) if wins else 0,
            "avg_loss":         round(sum(t.pnl for t in losses)/len(losses),2) if losses else 0,
        }

    def _sync_positions_to_db(self):
        """Sync current in-memory positions to database."""
        try:
            from database import save_memory
            open_pos = {pid: {
                "id":         p.id,
                "symbol":     p.symbol,
                "side":       p.side,
                "qty":        p.quantity,
                "open_price": p.open_fill.price_final,
                "stop_loss":  p.stop_loss,
                "take_profit":p.take_profit,
                "open_time":  p.open_time,
                # Store fill details for restoration
                "fill_price_raw":    p.open_fill.price_raw,
                "fill_slippage_amt": p.open_fill.slippage_amt,
                "fill_fee_amt":      p.open_fill.fee_amt,
                "fill_direction":    p.open_fill.direction,
                "fill_quantity":     p.open_fill.quantity,
                "fill_notional":     p.open_fill.notional,
                "fill_source":       p.open_fill.source,
                "fill_fetched_at":   p.open_fill.fetched_at,
            } for pid, p in self.positions.items()}
            save_memory("open_positions", open_pos)
        except Exception as e:
            print(f"[Broker] DB sync error: {e}")

    def _restore_closed_trades_from_db(self):
        """
        Restore closed-trade history from the trades table so status_report()
        (total_pnl, wins, losses, win_rate_pct, total_trades) reflects real
        history after a restart, instead of resetting to empty every time the
        process restarts (Railway redeploys included) while `cash` — loaded
        separately above — keeps the real, already-changed balance. Without
        this, the dashboard shows "0 trades / $0 PnL" right after every
        restart even though the portfolio value itself is correct.
        """
        if self.closed_trades:
            return  # already populated this process
        try:
            from database import get_all_trades
            rows = get_all_trades()
        except Exception as e:
            print(f"[Broker] Closed-trade restore error: {e}")
            return

        restored = 0
        for r in rows:
            if r.get("close_price") is None or r.get("pnl") is None:
                continue
            try:
                side = r["side"]
                qty = float(r.get("quantity") or 0)
                open_price = float(r["open_price"])
                close_price = float(r["close_price"])
                open_fill = Fill(
                    price_raw=open_price, slippage_amt=0.0,
                    fee_amt=float(r.get("fees") or 0.0), price_final=open_price,
                    direction="BUY" if side == "LONG" else "SELL",
                    quantity=qty, notional=round(open_price * qty, 6),
                    source="restored_from_db", fetched_at=r.get("open_time") or "",
                )
                close_fill = Fill(
                    price_raw=close_price, slippage_amt=0.0, fee_amt=0.0,
                    price_final=close_price,
                    direction="SELL" if side == "LONG" else "BUY",
                    quantity=qty, notional=round(close_price * qty, 6),
                    source="restored_from_db", fetched_at=r.get("close_time") or "",
                )
                pos = Position(
                    id=r.get("trade_id") or str(r.get("id")),
                    symbol=r.get("symbol", "GOLD"), side=side, quantity=qty,
                    open_fill=open_fill, open_time=r.get("open_time") or "",
                    stop_loss=0.0, take_profit=0.0,
                    close_fill=close_fill, close_time=r.get("close_time"),
                    pnl=float(r["pnl"]), status="CLOSED",
                    close_reason=r.get("close_reason"),
                )
                self.closed_trades.append(pos)
                restored += 1
            except Exception as e:
                print(f"[Broker] Could not restore closed trade {r.get('trade_id')}: {e}")

        if restored:
            print(f"[Broker] ✅ Restored {restored} closed trade(s) from database for accurate stats")

    def _restore_positions_from_db(self):
        """Restore open positions from database after restart."""
        try:
            from database import load_memory
            db_positions = load_memory("open_positions", {})
            if not db_positions:
                return
            restored = 0
            for pid, p in db_positions.items():
                if pid in self.positions:
                    continue  # already in memory
                try:
                    fill = Fill(
                        price_raw    = p.get("fill_price_raw", p["open_price"]),
                        slippage_amt = p.get("fill_slippage_amt", 0.0),
                        fee_amt      = p.get("fill_fee_amt", 0.0),
                        price_final  = p["open_price"],
                        direction    = p.get("fill_direction", "BUY" if p["side"] == "LONG" else "SELL"),
                        quantity     = p["qty"],
                        notional     = p.get("fill_notional", p["open_price"] * p["qty"]),
                        source       = p.get("fill_source", "restored"),
                        fetched_at   = p.get("fill_fetched_at", p["open_time"]),
                    )
                    pos = Position(
                        id          = p["id"],
                        symbol      = p["symbol"],
                        side        = p["side"],
                        quantity    = p["qty"],
                        open_fill   = fill,
                        open_time   = p["open_time"],
                        stop_loss   = p["stop_loss"],
                        take_profit = p["take_profit"],
                    )
                    self.positions[pos.id] = pos
                    restored += 1
                except Exception as e:
                    print(f"[Broker] Could not restore position {pid}: {e}")
            if restored > 0:
                print(f"[Broker] ✅ Restored {restored} open position(s) from database")
        except Exception as e:
            print(f"[Broker] Position restore error: {e}")

    def _save_state(self):
        state = {
            "cash":            self.cash,
            "peak_capital":    self.peak_capital,
            "starting_capital":self.starting_capital,
        }
        # Postgres is the real, durable persistence — survives every restart
        # and redeploy since it's not tied to any one container's disk.
        # This was the missing half of the equation: _load_state() has
        # always tried to read "broker_state" from here, but nothing ever
        # wrote it, so cash silently reset to the $10,000 starting default
        # on every fresh deploy (masked for a long time by a stale,
        # accidentally-committed copy of the local JSON fallback below,
        # which has since been removed from git for exactly this reason).
        try:
            from database import save_memory
            save_memory("broker_state", state)
        except Exception as e:
            print(f"[Broker] DB save error: {e}")
        # Local file kept only as a same-process/same-container fallback if
        # the DB write above ever fails — not relied on for real durability.
        try:
            os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
            with open(DB_PATH, "w") as f:
                json.dump({**state, "closed_trades": [asdict(t) for t in self.closed_trades]}, f, indent=2)
        except Exception as e:
            print(f"[Broker] Local state save error: {e}")

    def _load_state(self):
        cash_restored = False

        # Try PostgreSQL first (survives restarts and redeploys)
        try:
            from database import load_memory
            state = load_memory("broker_state", None)
            if state:
                self.cash             = state.get("cash", self.cash)
                self.peak_capital     = state.get("peak_capital", self.peak_capital)
                self.starting_capital = state.get("starting_capital", self.starting_capital)
                print(f"[Broker] Restored from DB: cash=${self.cash:.2f}")
                cash_restored = True
        except Exception as e:
            print(f"[Broker] DB load error: {e}")

        # Fallback to local file (same-container only, not durable across redeploys)
        if not cash_restored and os.path.exists(DB_PATH):
            try:
                with open(DB_PATH) as f:
                    state = json.load(f)
                self.cash             = state.get("cash", self.cash)
                self.peak_capital     = state.get("peak_capital", self.peak_capital)
                self.starting_capital = state.get("starting_capital", self.starting_capital)
                cash_restored = True
            except Exception as e:
                print(f"[Broker] Could not load local state: {e}")

        self._restore_positions_from_db()
        self._restore_closed_trades_from_db()

        if not cash_restored and self.closed_trades:
            # Neither Postgres nor the local file had a persisted cash value
            # (this happens on a brand new container the first time this fix
            # runs, since "broker_state" was never actually written to
            # Postgres before — see _save_state()). Rather than silently sit
            # at the raw starting-capital default while real closed trades
            # already show a real total PnL, reconcile cash from that real
            # trade history instead of quietly showing a wrong number.
            realized_pnl = sum(t.pnl for t in self.closed_trades if t.pnl is not None)
            self.cash = round(self.starting_capital + realized_pnl, 2)
            if self.cash > self.peak_capital:
                self.peak_capital = self.cash
            print(f"[Broker] No persisted cash found — reconciled from {len(self.closed_trades)} "
                  f"real closed trade(s): cash=${self.cash:.2f} (starting ${self.starting_capital:.2f} "
                  f"+ realized PnL ${realized_pnl:+.2f})")
            self._save_state()  # persist the reconciled value immediately
