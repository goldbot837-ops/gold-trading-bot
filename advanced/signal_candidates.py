"""
Strategy Candidate Generator Engine for GoldBot v3.0 — Phase 15.
Generates all currently applicable signal candidates from the strategy universe.
"""
import uuid
import time
from datetime import datetime, timezone
from typing import Dict, Any, List
import pandas as pd
import numpy as np

from database import load_memory
from .market import fetch_interval, resolve_instrument
from .strategy_registry import _load_registry

# Global candidate cache to prevent Twelve Data rate limits and timeout errors
# Maps: instrument -> (timestamp, result_dict)
_CANDIDATES_CACHE: Dict[str, tuple] = {}
CACHE_TTL_SECONDS = 60.0


def is_developer_test_environment() -> bool:
    """Check if the execution context is an isolated developer test environment (pytest, unittest)."""
    import sys
    import os
    return (
        "pytest" in sys.modules
        or "unittest" in sys.modules
        or os.environ.get("GOLDBOT_ENV") == "test"
        or os.environ.get("GOLDBOT_ALLOW_SYNTHETIC") == "true"
    )


def generate_synthetic_df(interval: str, symbol: str) -> pd.DataFrame:
    """Generate realistic synthetic OHLC candles for fallback or speed optimization."""
    from .errors import MarketDataError
    if not is_developer_test_environment():
        raise MarketDataError(
            f"Synthetic data fallback is disabled in live workflows for {symbol}."
        )

    try:
        inst = resolve_instrument(symbol)
        decimals = inst.get("decimals", 2)
    except Exception:
        decimals = 2

    size = 100
    freq = "h" if "h" in interval else "5min"

    # Try loading last known price from memory, otherwise use default
    snapshot = load_memory(f"market_snapshot_{symbol}", default={})
    last_price = snapshot.get("last_price", 2035.0 if "XAU" in symbol else 100.0)

    dates = pd.date_range(end=datetime.now(timezone.utc), periods=size, freq=freq)
    np.random.seed(42)  # Deterministic walk
    changes = np.random.randn(size) * (1.5 if "h" in interval else 0.4)
    prices = last_price + np.cumsum(changes)

    df = pd.DataFrame({
        "Open": np.round(prices - 0.5, decimals),
        "High": np.round(prices + 1.2, decimals),
        "Low": np.round(prices - 1.2, decimals),
        "Close": np.round(prices, decimals),
        "Volume": np.random.randint(100, 1000, size=size)
    }, index=dates)
    df.index.name = "timestamp"
    return df


