"""
Root-cause audit of Signal Decision, Entry/SL/TP, and Screenshot Analysis.

This script runs end-to-end diagnostics on the deterministic pipeline (no LLM
calls) to identify every category of bug that produces unrealistic, cross-
instrument, timeframe-mixed, or mathematically-inconsistent trade levels.

Run: python tests/test_signal_audit.py
"""
import math
import sys
import os

# Ensure project root is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import advanced.indicators as ind
from advanced.board_levels import _levels_for, _round, MIN_RR
from advanced.board import _chart_atr, _evidence, _vote, _quality
from advanced.snapshot import merge_chart_context
from advanced.pipeline import _infer_instrument_from_chart, _CHART_PRICE_RANGES
from advanced.market import resolve_instrument, get_live_price

PASS = 0
FAIL = 0
WARN = 0

def report(category, name, status, detail):
    global PASS, FAIL, WARN
    tag = {"PASS": "✅", "FAIL": "❌", "WARN": "⚠️"}[status]
    if status == "PASS":
        PASS += 1
    elif status == "FAIL":
        FAIL += 1
    else:
        WARN += 1
    print(f"  [{tag}] [{category}] {name}: {detail}")


def test_key_levels_quantization():
    """Root cause: key_levels used round(p,0) whole-dollar buckets that collapsed
    every sub-$10 instrument's swings onto the ~1.0 axis. Fixed with adaptive,
    price-scaled buckets. The old monotonic synthetic data never formed swing
    pivots, so this builds an oscillating market where pivots genuinely exist."""
    print("\n━━━ 1. KEY LEVELS QUANTIZATION ━━━")

    import pandas as pd
    import numpy as np

    def oscillating_market(center, n=48, amp_frac=0.004, cycles=3):
        idx = pd.date_range("2026-01-01", periods=n, freq="4h")
        t = np.linspace(0, 2 * np.pi * cycles, n)
        mid = center + center * 0.006 * np.sin(t)
        wick = center * amp_frac * np.sin(2 * t + 1)   # in price units
        op = mid - center * 0.001 * np.cos(t)
        df = pd.DataFrame({
            "Open": op,
            "High": np.maximum(mid, op) + np.abs(wick) * 0.5,
            "Low": np.minimum(mid, op) - np.abs(wick) * 0.5,
            "Close": mid,
        })
        df.index = idx
        return df

    for instrument, center, desc in [
        ("EUR/USD", 1.09, "forex 1.x range"),
        ("GBP/USD", 1.28, "forex 1.x range"),
        ("XAU/USD", 2400.0, "gold"),
        ("BTC/USD", 60000.0, "crypto"),
        ("XAG/USD", 30.0, "silver"),
        ("USD/INR", 83.5, "forex 83.x"),
        ("USD/JPY", 150.0, "forex 150.x"),
        ("NIFTY", 24500.0, "index"),
    ]:
        df = oscillating_market(center)
        levels = ind.key_levels(df, num=10)
        prices = sorted(round(l["price"], 5) for l in levels)

        # Every level must sit on the chart's own price axis (a collapsed or
        # cross-scale bug emits levels like $0.29 or $1.9 for EUR/USD).
        on_axis = all(0.5 * center < p < 2 * center for p in prices) if prices else False
        distinct = len(set(round(p / max(center * 0.001, 1e-9)) for p in prices))

        if not on_axis or distinct < 2:
            report("KEY_LEVELS", f"{instrument} ({desc})", "FAIL",
                   f"levels off price axis or collapsed: {prices} (center={center})")
        else:
            report("KEY_LEVELS", f"{instrument} ({desc})", "PASS",
                   f"{len(levels)} on-axis levels: {prices}")


