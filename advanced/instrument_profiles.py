"""
Multi-Market Intelligence Profiles for GoldBot v3.0 — Phase 16.

Defines instrument-specific analytical profiles, session focus, volatility
behavior, applicable strategy weightings, and market characteristics for every
supported instrument. The pipeline uses these profiles to adapt its interpretation
of the same technical evidence to the specific market being analyzed.

DO NOT invent market data. All values are deterministic configuration based on
well-established market characteristics.
"""
from datetime import datetime, timezone
from typing import Dict, Any

from .errors import ValidationError

PROFILES: Dict[str, Dict[str, Any]] = {
    "XAU/USD": {
        "label": "Gold Spot (XAU/USD)",
        "asset_class": "METAL",
        "market_type": "SPOT",
        "decimals": 2,
        "primary_session": "LONDON_NY_OVERLAP",
        "market_hours": "23/5 (Sun 22:00 UTC — Fri 22:00 UTC)",
        "volatility_profile": "HIGH",
        "liquidity_profile": "VERY_HIGH",
        "spread_profile": "LOW_TO_MEDIUM",
        "typical_gap_behavior": "WEEKEND_GAPS_POSSIBLE",
        "trend_behavior": "STRONG_TRENDING — follows macro DXY, yields, risk-off",
        "mean_reversion_behavior": "MODERATE — respects SMC structure, OBs, FVGs",
        "news_sensitivity": "VERY_HIGH — CPI, Fed, NFP, geopolitical",
        "timeframe_suitability": ["5m", "1h", "4h"],
        "execution_characteristics": "Tight spreads, very liquid, SMC sweeps common",
        "primary_weights": {
            "SMC_ICT": 0.35,
            "LIQUIDITY": 0.25,
            "DXY_YIELD": 0.20,
            "MACRO": 0.10,
            "MOMENTUM": 0.10
        },
        "description": "Primary instrument. High weight on Smart Money Concepts, yield differentials, DXY inverse correlation, and news-driven macro risk-off flows."
    },
    "XAG/USD": {
        "label": "Silver Spot (XAG/USD)",
        "asset_class": "METAL",
        "market_type": "SPOT",
        "decimals": 2,
        "primary_session": "LONDON_NY_OVERLAP",
        "market_hours": "23/5",
        "volatility_profile": "VERY_HIGH",
        "liquidity_profile": "HIGH",
        "spread_profile": "MEDIUM",
        "typical_gap_behavior": "WEEKEND_GAPS_COMMON",
        "trend_behavior": "STRONG_TRENDING — follows Gold + industrial demand",
        "mean_reversion_behavior": "LOW — tends to overshoot Gold moves",
        "news_sensitivity": "HIGH — follows Gold + manufacturing PMI",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Higher spreads than Gold, more volatile, gold-ratio plays",
        "primary_weights": {
            "SMC_ICT": 0.30,
            "LIQUIDITY": 0.25,
            "MOMENTUM": 0.20,
            "VOLATILITY": 0.15,
            "MACRO": 0.10
        },
        "description": "Silver follows Gold's macro drivers but with amplified volatility. Higher momentum weighting due to overshoot tendency."
    },
    "BTC/USD": {
        "label": "Bitcoin Spot (BTC/USD)",
        "asset_class": "CRYPTO",
        "market_type": "SPOT",
        "decimals": 0,
        "primary_session": "24_7_GLOBAL",
        "market_hours": "24/7",
        "volatility_profile": "EXTREME",
        "liquidity_profile": "HIGH",
        "spread_profile": "VARIABLE",
        "typical_gap_behavior": "NO_GAPS — continuous 24/7 trading",
        "trend_behavior": "STRONG_TRENDING — halving cycles, liquidity sweeps",
        "mean_reversion_behavior": "LOW — volatile, extended trends",
        "news_sensitivity": "HIGH — ETF flows, regulation, on-chain events",
        "timeframe_suitability": ["1h", "4h", "1d"],
        "execution_characteristics": "24/7, high volatility, wider SL required",
        "primary_weights": {
            "SMC_ICT": 0.20,
            "LIQUIDITY": 0.30,
            "VOLATILITY": 0.25,
            "MOMENTUM": 0.15,
            "MACRO": 0.10
        },
        "description": "24/7 crypto market. High weight on liquidity sweeps and volatility breakouts. No weekend gap risk. Extended trend persistence."
    },
    "ETH/USD": {
        "label": "Ethereum Spot (ETH/USD)",
        "asset_class": "CRYPTO",
        "market_type": "SPOT",
        "decimals": 0,
        "primary_session": "24_7_GLOBAL",
        "market_hours": "24/7",
        "volatility_profile": "EXTREME",
        "liquidity_profile": "HIGH",
        "spread_profile": "VARIABLE",
        "typical_gap_behavior": "NO_GAPS",
        "trend_behavior": "FOLLOWS_BTC — beta to Bitcoin with DeFi premium",
        "mean_reversion_behavior": "LOW",
        "news_sensitivity": "HIGH — upgrades, gas fees, DeFi TVL",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Highly correlated to BTC, wider ATR",
        "primary_weights": {
            "SMC_ICT": 0.20,
            "LIQUIDITY": 0.30,
            "VOLATILITY": 0.25,
            "MOMENTUM": 0.15,
            "MACRO": 0.10
        },
        "description": "Ethereum follows Bitcoin's macro structure with added DeFi-driven volatility. BTC correlation > 0.85."
    },
    "NIFTY": {
        "label": "Nifty 50 Index (NSE)",
        "asset_class": "EQUITY_INDEX",
        "market_type": "INDEX",
        "decimals": 0,
        "primary_session": "INDIA_NSE",
        "market_hours": "Mon-Fri 09:15-15:30 IST (03:45-10:00 UTC)",
        "volatility_profile": "MEDIUM_HIGH",
        "liquidity_profile": "VERY_HIGH",
        "spread_profile": "LOW",
        "typical_gap_behavior": "GAPS_COMMON — overnight US futures, global events",
        "trend_behavior": "TREND_AND_RANGE — FII flows, budget events, global risk",
        "mean_reversion_behavior": "HIGH — institutional support at key levels",
        "news_sensitivity": "HIGH — RBI policy, FII/DII data, US Fed, budget",
        "timeframe_suitability": ["5m", "1h", "4h"],
        "execution_characteristics": "NSE session only, high gap risk at open, derivatives driven",
        "primary_weights": {
            "SMC_ICT": 0.25,
            "MOMENTUM": 0.25,
            "LIQUIDITY": 0.20,
            "MACRO": 0.20,
            "VOLATILITY": 0.10
        },
        "description": "India's primary equity index. Session-bound (NSE hours only). High FII sensitivity. Gap risk from US overnight. Budget and RBI events are major catalysts."
    },
    "SENSEX": {
        "label": "BSE Sensex (BSE)",
        "asset_class": "EQUITY_INDEX",
        "market_type": "INDEX",
        "decimals": 0,
        "primary_session": "INDIA_BSE",
        "market_hours": "Mon-Fri 09:15-15:30 IST",
        "volatility_profile": "MEDIUM_HIGH",
        "liquidity_profile": "HIGH",
        "spread_profile": "LOW",
        "typical_gap_behavior": "GAPS_COMMON",
        "trend_behavior": "HIGHLY_CORRELATED_TO_NIFTY",
        "mean_reversion_behavior": "HIGH",
        "news_sensitivity": "HIGH",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "BSE session, closely tracks Nifty 50",
        "primary_weights": {
            "SMC_ICT": 0.25,
            "MOMENTUM": 0.25,
            "LIQUIDITY": 0.20,
            "MACRO": 0.20,
            "VOLATILITY": 0.10
        },
        "description": "BSE benchmark index. Virtually identical to Nifty 50 profile. BSE session only."
    },
    "US30": {
        "label": "Dow Jones Industrial Average (US30)",
        "asset_class": "EQUITY_INDEX",
        "market_type": "INDEX",
        "decimals": 0,
        "primary_session": "NEW_YORK",
        "market_hours": "Mon-Fri 09:30-16:00 EST (14:30-21:00 UTC)",
        "volatility_profile": "MEDIUM_HIGH",
        "liquidity_profile": "VERY_HIGH",
        "spread_profile": "LOW",
        "typical_gap_behavior": "GAPS_AT_OPEN — pre-market futures adjust overnight",
        "trend_behavior": "STRONG_TRENDING — Fed policy, earnings, macro",
        "mean_reversion_behavior": "MODERATE",
        "news_sensitivity": "VERY_HIGH — FOMC, NFP, earnings, CPI",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "NYSE/Nasdaq hours, high impact during US open",
        "primary_weights": {
            "MOMENTUM": 0.30,
            "SMC_ICT": 0.25,
            "LIQUIDITY": 0.20,
            "MACRO": 0.15,
            "VOLATILITY": 0.10
        },
        "description": "US equity benchmark. Fed policy and earnings dominate. Strong NY session momentum."
    },
    "US500": {
        "label": "S&P 500 Index (US500)",
        "asset_class": "EQUITY_INDEX",
        "market_type": "INDEX",
        "decimals": 0,
        "primary_session": "NEW_YORK",
        "market_hours": "Mon-Fri 09:30-16:00 EST",
        "volatility_profile": "MEDIUM_HIGH",
        "liquidity_profile": "VERY_HIGH",
        "spread_profile": "VERY_LOW",
        "typical_gap_behavior": "GAPS_AT_OPEN",
        "trend_behavior": "STRONG_TRENDING — earnings, macro, Fed",
        "mean_reversion_behavior": "MODERATE",
        "news_sensitivity": "VERY_HIGH",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Broadest US equity benchmark, very liquid",
        "primary_weights": {
            "MOMENTUM": 0.30,
            "SMC_ICT": 0.25,
            "LIQUIDITY": 0.20,
            "MACRO": 0.15,
            "VOLATILITY": 0.10
        },
        "description": "Broadest US equity benchmark. Similar to US30 but broader sector exposure."
    },
    "NAS100": {
        "label": "Nasdaq 100 (NAS100)",
        "asset_class": "EQUITY_INDEX",
        "market_type": "INDEX",
        "decimals": 0,
        "primary_session": "NEW_YORK",
        "market_hours": "Mon-Fri 09:30-16:00 EST",
        "volatility_profile": "HIGH",
        "liquidity_profile": "VERY_HIGH",
        "spread_profile": "LOW",
        "typical_gap_behavior": "GAPS_AT_OPEN — tech earnings",
        "trend_behavior": "STRONG_TRENDING — tech sector, rate-sensitive",
        "mean_reversion_behavior": "LOW TO MODERATE",
        "news_sensitivity": "VERY_HIGH — big tech earnings, rates, AI news",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Tech-heavy, higher beta than SPX",
        "primary_weights": {
            "VOLATILITY": 0.30,
            "SMC_ICT": 0.25,
            "LIQUIDITY": 0.20,
            "MOMENTUM": 0.15,
            "MACRO": 0.10
        },
        "description": "Tech-dominated US index. High volatility, very rate-sensitive. Big tech earnings catalysts."
    },
    "EUR/USD": {
        "label": "Euro / US Dollar (EUR/USD)",
        "asset_class": "FOREX",
        "market_type": "SPOT",
        "decimals": 4,
        "primary_session": "LONDON",
        "market_hours": "23/5 (Sun 22:00 UTC — Fri 22:00 UTC)",
        "volatility_profile": "MEDIUM",
        "liquidity_profile": "VERY_HIGH — most liquid FX pair",
        "spread_profile": "VERY_LOW",
        "typical_gap_behavior": "WEEKEND_GAPS_SMALL",
        "trend_behavior": "MODERATE — ECB vs Fed rate differentials drive extended trends",
        "mean_reversion_behavior": "HIGH — tight range periods between macro events",
        "news_sensitivity": "VERY_HIGH — ECB, Fed, CPI, NFP, GDP",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Tightest spreads, most liquid, London and NY sessions dominate",
        "primary_weights": {
            "MACRO": 0.30,
            "SMC_ICT": 0.25,
            "LIQUIDITY": 0.20,
            "MOMENTUM": 0.15,
            "CORRELATION": 0.10
        },
        "description": "World's most liquid FX pair. Macro interest-rate differentials dominant. London liquidity sweeps characteristic."
    },
    "GBP/USD": {
        "label": "British Pound / US Dollar (GBP/USD)",
        "asset_class": "FOREX",
        "market_type": "SPOT",
        "decimals": 4,
        "primary_session": "LONDON",
        "market_hours": "23/5",
        "volatility_profile": "MEDIUM_HIGH",
        "liquidity_profile": "HIGH",
        "spread_profile": "LOW",
        "typical_gap_behavior": "WEEKEND_GAPS_POSSIBLE",
        "trend_behavior": "VOLATILE — BoE policy, political events (Brexit legacy)",
        "mean_reversion_behavior": "MODERATE",
        "news_sensitivity": "VERY_HIGH — BoE, UK CPI, political risk, US data",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Higher volatility than EUR/USD, London session primary",
        "primary_weights": {
            "MACRO": 0.28,
            "SMC_ICT": 0.27,
            "LIQUIDITY": 0.20,
            "MOMENTUM": 0.15,
            "VOLATILITY": 0.10
        },
        "description": "Cable — higher volatility than EUR/USD. BoE and UK political events add premium uncertainty."
    },
    "USD/JPY": {
        "label": "US Dollar / Japanese Yen (USD/JPY)",
        "asset_class": "FOREX",
        "market_type": "SPOT",
        "decimals": 2,
        "primary_session": "TOKYO_NY",
        "market_hours": "23/5",
        "volatility_profile": "MEDIUM",
        "liquidity_profile": "VERY_HIGH",
        "spread_profile": "VERY_LOW",
        "typical_gap_behavior": "WEEKEND_GAPS_SMALL",
        "trend_behavior": "STRONG_TRENDING — BoJ intervention risk, carry trade dynamics",
        "mean_reversion_behavior": "LOW — carry trade sustains trends",
        "news_sensitivity": "VERY_HIGH — BoJ policy, intervention risk, US yields",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "Tokyo and NY sessions primary, intervention spikes",
        "primary_weights": {
            "MACRO": 0.30,
            "MOMENTUM": 0.25,
            "SMC_ICT": 0.20,
            "LIQUIDITY": 0.15,
            "VOLATILITY": 0.10
        },
        "description": "Carry trade dominant. BoJ intervention creates sharp reversals. US-Japan yield differential drives sustained trends."
    },
    "USD/INR": {
        "label": "US Dollar / Indian Rupee (USD/INR)",
        "asset_class": "FOREX",
        "market_type": "SPOT_ONSHORE",
        "decimals": 2,
        "primary_session": "INDIA_NSE",
        "market_hours": "Mon-Fri 09:00-17:00 IST (03:30-11:30 UTC)",
        "volatility_profile": "LOW_TO_MEDIUM",
        "liquidity_profile": "MEDIUM — RBI-managed",
        "spread_profile": "MEDIUM",
        "typical_gap_behavior": "OVERNIGHT_GAPS — RBI intervention",
        "trend_behavior": "SLOW_TRENDING — RBI actively manages range",
        "mean_reversion_behavior": "VERY_HIGH — RBI intervention at extremes",
        "news_sensitivity": "HIGH — RBI policy, CAD, FII flows, crude oil",
        "timeframe_suitability": ["1h", "4h"],
        "execution_characteristics": "RBI-managed, low intraday range, session-bound",
        "primary_weights": {
            "MACRO": 0.35,
            "MOMENTUM": 0.25,
            "SMC_ICT": 0.20,
            "LIQUIDITY": 0.15,
            "VOLATILITY": 0.05
        },
        "description": "RBI-managed pair. Limited volatility. Strong mean-reversion at extremes. Session-bound (NSE hours). CAD and crude oil are key drivers."
    },
}

