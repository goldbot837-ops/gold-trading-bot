"""
Real-broker adapter — MetaTrader 4/5 via MetaApi.cloud.

Exposes the same public interface as engine.broker.HonestBroker
(open_position, close_position, close_partial, modify_stop,
status_report, .positions, .closed_trades) so gold_autotrader.py and
dashboard/app.py don't need to change — only shared_state.py decides
which broker class to instantiate, gated on the BROKER_MODE environment
variable. Paper trading via HonestBroker remains the default; this only
activates when BROKER_MODE=metaapi is explicitly set.

MetaApi's Python SDK is asyncio-native; every other module in this
codebase is synchronous throughout. This bridges the two with a single
persistent background event loop thread, so callers just make normal
blocking calls without needing to know anything about asyncio — the
same pattern HonestBroker's callers already expect.

Required environment variables:
  METAAPI_TOKEN   — API token from https://app.metaapi.cloud
  MT_LOGIN        — MT4/5 account login (number)
  MT_PASSWORD     — MT4/5 TRADING password (not the read-only investor password)
  MT_SERVER       — MT4/5 server name, exactly as shown in the terminal
  MT_PLATFORM     — "mt4" or "mt5" (default: mt4)
  MT_GOLD_SYMBOL  — exact gold symbol in this broker's Market Watch
                    (varies by broker: XAUUSD, GOLD, XAUUSD.m, etc.)

Some exact response field names below (get_symbol_price, get_positions,
order-result schemas) are taken from MetaApi's documented examples but
haven't been smoke-tested against a live account yet — every access
uses .get() with a fallback rather than assuming a rigid schema, and the
very first real call (status_report on startup) will surface any
mismatch immediately rather than silently misbehaving.
"""
import os
import asyncio
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional


@dataclass
class MTPosition:
    id: str
    symbol: str
    side: str
    quantity: float
    open_price: float
    open_time: str
    stop_loss: float
    take_profit: float
    close_price: Optional[float] = None
    close_time: Optional[str] = None
    pnl: Optional[float] = None
    status: str = "OPEN"
    close_reason: Optional[str] = None