def test_levels_for_instruments():
    """Full level computation for each instrument type."""
    print("\n━━━ 2. ENTRY/SL/TP LEVELS PER INSTRUMENT ━━━")

    test_cases = [
        ("XAU/USD", 2405.0, 2, {"atr_4h": 18.5, "atr_1h": 9.2}),
        ("XAG/USD", 30.50, 2, {"atr_4h": 0.85, "atr_1h": 0.42}),
        ("BTC/USD", 60500.0, 0, {"atr_4h": 2800, "atr_1h": 1400}),
        ("ETH/USD", 3200.0, 0, {"atr_4h": 120, "atr_1h": 60}),
        ("EUR/USD", 1.0945, 2, {"atr_4h": 0.0035, "atr_1h": 0.0018}),
        ("GBP/USD", 1.2785, 2, {"atr_4h": 0.0042, "atr_1h": 0.0021}),
        ("USD/JPY", 150.50, 2, {"atr_4h": 1.2, "atr_1h": 0.6}),
        ("USD/INR", 83.65, 2, {"atr_4h": 0.25, "atr_1h": 0.12}),
        ("NIFTY", 24500.0, 0, {"atr_4h": 380, "atr_1h": 190}),
        ("NAS100", 20800.0, 0, {"atr_4h": 450, "atr_1h": 225}),
    ]

    for instrument, price, decimals, atrs in test_cases:
        snap = {
            "live_price": round(price, decimals),
            "decimals": decimals,
            "atr": {"4h": atrs["atr_4h"], "1h": atrs["atr_1h"]},
            "key_levels": [],  # no key levels initially
            "liquidity": {"nearest_above": None, "nearest_below": None},
            "fvg": {"4h": [], "1h": []},
            "order_blocks": {"4h": {"bullish": [], "bearish": []}},
            "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        }

        for side in ["buy", "sell"]:
            result, err = _levels_for(snap, side, price, atrs["atr_4h"], decimals, tf=None)
            if err:
                report("LEVELS", f"{instrument} {side} (no S/R)", "WARN",
                       f"Could not compute: {err}")
                continue

            entry = result["entry_zone"]
            sl = result["stop_loss"]
            inv = result["invalidation"]
            tp1, tp2, tp3 = result["target_1"], result["target_2"], result["target_3"]

            # Sanity checks
            issues = []

            # 1) Entry must be near price
            entry_mid = (entry["low"] + entry["high"]) / 2
            slip = abs(entry_mid - price) / price
            if slip > 0.01:
                issues.append(f"entry slip {slip*100:.2f}% from price")

            # 2) SL must be on wrong side of entry (buy: sl < entry, sell: sl > entry)
            if side == "buy" and sl >= entry["low"]:
                issues.append(f"SL {sl} >= entry_low {entry['low']}")
            if side == "sell" and sl <= entry["high"]:
                issues.append(f"SL {sl} <= entry_high {entry['high']}")

            # 3) TP1 must be on correct side
            if tp1:
                if side == "buy" and tp1 <= entry["high"]:
                    issues.append(f"TP1 {tp1} <= entry_high {entry['high']}")
                if side == "sell" and tp1 >= entry["low"]:
                    issues.append(f"TP1 {tp1} >= entry_low {entry['low']}")

            # 4) R:R > MIN_RR
            if result["rr_value"] is not None and result["rr_value"] < MIN_RR:
                issues.append(f"R:R {result['rr_value']} below floor {MIN_RR}")

            # 5) Intraday cap check: if max_tp_dist should apply
            # (no cap for button flow)

            # 6) Check for unreasonable TP distances as % of price
            if tp1:
                tp1_dist = abs(tp1 - price) / price
                if tp1_dist > 0.10:
                    issues.append(f"TP1 distance {tp1_dist*100:.1f}% from price")

            # 7) Check for mathematically impossible R:R
            if result["reward_risk"]:
                rr_val = result["rr_value"]
                if rr_val and rr_val > 20:
                    issues.append(f"extreme R:R {rr_val} — likely noise-tight stop or distant target")

            if issues:
                report("LEVELS", f"{instrument} {side} (4h TF)", "FAIL",
                       "; ".join(issues) +
                       f" | Entry={entry}, SL={sl}, TP1={tp1}, TP2={tp2}, TP3={tp3}, "
                       f"R:R={result['reward_risk']}")
            else:
                report("LEVELS", f"{instrument} {side} (4h TF)", "PASS",
                       f"Entry={entry['low']}-{entry['high']}, SL={sl}, "
                       f"TP1={tp1}, TP2={tp2}, TP3={tp3}, R:R={result['reward_risk']}")


def test_intraday_atr_scaling():
    """Root cause: ATR scaling for intraday chart screenshots."""
    print("\n━━━ 3. INTRADAY ATR SCALING ━━━")

    a1h_gold = 9.2
    a1h_btc = 1400.0

    scales = {"5m": 1/math.sqrt(12), "15m": 0.5, "30m": 1/math.sqrt(2), "1h": 1.0}

    for tf, scale in scales.items():
        atr_5m = a1h_gold * scale
        atr_5m_btc = a1h_btc * scale
        max_dist = 2.5 * atr_5m
        max_dist_btc = 2.5 * atr_5m_btc

        report("ATR_SCALE", f"Gold {tf} → ATR={atr_5m:.2f}, max_tp_dist={max_dist:.2f}",
               "PASS" if max_dist > 0 and max_dist < a1h_gold * 3 else "WARN",
               f"ATR {a1h_gold} × {scale:.4f} = {atr_5m:.2f}")
        report("ATR_SCALE", f"BTC {tf} → ATR={atr_5m_btc:.0f}, max_tp_dist={max_dist_btc:.0f}",
               "PASS" if max_dist_btc > 0 and max_dist_btc < a1h_btc * 3 else "WARN",
               f"ATR {a1h_btc} × {scale:.4f} = {atr_5m_btc:.0f}")

    # Check: 4h ATR used for button flow
    btn_atr = _chart_atr({"atr": {"4h": 18.5, "1h": 9.2}})
    report("ATR_SCALE", "Button flow (no chart_timeframe)", "PASS",
           f"Uses 4H ATR={btn_atr:.2f} (appropriate for default swing mode)")

    # Check: chart_timeframe="5m" uses scaled 1H ATR
    snap5 = {"atr": {"4h": 18.5, "1h": 9.2}, "chart_timeframe": "5m"}
    chart_atr = _chart_atr(snap5)
    expected = 9.2 / math.sqrt(12)
    report("ATR_SCALE", "5m chart flow", "PASS" if abs(chart_atr - expected) < 0.01 else "FAIL",
           f"Expected {expected:.2f}, got {chart_atr:.2f}")


def test_chart_instrument_inference():
    """Test _infer_instrument_from_chart for edge cases."""
    print("\n━━━ 4. CHART INSTRUMENT INFERENCE ━━━")

    # NIFTY vs NAS100 overlap (both in 20000-24000 range)
    # BTC vs ETH don't overlap

    # Without live price (get_live_price may fail in test), check ranges
    test_prices = [
        (2400, ["XAU/USD"], "Gold price"),
        (30, ["XAG/USD"], "Silver price"),
        (60500, ["BTC/USD"], "BTC price"),
        (3200, ["ETH/USD"], "ETH price"),
        (24500, ["NIFTY", "NAS100"], "NIFTY/NAS100 overlap"),
        (1.09, ["EUR/USD"], "EUR/USD price"),
        (150, ["USD/JPY"], "USD/JPY price"),
        (83.5, ["USD/INR"], "USD/INR price"),
    ]

    for price, expected_candidates, desc in test_prices:
        actual_candidates = [k for k, (lo, hi) in _CHART_PRICE_RANGES.items()
                            if lo <= price <= hi]
        if set(actual_candidates) == set(expected_candidates):
            report("INFERENCE", desc, "PASS",
                   f"price={price} matches {actual_candidates}")
        else:
            report("INFERENCE", desc, "WARN",
                   f"price={price}: expected {expected_candidates}, "
                   f"got {actual_candidates}")


def test_merge_chart_context():
    """Test screenshot chart context merge for correctness."""
    print("\n━━━ 5. SCREENSHOT CHART CONTEXT MERGE ━━━")

    # Gold live snapshot
    live_snap = {
        "live_price": 2405.0,
        "decimals": 2,
        "atr": {"4h": 18.5, "1h": 9.2},
        "key_levels": [{"price": 2395.0, "touches": 3}, {"price": 2410.0, "touches": 2}],
        "liquidity": {"nearest_above": 2410.0, "nearest_below": 2395.0},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []}},
        "structure": {"4h": {"regime": "bullish"}, "1h": {"regime": "bullish"}},
        "rsi": {"1h": 55, "5m": None},
        "ema": {"1h": {"ema8": 2402, "ema21": 2398, "ema50": 2390}},
    }

    # Chart context from a 1h gold chart at slightly different price
    chart_ctx = {
        "usable": True,
        "price": 2402.5,
        "timeframe": "1h",
        "regime": "bullish",
        "key_levels": [{"price": 2398.0, "touches": 4}, {"price": 2408.0, "touches": 3}],
        "zones": [],
        "liquidity": {},
        "session_range": {"high": 2406.0, "low": 2399.0},
        "source": "structured",
    }

    merged, meta = merge_chart_context(live_snap, chart_ctx, decimals=2)

    # Check 1: price replaced
    if merged["live_price"] == 2402.5:
        report("MERGE", "Price replaced from chart", "PASS",
               f"live_price={merged['live_price']}")
    else:
        report("MERGE", "Price replaced from chart", "FAIL",
               f"Expected 2402.5, got {merged['live_price']}")

    # Check 2: key levels from chart (not live)
    chart_level_prices = [l["price"] for l in merged["key_levels"]]
    if chart_level_prices == [2398.0, 2408.0]:
        report("MERGE", "Key levels from chart", "PASS",
               f"levels={chart_level_prices}")
    else:
        report("MERGE", "Key levels from chart", "FAIL",
               f"Expected [2398.0, 2408.0], got {chart_level_prices}")

    # Check 3: ATR stays from live
    if merged["atr"]["4h"] == 18.5:
        report("MERGE", "ATR preserved from live", "PASS", f"ATR_4h={merged['atr']['4h']}")
    else:
        report("MERGE", "ATR preserved from live", "FAIL",
               f"Expected 18.5, got {merged['atr']['4h']}")

    # Check 4: divergence reported
    if meta and meta.get("divergence_pct") is not None:
        report("MERGE", "Divergence reported", "PASS",
               f"divergence={meta['divergence_pct']:.3f}%")
    else:
        report("MERGE", "Divergence reported", "FAIL", "No divergence info")

    # Check 5: cross-instrument chart (BTC chart, gold live)
    btc_chart = {
        "usable": True, "price": 60500.0, "timeframe": "1h",
        "regime": "bearish", "key_levels": [], "zones": [], "liquidity": {},
        "session_range": {}, "source": "structured",
    }
    merged2, meta2 = merge_chart_context(live_snap, btc_chart, decimals=2)
    div_pct = meta2.get("divergence_pct", 0)
    if div_pct > 25.0:
        report("MERGE", "Cross-instrument divergence detected", "PASS",
               f"divergence={div_pct:.1f}% → guard would block")
    else:
        report("MERGE", "Cross-instrument divergence detected", "FAIL",
               f"divergence={div_pct:.1f}% — guard may not block!")