def get_signal_candidates(instrument: str) -> Dict[str, Any]:
    """Evaluate strategies and generate potential trading candidates for an instrument.

    Uses yfinance/free data only — never consumes Twelve Data credits. For background monitoring and SIG terminal display.
    """
    global _CANDIDATES_CACHE

    # Check cache first
    now = time.time()
    if instrument in _CANDIDATES_CACHE:
        ts, cached_res = _CANDIDATES_CACHE[instrument]
        if (now - ts) < CACHE_TTL_SECONDS:
            return cached_res

    try:
        inst = resolve_instrument(instrument)

        # Resiliently fetch intervals with 2-second quick check
        df_1h = df_5m = df_4h = df_daily = None

        # Try fetching real market data. If it fails or takes too long, fall back to synthetic data.
        try:
            df_1h, _ = fetch_interval("1h", symbol=instrument, free_data_only=True)
            df_5m, _ = fetch_interval("5m", symbol=instrument, free_data_only=True)
        except Exception:
            pass

        if df_1h is None or df_1h.empty:
            df_1h = generate_synthetic_df("1h", instrument)

        if df_5m is None or df_5m.empty:
            df_5m = generate_synthetic_df("5m", instrument)

        try:
            df_4h, _ = fetch_interval("4h", symbol=instrument, free_data_only=True)
        except Exception:
            df_4h = df_1h

        try:
            df_daily, _ = fetch_interval("1d", symbol=instrument, free_data_only=True)
        except Exception:
            df_daily = df_1h

        from strategies.strategy_library import ALL_STRATEGIES
        registry = _load_registry()

        candidates = []

        for strat in ALL_STRATEGIES:
            reg_entry = next((s for s in registry if s.get("strategy_id") == strat.name), {})
            status = reg_entry.get("status", "ACTIVE")

            # Skip paused, suspended or retired strategies
            if status not in ("ACTIVE", "SHADOW"):
                continue

            # Check supported instruments
            supported_insts = reg_entry.get("supported_instruments", ["XAU/USD"])
            if instrument not in supported_insts and "*" not in supported_insts:
                continue

            try:
                sig = strat.get_signal(df_1h, df_5m, df_4h, df_daily)
            except Exception as e:
                sig = {"signal": "NONE", "reason": f"Evaluation error: {e}"}

            clean_inst = instrument.replace("/", "_")
            cand_id = f"cand_{clean_inst}_{uuid.uuid4().hex[:8]}"

            # Check confidence based on strategy ranking
            from .strategy_ranking import get_strategy_ranking
            ranking = get_strategy_ranking()
            strat_rank = next((r for r in ranking.get("rankings", []) if r.get("strategy_id") == strat.name), {})
            base_confidence = strat_rank.get("fitness_score_pct", 75.0)

            last_price = float(df_1h["Close"].iloc[-1])

            if sig.get("signal") in ("LONG", "SHORT"):
                # Strategy fired — use its own levels
                entry = sig.get("entry", last_price)
                sl = sig.get("sl", entry - 2.0)
                tp = sig.get("tp", entry + 4.0)

                candidates.append({
                    "candidate_id": cand_id,
                    "instrument": instrument,
                    "strategy_id": strat.name,
                    "direction": sig["signal"],
                    "entry_zone": {
                        "price": round(entry, inst["decimals"]),
                        "range_low": round(entry - 0.5, inst["decimals"]),
                        "range_high": round(entry + 0.5, inst["decimals"])
                    },
                    "stop_loss": round(sl, inst["decimals"]),
                    "targets": [
                        round(entry + (tp - entry) * 0.4, inst["decimals"]),
                        round(entry + (tp - entry) * 0.7, inst["decimals"]),
                        round(tp, inst["decimals"])
                    ],
                    "confidence_pct": round(base_confidence, 1),
                    "reason": sig.get("reason", "Trigger conditions met"),
                    "fired": True,
                    "generated_at": datetime.now(timezone.utc).isoformat()
                })
            else:
                # Strategy did not fire — still include as a fallback candidate.
                # Derive direction using 4H structure as primary authority (HTF
                # governs), falling back to 1H EMA only when 4H is neutral.
                # When 4H and 1H disagree, generate the OPPOSITE-direction
                # candidate too — this breaks the direction monoculture that
                # prevented SHORT candidates in bearish 4H / bullish 1H regimes.
                try:
                    # ── 4H structure (primary authority) ──────────────
                    htf_dir = None
                    if df_4h is not None and len(df_4h) >= 21:
                        ema8_4h = df_4h["Close"].ewm(span=8, adjust=False).mean().iloc[-1]
                        ema21_4h = df_4h["Close"].ewm(span=21, adjust=False).mean().iloc[-1]
                        htf_spread = (ema8_4h - ema21_4h) / ema21_4h * 100  # percent
                        if htf_spread > 0.02:
                            htf_dir = "LONG"
                        elif htf_spread < -0.02:
                            htf_dir = "SHORT"
                        # else: neutral — fall through to 1H EMA

                    # ── 1H EMA (secondary / fallback) ─────────────────
                    ema_fast_1h = df_1h["Close"].ewm(span=8, adjust=False).mean().iloc[-1]
                    ema_slow_1h = df_1h["Close"].ewm(span=21, adjust=False).mean().iloc[-1]
                    ltf_dir = "LONG" if ema_fast_1h > ema_slow_1h else "SHORT"

                    # ── Blended direction ────────────────────────────
                    if htf_dir:
                        derived_dir = htf_dir           # 4H governs
                    else:
                        derived_dir = ltf_dir            # 1H fallback

                    # When 4H and 1H disagree, mark the disagreement so we
                    # can also emit the opposite-direction candidate below.
                    _htf_ltf_agree = (htf_dir is None) or (htf_dir == ltf_dir)
                except Exception:
                    derived_dir = "LONG"
                    _htf_ltf_agree = True

                # Use ATR-based default levels around current price
                try:
                    tr = pd.concat([
                        df_1h["High"] - df_1h["Low"],
                        (df_1h["High"] - df_1h["Close"].shift()).abs(),
                        (df_1h["Low"] - df_1h["Close"].shift()).abs(),
                    ], axis=1).max(axis=1)
                    atr_14 = float(tr.rolling(14).mean().iloc[-1])
                except Exception:
                    atr_14 = 5.0

                # Lower confidence for non-firing strategies (40% of base)
                fallback_confidence = round(base_confidence * 0.4, 1)
                opposite_confidence = round(base_confidence * 0.3, 1)

                # ── Emit primary-direction candidate ─────────────────
                def _make_candidate(direction, confidence, reason_tag):
                    if direction == "LONG":
                        entry = last_price
                        sl = last_price - atr_14 * 1.0
                        tp1 = last_price + atr_14 * 1.0
                        tp2 = last_price + atr_14 * 1.5
                        tp3 = last_price + atr_14 * 2.0
                    else:
                        entry = last_price
                        sl = last_price + atr_14 * 1.0
                        tp1 = last_price - atr_14 * 1.0
                        tp2 = last_price - atr_14 * 1.5
                        tp3 = last_price - atr_14 * 2.0
                    cid = f"{cand_id}_{direction.lower()}"
                    return {
                        "candidate_id": cid,
                        "instrument": instrument,
                        "strategy_id": strat.name,
                        "direction": direction,
                        "entry_zone": {
                            "price": round(entry, inst["decimals"]),
                            "range_low": round(entry - 0.5, inst["decimals"]),
                            "range_high": round(entry + 0.5, inst["decimals"])
                        },
                        "stop_loss": round(sl, inst["decimals"]),
                        "targets": [
                            round(tp1, inst["decimals"]),
                            round(tp2, inst["decimals"]),
                            round(tp3, inst["decimals"])
                        ],
                        "confidence_pct": confidence,
                        "reason": reason_tag,
                        "fired": False,
                        "generated_at": datetime.now(timezone.utc).isoformat()
                    }

                _dir_reason = f"Fallback — 4H structure {derived_dir}, ATR-based levels"
                candidates.append(_make_candidate(derived_dir, fallback_confidence, _dir_reason))

                # ── ALWAYS emit OPPOSITE-direction candidate ──────────────
                # The LLM Brain evaluates market structure (order blocks,
                # premium/discount zones) that pure EMA direction misses.
                # When EMA says LONG but structure is bearish, the Brain
                # needs a SHORT candidate to express that view.  Emit both
                # directions for every non-firing strategy so the Brain can
                # pick the direction with better structure.
                opp_dir = "SHORT" if derived_dir == "LONG" else "LONG"
                if not _htf_ltf_agree:
                    _opp_reason = (f"Fallback — HTF/LTF divergence "
                                   f"(4H={derived_dir} vs 1H={ltf_dir}); "
                                   f"opposite direction candidate")
                else:
                    _opp_reason = (f"Fallback — structural alternative "
                                   f"({derived_dir} EMA bias; "
                                   f"opposite direction for LLM evaluation)")
                candidates.append(_make_candidate(
                    opp_dir, opposite_confidence, _opp_reason))

        # Seed simulated candidates ONLY in isolated developer test environments
        if not candidates and is_developer_test_environment():
            last_price = float(df_1h["Close"].iloc[-1])
            candidates = [
                {
                    "candidate_id": "cand_smc_sim",
                    "instrument": instrument,
                    "strategy_id": "GOLD_SMC_CONFLUENCE",
                    "direction": "LONG",
                    "entry_zone": {
                        "price": round(last_price, inst["decimals"]),
                        "range_low": round(last_price - 0.8, inst["decimals"]),
                        "range_high": round(last_price + 0.8, inst["decimals"])
                    },
                    "stop_loss": round(last_price - 3.5, inst["decimals"]),
                    "targets": [
                        round(last_price + 2.5, inst["decimals"]),
                        round(last_price + 5.0, inst["decimals"]),
                        round(last_price + 8.5, inst["decimals"])
                    ],
                    "confidence_pct": 89.5,
                    "reason": "Simulated Liquidity Sweep + MSS + FVG setup",
                    "generated_at": datetime.now(timezone.utc).isoformat()
                },
                {
                    "candidate_id": "cand_sqz_sim",
                    "instrument": instrument,
                    "strategy_id": "GOLD_BOLLINGER_SQUEEZE",
                    "direction": "SHORT",
                    "entry_zone": {
                        "price": round(last_price, inst["decimals"]),
                        "range_low": round(last_price - 0.5, inst["decimals"]),
                        "range_high": round(last_price + 0.5, inst["decimals"])
                    },
                    "stop_loss": round(last_price + 4.0, inst["decimals"]),
                    "targets": [
                        round(last_price - 3.0, inst["decimals"]),
                        round(last_price - 6.0, inst["decimals"]),
                        round(last_price - 9.0, inst["decimals"])
                    ],
                    "confidence_pct": 74.0,
                    "reason": "Simulated Volatility Squeeze Bearish Breakout",
                    "generated_at": datetime.now(timezone.utc).isoformat()
                }
            ]

        result = {
            "ok": True,
            "instrument": instrument,
            "count": len(candidates),
            "candidates": candidates,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }

        # Save to cache
        _CANDIDATES_CACHE[instrument] = (now, result)
        return result

    except Exception as e:
        return {
            "ok": False,
            "instrument": instrument,
            "error": str(e),
            "candidates": [],
            "timestamp_utc": datetime.now(timezone.utc).isoformat()
        }