# Fallback generic profile for unknown instruments
DEFAULT_PROFILE: Dict[str, Any] = {
    "label": "Generic Instrument",
    "asset_class": "UNKNOWN",
    "market_type": "UNKNOWN",
    "decimals": 2,
    "primary_session": "OVERLAP",
    "market_hours": "Unknown",
    "volatility_profile": "UNKNOWN",
    "liquidity_profile": "UNKNOWN",
    "spread_profile": "UNKNOWN",
    "typical_gap_behavior": "UNKNOWN",
    "trend_behavior": "Use standard technical analysis",
    "mean_reversion_behavior": "Use standard technical analysis",
    "news_sensitivity": "UNKNOWN",
    "timeframe_suitability": ["1h", "4h"],
    "execution_characteristics": "Generic technical profile",
    "primary_weights": {
        "SMC_ICT": 0.25,
        "LIQUIDITY": 0.25,
        "VOLATILITY": 0.25,
        "MOMENTUM": 0.25
    },
    "description": "Equally weighted generic technical profile. No instrument-specific intelligence."
}


def get_instrument_profile(instrument: str) -> Dict[str, Any]:
    """
    Retrieve the analytical intelligence profile for an instrument.

    Returns the full instrument-specific profile including asset class, session,
    volatility, strategy weightings and execution characteristics. Falls back to
    DEFAULT_PROFILE for unsupported instruments rather than raising — the pipeline
    can still analyze them with generic weighting.
    """
    from .market import resolve_instrument, supported_instruments
    canonical = None
    try:
        inst = resolve_instrument(instrument)
        canonical = inst["td"]  # canonical key e.g. "XAU/USD", "NIFTY"
    except Exception:
        canonical = str(instrument).strip().upper() if instrument else None

    profile = PROFILES.get(canonical, DEFAULT_PROFILE)
    return {
        "ok": True,
        "instrument": canonical or instrument,
        "label": profile["label"],
        "asset_class": profile.get("asset_class", "UNKNOWN"),
        "market_type": profile.get("market_type", "UNKNOWN"),
        "decimals": profile["decimals"],
        "primary_session": profile["primary_session"],
        "market_hours": profile.get("market_hours", "Unknown"),
        "volatility_profile": profile.get("volatility_profile", "UNKNOWN"),
        "liquidity_profile": profile.get("liquidity_profile", "UNKNOWN"),
        "spread_profile": profile.get("spread_profile", "UNKNOWN"),
        "typical_gap_behavior": profile.get("typical_gap_behavior", "UNKNOWN"),
        "trend_behavior": profile.get("trend_behavior", ""),
        "mean_reversion_behavior": profile.get("mean_reversion_behavior", ""),
        "news_sensitivity": profile.get("news_sensitivity", "UNKNOWN"),
        "timeframe_suitability": profile.get("timeframe_suitability", ["1h", "4h"]),
        "execution_characteristics": profile.get("execution_characteristics", ""),
        "weights": profile["primary_weights"],
        "description": profile["description"],
        "is_default_profile": profile is DEFAULT_PROFILE,
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }


def list_supported_profiles() -> Dict[str, Any]:
    """Return all instruments that have a dedicated profile."""
    return {
        "ok": True,
        "profiled_instruments": sorted(PROFILES.keys()),
        "count": len(PROFILES),
        "timestamp_utc": datetime.now(timezone.utc).isoformat()
    }