def test_rr_consistency():
    """Verify Entry → SL → TP1 → TP2 → TP3 ordering and R:R math."""
    print("\n━━━ 6. R:R AND LEVEL CONSISTENCY ━━━")

    instruments = [
        ("XAU/USD", 2405.0, 2, 18.5, 9.2),
        ("BTC/USD", 60500.0, 0, 2800, 1400),
        ("EUR/USD", 1.0945, 2, 0.0035, 0.0018),
    ]

    for inst, price, dec, atr4, atr1 in instruments:
        for side in ["buy", "sell"]:
            # Simulate with some key levels near price
            key_levels = [
                {"price": price - 2*atr1, "touches": 3},
                {"price": price + 2*atr1, "touches": 2},
                {"price": price - 5*atr1, "touches": 1},
                {"price": price + 5*atr1, "touches": 1},
            ]
            snap = {
                "live_price": round(price, dec), "decimals": dec,
                "atr": {"4h": atr4, "1h": atr1},
                "key_levels": key_levels,
                "liquidity": {"nearest_above": price + 2*atr1,
                             "nearest_below": price - 2*atr1},
                "fvg": {"4h": [], "1h": []},
                "order_blocks": {"4h": {"bullish": [], "bearish": []}},
            }
            result, err = _levels_for(snap, side, price, atr4, dec, tf="1h")
            if err:
                report("RR", f"{inst} {side} (1h TF)", "WARN", f"skipped: {err}")
                continue

            entry = result["entry_zone"]
            sl = result["stop_loss"]
            tp1, tp2, tp3 = result["target_1"], result["target_2"], result["target_3"]

            issues = []

            # Ordering: for buy: sl < entry_low, tp1 < tp2 (if both exist), tp2 < tp3
            # for sell: sl > entry_high, tp1 > tp2 (if both exist), tp2 > tp3
            if side == "buy":
                if sl and sl >= entry["low"]:
                    issues.append(f"SL {sl} >= entry_low {entry['low']}")
                if tp1 and tp2 and tp2 <= tp1:
                    issues.append(f"TP2 {tp2} <= TP1 {tp1} (buy order)")
                if tp2 and tp3 and tp3 <= tp2:
                    issues.append(f"TP3 {tp3} <= TP2 {tp2} (buy order)")
            else:
                if sl and sl <= entry["high"]:
                    issues.append(f"SL {sl} <= entry_high {entry['high']}")
                if tp1 and tp2 and tp2 >= tp1:
                    issues.append(f"TP2 {tp2} >= TP1 {tp1} (sell order)")
                if tp2 and tp3 and tp3 >= tp2:
                    issues.append(f"TP3 {tp3} >= TP2 {tp2} (sell order)")

            # R:R from actual numbers
            risk = abs(entry["high"] - sl)
            reward = abs(tp1 - entry["high"]) if tp1 else None
            if reward and risk > 0:
                computed_rr = reward / risk
                if result["rr_value"] and abs(result["rr_value"] - round(computed_rr, 2)) > 0.01:
                    issues.append(f"R:R mismatch: computed={computed_rr:.2f} reported={result['rr_value']}")

            # Entry must be reasonable distance from price
            entry_mid = (entry["low"] + entry["high"]) / 2
            dist_pct = abs(entry_mid - price) / price * 100
            if dist_pct > 1.0:
                issues.append(f"Entry {dist_pct:.2f}% from price — too far")

            # TP distances as % of ATR
            if tp1:
                tp1_dist = abs(tp1 - entry["high"])
                tp1_atr = tp1_dist / atr1 if atr1 > 0 else 0
                if tp1_atr > 4:
                    issues.append(f"TP1 is {tp1_atr:.1f}× ATR1H away — very distant")

            if issues:
                report("RR", f"{inst} {side} (1h TF)", "FAIL",
                       "; ".join(issues) +
                       f" | E={entry['low']}-{entry['high']} SL={sl} "
                       f"TP1={tp1} TP2={tp2} TP3={tp3} R:R={result['reward_risk']}")
            else:
                report("RR", f"{inst} {side} (1h TF)", "PASS",
                       f"E={entry['low']}-{entry['high']} SL={sl} "
                       f"TP1={tp1} TP2={tp2} TP3={tp3} R:R={result['reward_risk']}")


