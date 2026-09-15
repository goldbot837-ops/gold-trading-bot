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
    def get_price(self, symbol):
        try:
            req = urllib.request.Request(
                "https://api.gold-api.com/price/XAU",
                headers={"User-Agent": "Mozilla/5.0"}
            )
            r   = urllib.request.urlopen(req, timeout=8)
            data= json.loads(r.read())
            return {
                "symbol":     symbol,
                "price":      float(data["price"]),
                "source":     "gold-api.com (real spot)",
                "is_live":    True,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as e:
            print(f"[GoldFeed] error: {e}")
        return {
            "symbol":     symbol,
            "price":      0.0,
            "source":     "error",
            "is_live":    False,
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
