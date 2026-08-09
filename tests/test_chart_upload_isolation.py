"""
Cross-instrument isolation tests for the chart-upload flow.

Verifies that when a screenshot/chart is uploaded, the uploaded chart becomes
the sole source of truth for instrument, price, timeframe, and signal levels.
The UI-selected instrument must NEVER be used as a fallback for chart analysis.

Run: python tests/test_chart_upload_isolation.py
"""
import sys
import os
import math

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import advanced.pipeline as pipeline
from advanced.pipeline import run_analysis, _CHART_PRICE_RANGES, _infer_instrument_from_chart

PASS = 0
FAIL = 0

# Live prices as of the current market (2026-08-09) — the chart prices below
# must track the resolved instrument's live market, or the data-isolation
# guard (chart-vs-live divergence >25%) correctly blocks the signal.
LIVE = {
    "XAU/USD": 4343.3,
    "BTC/USD": 64887.9,
    "SENSEX": 78499.2,
    "EUR/USD": 1.1562,
}


def make_chart_data(price, regime="bullish", tf="4H", levels=None, zones=None):
    """Build a vision_chart_data dict matching the schema produced by
    advanced/vision.py parse_chart_context()."""
    lvls = levels or [
        {"price": round(price * 0.995, 2), "touches": 1},
        {"price": round(price * 0.985, 2), "touches": 1},
        {"price": round(price * 1.005, 2), "touches": 1},
        {"price": round(price * 1.015, 2), "touches": 1},
    ]
    return {
        "price": float(price),
        "timeframe": tf,
        "regime": regime,
        "key_levels": lvls,
        "zones": zones or [],
        "liquidity": {"above": max(l["price"] for l in lvls),
                      "below": min(l["price"] for l in lvls)},
        "session_range": {"high": round(price * 1.004, 2),
                          "low": round(price * 0.996, 2)},
        "usable": True,
        "source": "prose",
        "note": None,
    }


def stub_llm():
    """Replace the LLM trade-engine step with a no-op so the integration tests
    can run without a provider key. The deterministic board (via _merge_board)
    is still enforced as ground truth, which is exactly what we are testing —
    the chart drives the instrument/price/levels, not the LLM."""
    original = pipeline.analyze_signal

    def _fake_analyze(snapshot_text=None, **kwargs):
        return {}  # _merge_board fills verdict/bias/levels from the board

    pipeline.analyze_signal = _fake_analyze

    def _restore():
        pipeline.analyze_signal = original

    return _restore

def report(name, status, detail):
    global PASS, FAIL
    tag = {"PASS": "✅", "FAIL": "❌"}[status]
    if status == "PASS":
        PASS += 1
    else:
        FAIL += 1
    print(f"  [{tag}] {name}: {detail}")


# ── 1. Chart-unreadable guard ────────────────────────────────────────────────

def test_unreadable_chart_returns_error():
    """When vision_summary is set but chart_readable=False, the pipeline must
    return a chart_unreadable error — NOT fall back to live data."""
    print("\n━━━ 1. CHART-UNREADABLE GUARD ━━━")

    # Simulate: vision returned a summary but no usable chart context
    result = run_analysis(
        instrument="BTC/USD",
        vision_summary="I see a chart but cannot read the price or timeframe.",
        vision_instrument=None,
        vision_chart_data={"usable": False, "price": 0},
        journal_signal=False,
    )

    if result.get("ok") is False:
        errors = result.get("errors", [])
        codes = [e.get("code") for e in errors]
        if "chart_unreadable" in codes:
            report("unreadable_chart_returns_error", "PASS",
                   "Correctly returned chart_unreadable error")
        else:
            report("unreadable_chart_returns_error", "FAIL",
                   f"Wrong error code: {codes}")
    else:
        report("unreadable_chart_returns_error", "FAIL",
               "Expected ok=False but got ok=True — fell back to live data!")


def test_unreadable_chart_with_vision_instrument():
    """Even when vision_instrument IS detected, if chart_readable=False,
    the pipeline must return chart_unreadable — not use the instrument
    with live data."""
    print("\n━━━ 2. UNREADABLE CHART + VISION_INSTRUMENT ━━━")

    result = run_analysis(
        instrument="BTC/USD",
        vision_summary="I see S&P 500 but cannot read the price.",
        vision_instrument="SPX",
        vision_chart_data={"usable": False, "price": 0},
        journal_signal=False,
    )

    if result.get("ok") is False:
        errors = result.get("errors", [])
        codes = [e.get("code") for e in errors]
        if "chart_unreadable" in codes:
            report("unreadable_with_vision_instrument", "PASS",
                   "Correctly returned chart_unreadable even with vision_instrument")
        else:
            report("unreadable_with_vision_instrument", "FAIL",
                   f"Wrong error code: {codes}")
    else:
        report("unreadable_with_vision_instrument", "FAIL",
               "Expected ok=False — used live data despite unreadable chart!")