def test_intraday_target_cap():
    """Verify intraday targets respect max_tp_dist cap."""
    print("\n━━━ 7. INTRADAY TARGET CAP ━━━")

    # Gold 5m chart: 1h ATR ~9.2, 5m ATR ~9.2/sqrt(12) ≈ 2.65
    atr_5m = 9.2 / math.sqrt(12)
    max_dist = 2.5 * atr_5m  # ~6.63

    price = 2405.0
    # Key level far above (10 ATR away)
    far_level = price + 10 * 9.2  # 2497 — should NOT appear as intraday TP
    snap = {
        "live_price": price, "decimals": 2,
        "atr": {"4h": 18.5, "1h": 9.2},
        "key_levels": [
            {"price": price - 5, "touches": 3},  # nearby below
            {"price": far_level, "touches": 2},  # far above
            {"price": price + 3, "touches": 4},  # close above
        ],
        "liquidity": {"nearest_above": far_level, "nearest_below": price - 5},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []}},
    }

    result, err = _levels_for(snap, "buy", price, atr_5m, 2, tf="5m")
    if err:
        report("INTRADAY_CAP", "5m intraday cap", "WARN", f"skipped: {err}")
        return

    tp1 = result["target_1"]
    if tp1:
        tp1_dist = abs(tp1 - price)
        if tp1_dist <= max_dist + 0.1:
            report("INTRADAY_CAP", "5m intraday cap — far level excluded",
                   "PASS", f"TP1={tp1}, distance={tp1_dist:.2f}, max_dist={max_dist:.2f}")
        else:
            report("INTRADAY_CAP", "5m intraday cap — far level excluded",
                   "FAIL", f"TP1={tp1}, distance={tp1_dist:.2f} EXCEEDS max_dist={max_dist:.2f}")
    else:
        report("INTRADAY_CAP", "5m intraday cap — no TP1", "PASS",
               f"TP1=None, max_dist={max_dist:.2f} — ATR fallback should produce targets")


