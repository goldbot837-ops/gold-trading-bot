"""
engine/price_feed.py — Multi-source price feed for GoldBot.
Uses Twelve Data as primary source for all instruments.
Falls back to CoinGecko for crypto and last-known-good for offline.
"""
import time, random, requests
from datetime import datetime, timezone

SEED_PRICES = {
    "BTC": {"price": 62934.0, "source": "tradingeconomics.com 2026-06-19"},
    "ETH": {"price": 1695.20, "source": "twelve_data 2026-06-19"},
    "SOL": {"price": 68.46,   "source": "twelve_data 2026-06-19"},
}
NOISE_PCT = 0.003

class SeedFeed:
    def __init__(self):
        self._current = {s: d["price"] for s, d in SEED_PRICES.items()}
        self._sources = {s: d["source"] for s, d in SEED_PRICES.items()}

    def get_price(self, symbol):
        if symbol not in self._current:
            raise ValueError(f"Unknown symbol: {symbol}")
        delta = self._current[symbol] * NOISE_PCT * (random.random() * 2 - 1)
        self._current[symbol] += delta
        return {
            "symbol": symbol,
            "price": round(self._current[symbol], 8),
            "source": f"SIMULATED (seed: {self._sources[symbol]})",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "is_live": False,
        }

    def get_prices(self, symbols):
        return {s: self.get_price(s) for s in symbols}

class LiveFeed:
    COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price"
    ID_MAP = {"BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana"}
    _last_call = 0.0

    def _throttle(self):
        elapsed = time.time() - self._last_call
        if elapsed < 4.0:
            time.sleep(4.0 - elapsed)
        LiveFeed._last_call = time.time()

    def get_price(self, symbol):
        if symbol in self.ID_MAP:
            return self._get_crypto(symbol)
        return self._get_stock(symbol)

    def _get_crypto(self, symbol):
        self._throttle()
        coin_id = self.ID_MAP[symbol]
        try:
            resp = requests.get(self.COINGECKO_URL,
                params={"ids": coin_id, "vs_currencies": "usd"}, timeout=10)
            resp.raise_for_status()
            price = float(resp.json()[coin_id]["usd"])
        except Exception as e:
            raise RuntimeError(f"CoinGecko failed for {symbol}: {e}")
        return {"symbol": symbol, "price": price,
                "source": "coingecko.com",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "is_live": True}

    def _get_stock(self, symbol):
        try:
            from twelve_data_helper import fetch_ticker
            df = fetch_ticker(symbol, period="1d", interval="1h")
            if df is None or df.empty:
                raise ValueError("empty")
            price = float(df["Close"].iloc[-1])
        except Exception as e:
            raise RuntimeError(f"Twelve Data failed for {symbol}: {e}")
        return {"symbol": symbol, "price": price,
                "source": "twelve_data",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "is_live": True}

    def get_prices(self, symbols):
        return {s: self.get_price(s) for s in symbols}

def get_feed():
    try:
        r = requests.get("https://api.coingecko.com/api/v3/ping", timeout=5)
        if r.status_code == 200:
            print("[PriceFeed] LIVE prices from CoinGecko + Twelve Data.")
            return LiveFeed()
    except Exception:
        pass
    print("[PriceFeed] Using simulated prices anchored to real 2026-06-19 quotes.")
    return SeedFeed()
