import os
STARTING_CAPITAL_USD = 10000.0
TAKER_FEE_PCT = 0.001
SLIPPAGE_PCT = 0.0005
MAX_POSITION_PCT = 0.10
STOP_LOSS_PCT = 0.02
TAKE_PROFIT_PCT = 0.04
MAX_DRAWDOWN_RESET = 0.20
CRYPTO_SYMBOLS = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL"}
STOCK_SYMBOLS = ["AAPL", "MSFT", "SPY"]
COINGECKO_BASE = "https://api.coingecko.com/api/v3"
COINGECKO_PRICE_URL = f"{COINGECKO_BASE}/simple/price"
COINGECKO_CALL_DELAY = 4.0
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOG_DIR  = os.path.join(BASE_DIR, "logs")
DB_PATH  = os.path.join(DATA_DIR, "paper_trades.json")