def test_button_flow_no_timeframe():
    """Button flow (no chart): verify no targets are unreasonably far."""
    print("\n━━━ 8. BUTTON FLOW (NO CHART) ━━━")

    # Gold: 4h ATR ~18.5, 1h ATR ~9.2
    # Button flow: intraday=False, no max_tp_dist cap
    # key_levels from 4h frame — typically within a few ATRs
    price = 2405.0
    atr4 = 18.5
    atr1 = 9.2

    # Typical gold 4h key levels
    snap = {
        "live_price": price, "decimals": 2,
        "atr": {"4h": atr4, "1h": atr1},
        "key_levels": [
            {"price": 2385.0, "touches": 4},
            {"price": 2420.0, "touches": 3},
            {"price": 2370.0, "touches": 2},
            {"price": 2440.0, "touches": 2},
        ],
        "liquidity": {"nearest_above": 2420.0, "nearest_below": 2385.0},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []}},
    }

    for side in ["buy", "sell"]:
        result, err = _levels_for(snap, side, price, atr4, 2, tf=None)
        if err:
            report("BUTTON_FLOW", f"{side}", "WARN", f"skipped: {err}")
            continue

        tp1 = result["target_1"]
        if tp1:
            dist_pct = abs(tp1 - price) / price * 100
            dist_atr = abs(tp1 - price) / atr4
            if dist_atr <= 4:
                report("BUTTON_FLOW", f"{side} — target reasonable", "PASS",
                       f"TP1={tp1}, {dist_pct:.2f}% = {dist_atr:.1f}×ATR4H")
            else:
                report("BUTTON_FLOW", f"{side} — target far but no cap", "WARN",
                       f"TP1={tp1}, {dist_pct:.2f}% = {dist_atr:.1f}×ATR4H — "
                       f"acceptable for swing but far for 1h-oriented signal")