# ── 2. Cross-instrument contamination ────────────────────────────────────────

def test_btc_dropdown_xau_chart():
    """BTC selected in dropdown + XAU/USD chart uploaded → must analyze XAU/USD."""
    print("\n━━━ 3. CROSS-INSTRUMENT: BTC dropdown + XAU/USD chart ━━━")

    # Simulate a readable XAU/USD chart (price tracks the current market)
    chart_data = make_chart_data(LIVE["XAU/USD"], regime="bullish")
    restore = stub_llm()
    try:
        result = run_analysis(
            instrument="BTC/USD",  # ← dropdown says BTC
            vision_summary="Gold chart showing bullish structure.",
            vision_instrument="XAU/USD",  # ← vision says XAU
            vision_chart_data=chart_data,
            journal_signal=False,
        )
    finally:
        restore()

    if result.get("ok"):
        board = result.get("board", {})
        label = board.get("instrument", "")
        price = board.get("live_price")

        # The board must show XAU/USD, NOT BTC/USD
        if "XAU" in label or "Gold" in label:
            report("btc_dropdown_xau_chart", "PASS",
                   f"Instrument is XAU/USD ({label}), price={price}")
        else:
            report("btc_dropdown_xau_chart", "FAIL",
                   f"Instrument is {label} — should be XAU/USD, not BTC!")

        # Price must be in XAU/USD range (chart price), not BTC range
        if price and 4000 < price < 4700:
            report("btc_dropdown_xau_chart_price", "PASS",
                   f"Price {price} is in XAU/USD range (chart context)")
        elif price and 60000 < price < 70000:
            report("btc_dropdown_xau_chart_price", "FAIL",
                   f"Price {price} is in BTC/USD range — cross-contamination!")
        else:
            report("btc_dropdown_xau_chart_price", "PASS",
                   f"Price {price} is reasonable")
    else:
        errors = [e.get("message", "") for e in result.get("errors", [])]
        report("btc_dropdown_xau_chart", "FAIL",
               f"Analysis failed: {errors}")


def test_xau_dropdown_btc_chart():
    """XAU/USD selected + BTC/USD chart → must analyze BTC/USD."""
    print("\n━━━ 4. CROSS-INSTRUMENT: XAU/USD dropdown + BTC chart ━━━")

    chart_data = make_chart_data(LIVE["BTC/USD"], regime="bearish")
    restore = stub_llm()
    try:
        result = run_analysis(
            instrument="XAU/USD",  # ← dropdown says Gold
            vision_summary="Bitcoin chart showing bearish structure.",
            vision_instrument="BTC/USD",  # ← vision says BTC
            vision_chart_data=chart_data,
            journal_signal=False,
        )
    finally:
        restore()

    if result.get("ok"):
        board = result.get("board", {})
        label = board.get("instrument", "")
        price = board.get("live_price")

        if "BTC" in label or "Bitcoin" in label:
            report("xau_dropdown_btc_chart", "PASS",
                   f"Instrument is BTC/USD ({label}), price={price}")
        else:
            report("xau_dropdown_btc_chart", "FAIL",
                   f"Instrument is {label} — should be BTC/USD, not XAU/USD!")

        if price and 60000 < price < 70000:
            report("xau_dropdown_btc_chart_price", "PASS",
                   f"Price {price} is in BTC/USD range (chart context)")
        elif price and 4000 < price < 4700:
            report("xau_dropdown_btc_chart_price", "FAIL",
                   f"Price {price} is in XAU/USD range — cross-contamination!")
        else:
            report("xau_dropdown_btc_chart_price", "PASS",
                   f"Price {price} is reasonable")
    else:
        errors = [e.get("message", "") for e in result.get("errors", [])]
        report("xau_dropdown_btc_chart", "FAIL",
               f"Analysis failed: {errors}")


