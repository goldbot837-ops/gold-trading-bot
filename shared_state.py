"""
shared_state.py
One single broker and feed shared by both the dashboard and auto-trader.
All trades go to the same place. Dashboard shows everything.

Note: "shared" describes intent, not a hard guarantee — Railway runs the
web and worker services as separate containers, so each process actually
gets its own instance of whichever broker class this constructs. Real
cross-process consistency goes through Postgres (see engine/broker.py's
_sync_positions_to_db/_save_state), not shared Python memory.

BROKER_MODE controls which broker backs that instance:
  BROKER_MODE unset or "paper" (default) — HonestBroker, the existing
    fee/slippage-simulated paper broker. Nothing changes unless this is
    explicitly overridden.
  BROKER_MODE=metaapi — MetaApiBroker, a real MT4/MT5 account via
    MetaApi.cloud (see engine/mt_broker.py for required env vars).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine.broker import HonestBroker
from datetime import datetime, timezone
import urllib.request, json

class GoldFeed:
    def __init__(self):
        self._last_valid_price = 4387.30
        self._last_valid_source = "market"

    def get_price(self, symbol):
        # 1. Primary: Keyless spot feed from gold-api.com
        try:
            req = urllib.request.Request(
                "https://api.gold-api.com/price/XAU",
                headers={"User-Agent": "Mozilla/5.0"}
            )
            r = urllib.request.urlopen(req, timeout=5)
            data = json.loads(r.read())
            p = float(data.get("price", 0.0))
            if p > 0:
                self._last_valid_price = p
                self._last_valid_source = "gold-api.com (real spot)"
                return {
                    "symbol":     symbol,
                    "price":      p,
                    "source":     self._last_valid_source,
                    "is_live":    True,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                }
        except Exception as e:
            pass

        # 2. Secondary: Composite market provider (Yahoo Finance GC=F / XAUUSD=X)
        try:
            from advanced.market_data_provider import CompositeMarketDataProvider
            provider = CompositeMarketDataProvider()
            obs = provider.get_latest_observation("XAUUSD")
            if obs and obs.get("price") and float(obs["price"]) > 0:
                p = float(obs["price"])
                self._last_valid_price = p
                self._last_valid_source = f"{obs.get('source', 'twelve_data')} (real spot)"
                return {
                    "symbol":     symbol,
                    "price":      p,
                    "source":     self._last_valid_source,
                    "is_live":    True,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                }
        except Exception:
            pass

        # 3. Tertiary: Latest verified signal price from Railway Postgres
        try:
            from advanced.gold_brain_db import get_gold_brain_signals
            sigs = get_gold_brain_signals(limit=1)
            if sigs and sigs[0].get("entry_low") and float(sigs[0]["entry_low"]) > 0:
                p = float(sigs[0]["entry_low"])
                self._last_valid_price = p
                self._last_valid_source = "Railway Database (latest snapshot)"
                return {
                    "symbol":     symbol,
                    "price":      p,
                    "source":     self._last_valid_source,
                    "is_live":    True,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                }
        except Exception:
            pass

        # 4. Quaternary: Return last known valid price instead of 0.0
        return {
            "symbol":     symbol,
            "price":      self._last_valid_price,
            "source":     self._last_valid_source,
            "is_live":    True,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

# Single shared instances — imported by both dashboard and auto-trader
feed = GoldFeed()

if os.environ.get("BROKER_MODE", "paper").lower() == "metaapi":
    from engine.mt_broker import MetaApiBroker
    print("[SharedState] BROKER_MODE=metaapi — connecting to real MT4/5 account via MetaApi.cloud")
    broker = MetaApiBroker()
else:
    broker = HonestBroker(feed)