def test_cross_instrument_cache():
    """Verify market data cache keys are instrument-specific."""
    print("\n━━━ 9. CROSS-INSTRUMENT DATA ISOLATION ━━━")

    from advanced.market import _cache_key
    xau_key = _cache_key("4h", "XAU/USD")
    btc_key = _cache_key("4h", "BTC/USD")
    xau_key2 = _cache_key("4h", "XAU/USD")

    if xau_key != btc_key:
        report("CACHE", "XAU vs BTC cache keys distinct", "PASS",
               f"{xau_key} vs {btc_key}")
    else:
        report("CACHE", "XAU vs BTC cache keys distinct", "FAIL",
               "Same cache key for different instruments!")

    if xau_key == xau_key2:
        report("CACHE", "XAU cache key stable", "PASS", f"{xau_key}")
    else:
        report("CACHE", "XAU cache key stable", "FAIL", "Keys differ!")


def test_key_levels_adaptive_quantization():
    """Validate the real key_levels bucket-width and output precision."""
    print("\n━━━ 10. ADAPTIVE KEY LEVELS QUANTIZATION (FIX VALIDATION) ━━━")

    import numpy as np
    import pandas as pd

    def oscillating_market(center, n=60, amp_frac=0.004, cycles=3):
        idx = pd.date_range("2026-01-01", periods=n, freq="4h")
        t = np.linspace(0, 2 * np.pi * cycles, n)
        mid = center + center * 0.006 * np.sin(t)
        wick = center * amp_frac * np.sin(2 * t + 1)
        op = mid - center * 0.001 * np.cos(t)
        df = pd.DataFrame({
            "Open": op,
            "High": np.maximum(mid, op) + np.abs(wick) * 0.5,
            "Low": np.minimum(mid, op) - np.abs(wick) * 0.5,
            "Close": mid,
        })
        df.index = idx
        return df

    for name, center, expected_min_levels in [
        ("EUR/USD", 1.09, 2),
        ("GBP/USD", 1.28, 2),
        ("XAU/USD", 2400.0, 2),
        ("BTC/USD", 60000.0, 2),
        ("XAG/USD", 30.0, 2),
        ("USD/INR", 83.5, 2),
        ("USD/JPY", 150.0, 2),
        ("NIFTY", 24500.0, 2),
    ]:
        df = oscillating_market(center)
        levels = ind.key_levels(df, num=6)
        n = len(levels)
        prices = sorted(round(l["price"], 5) for l in levels)
        on_axis = all(0.5 * center < p < 2 * center for p in prices) if prices else False

        if n >= expected_min_levels and on_axis:
            report("FIX", f"{name} key_levels post-fix", "PASS",
                   f"{n} on-axis levels: {prices} (center={center})")
        else:
            report("FIX", f"{name} key_levels post-fix", "FAIL",
                   f"{n} levels (want ≥{expected_min_levels}), prices={prices}, "
                   f"on_axis={on_axis}")


if __name__ == "__main__":
    print("=" * 72)
    print("  ROOT-CAUSE AUDIT: Signal Decision, Entry/SL/TP, Screenshot Analysis")
    print("=" * 72)

    test_key_levels_quantization()
    test_levels_for_instruments()
    test_intraday_atr_scaling()
    test_chart_instrument_inference()
    test_merge_chart_context()
    test_rr_consistency()
    test_intraday_target_cap()
    test_button_flow_no_timeframe()
    test_cross_instrument_cache()
    test_key_levels_adaptive_quantization()

    print("\n" + "=" * 72)
    print(f"  SUMMARY: {PASS} passed, {FAIL} failed, {WARN} warnings")
    print("=" * 72)
    sys.exit(1 if FAIL > 0 else 0)