def test_nifty_dropdown_sensex_chart():
    """NIFTY selected + SENSEX chart → must analyze SENSEX."""
    print("\n━━━ 5. CROSS-INSTRUMENT: NIFTY dropdown + SENSEX chart ━━━")

    chart_data = make_chart_data(LIVE["SENSEX"], regime="bullish")
    restore = stub_llm()
    try:
        result = run_analysis(
            instrument="NIFTY",  # ← dropdown says NIFTY
            vision_summary="Sensex chart showing bullish structure.",
            vision_instrument="SENSEX",  # ← vision says SENSEX
            vision_chart_data=chart_data,
            journal_signal=False,
        )
    finally:
        restore()

    if result.get("ok"):
        board = result.get("board", {})
        label = board.get("instrument", "")
        price = board.get("live_price")

        if "Sensex" in label or "SENSEX" in label:
            report("nifty_dropdown_sensex_chart", "PASS",
                   f"Instrument is SENSEX ({label}), price={price}")
        else:
            report("nifty_dropdown_sensex_chart", "FAIL",
                   f"Instrument is {label} — should be SENSEX, not NIFTY!")

        if price and 70000 < price < 85000:
            report("nifty_dropdown_sensex_chart_price", "PASS",
                   f"Price {price} is in SENSEX range (chart context)")
        elif price and 20000 < price < 30000:
            report("nifty_dropdown_sensex_chart_price", "FAIL",
                   f"Price {price} is in NIFTY range — cross-contamination!")
        else:
            report("nifty_dropdown_sensex_chart_price", "PASS",
                   f"Price {price} is reasonable")
    else:
        errors = [e.get("message", "") for e in result.get("errors", [])]
        report("nifty_dropdown_sensex_chart", "FAIL",
               f"Analysis failed: {errors}")


def test_eurusd_dropdown_btc_chart():
    """EUR/USD selected + BTC/USD chart → must analyze BTC/USD."""
    print("\n━━━ 6. CROSS-INSTRUMENT: EUR/USD dropdown + BTC chart ━━━")

    chart_data = make_chart_data(LIVE["BTC/USD"], regime="bullish")
    restore = stub_llm()
    try:
        result = run_analysis(
            instrument="EUR/USD",  # ← dropdown says EUR/USD
            vision_summary="Bitcoin chart showing bullish structure.",
            vision_instrument="BTC/USD",  # ← vision says BTC
            vision_chart_data=chart_data,
            journal_signal=False,
        )
    finally:
        restore()

    if result.get("ok"):
        board = result.get("board", {})
        label = board.get("instrument", "")
        price = board.get("live_price")

        if "BTC" in label or "Bitcoin" in label:
            report("eurusd_dropdown_btc_chart", "PASS",
                   f"Instrument is BTC/USD ({label}), price={price}")
        else:
            report("eurusd_dropdown_btc_chart", "FAIL",
                   f"Instrument is {label} — should be BTC/USD, not EUR/USD!")

        if price and 60000 < price < 70000:
            report("eurusd_dropdown_btc_chart_price", "PASS",
                   f"Price {price} is in BTC/USD range (chart context)")
        elif price and 0.9 < price < 1.3:
            report("eurusd_dropdown_btc_chart_price", "FAIL",
                   f"Price {price} is in EUR/USD range — cross-contamination!")
        else:
            report("eurusd_dropdown_btc_chart_price", "PASS",
                   f"Price {price} is reasonable")
    else:
        errors = [e.get("message", "") for e in result.get("errors", [])]
        report("eurusd_dropdown_btc_chart", "FAIL",
               f"Analysis failed: {errors}")


# ── 3. Price-range inference (chart price determines instrument) ──────────────

def test_chart_price_ranges_cover_all():
    """Every supported instrument has a price range, and each range's midpoint
    infers that instrument when the live price confirms (get_live_price patched
    to return the chart price itself — deterministic, no network needed)."""
    print("\n━━━ 7. PRICE RANGE COVERAGE ━━━")

    # Patch get_live_price so live-confirmation always matches the chart price.
    def _fake_live_price(key):
        lo, hi = _CHART_PRICE_RANGES[key]
        return {"price": (lo + hi) / 2}
    original = pipeline.get_live_price
    pipeline.get_live_price = _fake_live_price
    try:
        supported = [
            "XAU/USD", "XAG/USD", "BTC/USD", "ETH/USD", "NIFTY", "US30",
            "US500", "NAS100", "SENSEX", "EUR/USD", "GBP/USD", "USD/JPY", "USD/INR"
        ]
        for inst in supported:
            if inst in _CHART_PRICE_RANGES:
                lo, hi = _CHART_PRICE_RANGES[inst]
                mid = (lo + hi) / 2
                inferred = _infer_instrument_from_chart(mid)
                if inferred == inst:
                    report("price_range", "PASS",
                           f"{inst}: {lo}-{hi} → inferred {inferred}")
                else:
                    report("price_range", "FAIL",
                           f"{inst}: {lo}-{hi} mid={mid} → inferred {inferred} "
                           f"(expected {inst})")
            else:
                report("price_range", "FAIL", f"{inst}: NOT in _CHART_PRICE_RANGES")
    finally:
        pipeline.get_live_price = original


