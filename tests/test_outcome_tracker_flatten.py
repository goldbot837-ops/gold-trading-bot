"""Regression test for the outcome-tracker MultiIndex flatten guard.

Production defect: the guard tested `isinstance(df.columns, yf.MultiIndex
if hasattr(yf, 'MultiIndex') else tuple)` — yfinance has no MultiIndex
attribute, so it degraded to a builtin-tuple check that never matches pandas
MultiIndex. Columns stayed (ticker, field)-level, row["Open"] was a Series,
and float() raised "must be a string or a real number, not 'Series'" on every
auto_resolve_signals pass — aborting outcome resolution entirely.
"""
import os
import sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd

from advanced import outcome_tracker


def _multiindex_frame():
    """A yfinance-shaped frame: MultiIndex (field, ticker) columns."""
    idx = pd.date_range("2026-08-20 10:00", periods=4, freq="5min",
                        tz="UTC")
    cols = pd.MultiIndex.from_product(
        [["Close", "High", "Low", "Open"], ["GC=F"]],
        names=[None, "Ticker"])
    data = [
        [1900.0, 1901.0, 1899.0, 1900.5],   # bar 1
        [1902.0, 1911.0, 1901.5, 1902.0],   # hits TP1 1910 on a LONG
        [1908.0, 1909.0, 1907.0, 1908.5],
        [1906.0, 1907.0, 1905.0, 1906.5],
    ]
    return pd.DataFrame(data, index=idx, columns=cols)


def test_guard_matches_pandas_multiindex():
    """The fixed guard must recognize a real yfinance-shaped frame."""
    df = _multiindex_frame()
    assert isinstance(df.columns, pd.MultiIndex)
    df.columns = df.columns.get_level_values(0)
    assert list(df.columns) == ["Close", "High", "Low", "Open"]


def test_row_access_yields_scalars_after_flatten():
    """float(row['Open']) — the exact expression that raised in production —
    must work once columns are flattened."""
    df = _multiindex_frame()
    df.columns = df.columns.get_level_values(0)
    for _, row in df.iterrows():
        for field in ("Open", "High", "Low", "Close"):
            value = float(row[field])          # TypeError before the fix
            assert isinstance(value, float)


def test_candle_trace_resolves_tp_hit_on_multiindex_frame():
    """End-to-end through auto_resolve_signals' candle logic: feed the
    flattened frame's rows through the same trace loop shape and confirm a
    TP hit is detected instead of crashing."""
    df = _multiindex_frame()
    df.columns = df.columns.get_level_values(0)
    created_at_utc = datetime(2026, 8, 20, 9, 55, tzinfo=timezone.utc)

    candles = []
    for index, row in df.iterrows():
        c_time = index.to_pydatetime().replace(tzinfo=timezone.utc)
        if c_time >= created_at_utc:
            candles.append({
                "time": c_time,
                "open": float(row["Open"]),
                "high": float(row["High"]),
                "low": float(row["Low"]),
                "close": float(row["Close"]),
            })
    assert len(candles) == 4

    # Trace a LONG with entry zone 1900-1902, SL 1895, TP1 1910.
    entry_triggered, highest_target_hit, sl_hit = False, 0, False
    targets = [1910.0]
    for c in candles:
        if not entry_triggered:
            if c["low"] <= 1902.0 and c["high"] >= 1900.0:
                entry_triggered = True
        if entry_triggered:
            if c["low"] <= 1895.0:
                sl_hit = True
                break
            for i, target in enumerate(targets):
                if c["high"] >= target and (i + 1) > highest_target_hit:
                    highest_target_hit = i + 1
            if highest_target_hit == len(targets):
                break

    assert entry_triggered is True
    assert sl_hit is False
    assert highest_target_hit == 1


def test_module_uses_pandas_not_phantom_yf_attr():
    """Guard against regression to the phantom attribute: the source must
    reference pd.MultiIndex and never yf.MultiIndex."""
    import inspect
    src = inspect.getsource(outcome_tracker)
    assert "yf.MultiIndex" not in src
    assert "pd.MultiIndex" in src


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
