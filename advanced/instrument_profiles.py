"""
Multi-Market Intelligence Profiles for GoldBot v3.0 — Phase 15.
Defines unique analytical weightings and session focus for each supported instrument.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from .errors import ValidationError

PROFILES = {
    "XAU/USD": {
        "label": "Gold Spot",
        "decimals": 2,
        "primary_session": "LONDON_NY_OVERLAP",
        "primary_weights": {
            "SMC_ICT": 0.35,
            "LIQUIDITY": 0.25,
            "DXY_YIELD": 0.20,
            "MACRO": 0.10,
            "MOMENTUM": 0.10
        },
        "description": "High weight on Smart Money Concepts, yield differentials, and USD index correlation."
    },
    "BTC/USD": {
        "label": "Bitcoin Spot",
        "decimals": 0,
        "primary_session": "24_7_GLOBAL",
        "primary_weights": {
            "SMC_ICT": 0.20,
            "LIQUIDITY": 0.30,
            "VOLATILITY": 0.25,
            "MOMENTUM": 0.15,
            "MACRO": 0.10
        },
        "description": "High weight on orderbook liquidity pools, global funding rate volatility, and momentum."
    },
    "EUR/USD": {
        "label": "Euro Spot",
        "decimals": 2,
        "primary_session": "LONDON",
        "primary_weights": {
            "MACRO": 0.30,
            "SMC_ICT": 0.25,
            "LIQUIDITY": 0.20,
            "MOMENTUM": 0.15,
            "CORRELATION": 0.10
        },
        "description": "High weight on macroeconomic interest-rate differentials and London liquidity sweeps."
    },
    "NAS100": {
        "label": "Nasdaq 100",
        "decimals": 0,
        "primary_session": "NEW_YORK",
        "primary_weights": {
            "VOLATILITY": 0.30,
            "SMC_ICT": 0.25,
            "LIQUIDITY": 0.20,
            "MOMENTUM": 0.15,
            "MACRO": 0.10
        },
        "description": "High weight on index component correlations, NY opening ranges, and volatility breakouts."
    }
}

# Fallback generic profile
DEFAULT_PROFILE = {
    "label": "Generic Spot",
    "decimals": 2,
    "primary_session": "OVERLAP",
    "primary_weights": {
        "SMC_ICT": 0.25,
        "LIQUIDITY": 0.25,
        "VOLATILITY": 0.25,
        "MOMENTUM": 0.25
    },
    "description": "Equally weighted generic technical profile."
}

def get_instrument_profile(instrument: str) -> Dict[str, Any]:
    """Retrieve the custom analytical configuration profile for an instrument."""
    from .market import resolve_instrument, supported_instruments
    try:
        inst = resolve_instrument(instrument)
        symbol = inst["td"]
    except Exception as e:
        return {"ok": False, "reason": f"Instrument '{instrument}' is not supported. Supported: {supported_instruments()}"}

    profile = PROFILES.get(symbol, DEFAULT_PROFILE)
    return {
        "ok": True,
        "instrument": symbol,
        "label": profile["label"],
        "decimals": profile["decimals"],
        "primary_session": profile["primary_session"],
        "weights": profile["primary_weights"],
        "description": profile["description"],
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