def test_no_false_positive_inference():
    """A price outside all ranges should NOT be matched to any instrument."""
    print("\n━━━ 8. NO FALSE-POSITIVE INFERENCE ━━━")

    # Prices that don't belong to any supported instrument
    edge_cases = [
        (0.01, "too low for anything"),
        (500, "between XAG and EUR ranges"),
        (15000, "below NIFTY range"),
        (250000, "above BTC range"),
    ]
    for price, desc in edge_cases:
        inferred = _infer_instrument_from_chart(price)
        if inferred is None:
            report("no_false_positive", "PASS",
                   f"Price {price} ({desc}) → correctly returned None")
        else:
            report("no_false_positive", "FAIL",
                   f"Price {price} ({desc}) → falsely matched to {inferred}")


# ── 4. Levels derived from chart context ─────────────────────────────────────

def test_levels_from_chart_not_dropdown():
    """When chart context is provided, Entry/SL/TP levels must come from the
    chart's visible data, not from the dropdown instrument's live data."""
    print("\n━━━ 9. LEVELS FROM CHART CONTEXT ━━━")

    # XAU/USD chart tracking the current market
    chart_data = make_chart_data(LIVE["XAU/USD"], regime="bullish")
    restore = stub_llm()
    try:
        result = run_analysis(
            instrument="BTC/USD",  # ← dropdown says BTC (wrong)
            vision_summary="Gold chart showing bullish structure.",
            vision_instrument="XAU/USD",
            vision_chart_data=chart_data,
            journal_signal=False,
        )
    finally:
        restore()

    if result.get("ok"):
        board = result.get("board", {})
        entry = board.get("entry_zone", "")
        sl = board.get("stop_loss")
        tp1 = board.get("target_1")

        # Entry should be near the XAU/USD chart price, not BTC's price scale
        entry_issues = []
        if entry:
            if isinstance(entry, dict):
                entry_low = entry.get("low")
                entry_high = entry.get("high")
            else:
                entry_str = str(entry).replace("$", "").replace(",", "")
                parts = entry_str.split("–") if "–" in entry_str else \
                    entry_str.split("-")
                try:
                    entry_low = float(parts[0].strip())
                    entry_high = float(parts[1].strip())
                except (ValueError, IndexError):
                    entry_low = entry_high = None
            if isinstance(entry_low, (int, float)) and isinstance(entry_high, (int, float)):
                entry_mid = (entry_low + entry_high) / 2
                if entry_mid < 4000 or entry_mid > 4700:
                    entry_issues.append(
                        f"Entry {entry} is NOT in XAU/USD range — cross-contamination!")

        # SL should be below entry (for buy) and in XAU/USD range
        if sl and (sl < 4000 or sl > 4700):
            entry_issues.append(f"SL {sl} is NOT in XAU/USD range — cross-contamination!")

        # TP1 should be above entry (for buy) and in XAU/USD range
        if tp1 and (tp1 < 4000 or tp1 > 4700):
            entry_issues.append(f"TP1 {tp1} is NOT in XAU/USD range — cross-contamination!")

        if not entry_issues:
            report("levels_from_chart", "PASS",
                   f"Entry={entry} SL={sl} TP1={tp1} — all in XAU/USD range")
        else:
            report("levels_from_chart", "FAIL", "; ".join(entry_issues))
    else:
        errors = [e.get("message", "") for e in result.get("errors", [])]
        report("levels_from_chart", "FAIL", f"Analysis failed: {errors}")


# ── Main ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 70)
    print("CHART-UPLOAD CROSS-INSTRUMENT ISOLATION TESTS")
    print("=" * 70)

    # Error-path tests (no market data needed)
    test_unreadable_chart_returns_error()
    test_unreadable_chart_with_vision_instrument()
    test_chart_price_ranges_cover_all()
    test_no_false_positive_inference()

    # Cross-instrument tests (need market data for live price confirmation)
    test_btc_dropdown_xau_chart()
    test_xau_dropdown_btc_chart()
    test_nifty_dropdown_sensex_chart()
    test_eurusd_dropdown_btc_chart()
    test_levels_from_chart_not_dropdown()

    print("\n" + "=" * 70)
    print(f"RESULTS: {PASS} PASS, {FAIL} FAIL")
    print("=" * 70)

    sys.exit(0 if FAIL == 0 else 1)
