"""
Market Data Integrity & Normalization Contract for GoldBot.

Ensures every market snapshot consumed by Advanced Analyzing, Signal Orchestrator,
or the Deterministic Referee follows a canonical structure with explicit
freshness, basis integrity, and universe consistency flags.
"""

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional


@dataclass
class MarketDataContract:
    instrument: str
    timestamp: str
    price: float
    ohlcv: Dict[str, Any]             # {"1h": df/bars, "4h": df/bars, "1d": df/bars}
    timeframe: str = "1h"
    source: str = "twelve_data"
    price_type: str = "spot"           # spot vs futures
    bars_type: str = "futures"         # spot vs futures
    universe_consistent: bool = True   # True if price_type == bars_type
    basis_status: str = "aligned"      # "aligned" | "mixed_basis"
    freshness: str = "fresh"           # "fresh" | "stale"
    missing_data: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_market_context(cls, symbol: str, frames: Dict[str, Any], warnings: List[str]) -> "MarketDataContract":
        """Build a canonical MarketDataContract from market.get_market_context()."""
        frame_1h = frames.get("1h") or {}
        source_1h = str(frame_1h.get("source", "twelve_data"))
        stale_1h = bool(frame_1h.get("stale", False))

        # Extract live price
        live_price = float(frames.get("live_price") or 0.0)
        if live_price == 0.0:
            df_1h = frame_1h.get("df")
            if df_1h is not None and not df_1h.empty:
                col = "Close" if "Close" in df_1h.columns else "close"
                live_price = float(df_1h[col].iloc[-1])

        # Basis determination
        is_mixed = "gold-api.com" in source_1h or "futures" in source_1h
        price_type = "spot" if "gold-api" in source_1h or "spot" in source_1h.lower() else "futures"
        bars_type = "futures" if "COMEX" in source_1h or "GC=F" in source_1h else "spot"
        universe_consistent = (price_type == bars_type)
        basis_status = "aligned" if universe_consistent else "mixed_basis"
        freshness = "stale" if stale_1h else "fresh"

        missing = []
        if not frames.get("1h"): missing.append("1h_candles")
        if not frames.get("4h"): missing.append("4h_candles")

        # Run Dual-Feed Reconciliation
        from .data_reconciler import reconcile_market_feeds
        recon = reconcile_market_feeds(symbol, frames, warnings)

        return cls(
            instrument=symbol,
            timestamp=datetime.now(timezone.utc).isoformat(),
            price=recon["primary_price"],
            ohlcv=frames,
            timeframe="1h",
            source=recon["primary_source"],
            price_type=price_type,
            bars_type=bars_type,
            universe_consistent=universe_consistent,
            basis_status=recon["basis_status"],
            freshness=recon["freshness"],
            missing_data=missing,
            warnings=list(warnings) + ([recon["reason"]] if recon["status"] != "ALIGNED" else [])
        )