class MetaApiBroker:
    def __init__(self):
        token    = os.environ.get("METAAPI_TOKEN")
        login    = os.environ.get("MT_LOGIN")
        password = os.environ.get("MT_PASSWORD")
        server   = os.environ.get("MT_SERVER")
        platform = os.environ.get("MT_PLATFORM", "mt4")
        self.symbol = os.environ.get("MT_GOLD_SYMBOL", "XAUUSD")

        missing = [n for n, v in [("METAAPI_TOKEN", token), ("MT_LOGIN", login),
                                   ("MT_PASSWORD", password), ("MT_SERVER", server)] if not v]
        if missing:
            raise RuntimeError(f"MetaApiBroker requires environment variables: {', '.join(missing)}")

        self.positions = {}
        self.closed_trades = []

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

        # MetaApi's constructor itself schedules an internal background task
        # at construction time, which requires an already-running event loop
        # — it must be built inside the loop thread via _run(), not
        # synchronously here in the calling thread (which has no running loop).
        self._api = None
        self._account = None
        self._connection = None
        self._run(self._connect(token, login, password, server, platform))

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _run(self, coro, timeout=120):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    async def _connect(self, token, login, password, server, platform):
        from metaapi_cloud_sdk import MetaApi
        self._api = MetaApi(token)
        accounts = await self._api.metatrader_account_api.get_accounts_with_infinite_scroll_pagination()
        account = None
        for item in accounts:
            if getattr(item, "login", None) == login:
                account = item
                break
        if not account:
            print(f"[MetaApiBroker] No existing MetaApi account found for login {login} — provisioning one")
            account = await self._api.metatrader_account_api.create_account({
                "name": "Gold Trading Bot",
                "type": "cloud",
                "login": login,
                "password": password,
                "server": server,
                "platform": platform,
                "application": "MetaApi",
                "magic": 234000,
            })
        self._account = account

        print("[MetaApiBroker] Deploying account...")
        await account.deploy()
        print("[MetaApiBroker] Waiting for broker connection (can take a couple of minutes)...")
        await account.wait_connected()

        self._connection = account.get_rpc_connection()
        await self._connection.connect()
        print("[MetaApiBroker] Waiting for terminal state sync...")
        await self._connection.wait_synchronized()
        print(f"[MetaApiBroker] Connected: {platform.upper()} login {login} @ {server}, symbol={self.symbol}")

    def status_report(self) -> dict:
        info = self._run(self._connection.get_account_information()) or {}
        wins   = sum(1 for t in self.closed_trades if (t.pnl or 0) > 0)
        losses = sum(1 for t in self.closed_trades if (t.pnl or 0) <= 0)
        total  = len(self.closed_trades)
        return {
            "portfolio_value": info.get("equity", info.get("balance", 0.0)),
            "cash":             info.get("balance", 0.0),
            "open_positions":   dict(self.positions),
            "total_trades":     total,
            "total_pnl":        round(sum(t.pnl or 0 for t in self.closed_trades), 2),
            "wins":             wins,
            "losses":           losses,
            "win_rate_pct":     round(wins / total * 100, 1) if total else 0.0,
        }

    def open_position(self, symbol, side, fraction, stop_loss_pct, take_profit_pct):
        quote = self._run(self._connection.get_symbol_price(self.symbol)) or {}
        price = quote.get("ask") if side == "LONG" else quote.get("bid")
        if not price:
            raise RuntimeError(f"No live quote for {self.symbol} — cannot size stop/target")

        sl = price * (1 - stop_loss_pct)   if side == "LONG" else price * (1 + stop_loss_pct)
        tp = price * (1 + take_profit_pct) if side == "LONG" else price * (1 - take_profit_pct)

        if side == "LONG":
            result = self._run(self._connection.create_market_buy_order(self.symbol, fraction, sl, tp))
        elif side == "SHORT":
            result = self._run(self._connection.create_market_sell_order(self.symbol, fraction, sl, tp))
        else:
            raise ValueError(f"side must be LONG or SHORT, got {side!r}")

        pos_id = str(result.get("positionId") or result.get("orderId") or result.get("orderIds", [None])[0])
        pos = MTPosition(
            id=pos_id, symbol=symbol, side=side, quantity=fraction,
            open_price=price, open_time=datetime.now(timezone.utc).isoformat(),
            stop_loss=sl, take_profit=tp,
        )
        self.positions[pos_id] = pos
        print(f"[MetaApiBroker] Opened {side} {fraction} lots {self.symbol} @ {price} (SL={sl:.2f} TP={tp:.2f})")
        return pos

    def close_position(self, pos_id, reason="manual"):
        pos = self.positions[pos_id]
        result = self._run(self._connection.close_position(pos_id)) or {}
        self._finalize_close(pos, result, reason, mt_position_id=pos_id)
        del self.positions[pos_id]
        self.closed_trades.append(pos)
        return pos

    def close_partial(self, pos_id, fraction=0.5, reason="partial_tp"):
        pos = self.positions[pos_id]
        volume_to_close = round(pos.quantity * fraction, 2)
        result = self._run(self._connection.close_position_partially(pos_id, volume_to_close)) or {}

        partial = MTPosition(
            id=f"{pos.id}_p{datetime.now(timezone.utc).timestamp():.0f}",
            symbol=pos.symbol, side=pos.side, quantity=volume_to_close,
            open_price=pos.open_price, open_time=pos.open_time,
            stop_loss=pos.stop_loss, take_profit=pos.take_profit,
        )
        # Deal history lives under the REAL MetaApi position id (pos_id),
        # not the synthetic local bookkeeping id given to the partial record.
        self._finalize_close(partial, result, reason, mt_position_id=pos_id)
        pos.quantity = round(pos.quantity - volume_to_close, 2)
        self.closed_trades.append(partial)
        return partial

    def modify_stop(self, pos_id, new_stop_loss):
        pos = self.positions[pos_id]
        self._run(self._connection.modify_position(pos_id, stop_loss=new_stop_loss, take_profit=pos.take_profit))
        pos.stop_loss = new_stop_loss

    def _finalize_close(self, pos: MTPosition, result: dict, reason: str, mt_position_id: str):
        quote = self._run(self._connection.get_symbol_price(self.symbol)) or {}
        close_price = result.get("price") or (quote.get("bid") if pos.side == "LONG" else quote.get("ask")) or pos.open_price
        pos.close_price = close_price
        pos.close_time  = datetime.now(timezone.utc).isoformat()
        pos.status      = "CLOSED"
        pos.close_reason = reason

        # Real, broker-calculated profit (correctly accounts for contract
        # size, e.g. gold is typically 100oz/lot — a raw price-diff * lots
        # calculation would be wrong without knowing that) comes from the
        # actual deal record under the real MetaApi position id, not the
        # order-submission result or the local bookkeeping id.
        pos.pnl = result.get("profit")
        if pos.pnl is None:
            try:
                deals = self._run(self._connection.get_deals_by_position(mt_position_id)) or []
                pos.pnl = round(sum(d.get("profit", 0.0) + d.get("commission", 0.0) + d.get("swap", 0.0)
                                     for d in deals), 2)
            except Exception as e:
                print(f"[MetaApiBroker] Could not fetch real deal profit for {mt_position_id}: {e} — PnL unknown, recording as 0.0")
                pos.pnl = 0.0
        print(f"[MetaApiBroker] Closed {pos.id} ({reason}) — PnL ${pos.pnl:+.2f}")
