"""
shared_state.py
One single broker and feed shared by both the dashboard and auto-trader.
All trades go to the same place. Dashboard shows everything.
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
feed   = GoldFeed()
broker = HonestBroker(feed)
