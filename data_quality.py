"""
Data Quality
Every fetcher in this bot (get_daily, get_h1, get_h1_resilient,
fetch_5m_data, and the various per-strategy yf.download calls) checks how
MANY bars came back, but nothing has ever checked whether the bars
themselves are real — a bad tick, a decimal-point glitch, or a stale/
duplicated row would sail straight through into every strategy's
decision-making. A bot is only as good as its data; this is the one
missing, concrete, cheaply-fixable piece of that problem (dark pools and
institutional order flow are not — no amount of code here can see those).

validate_ohlc() drops rows that are physically impossible or clearly
corrupt and flags bars that are suspicious but not necessarily wrong
(e.g. a genuinely huge real move vs. a bad tick look identical from a
single bar — those are logged, not silently dropped, since dropping a
real move would be its own data-integrity failure).
"""
from datetime import datetime, timezone
import pandas as pd

MAX_SINGLE_BAR_MOVE_PCT = 0.05  # 5% in one bar is extreme for spot gold outside a genuine flash event


def _log_issues(label: str, issues: list):
    """Persists issues to bot_memory so the dashboard can show them — printing
    to Railway logs alone means nobody ever sees this outside a manual log dive."""
    try:
        from database import load_memory, save_memory
        log = load_memory("data_quality_log", [])
        for i in issues:
            log.append({"label": label, "issue": i, "time": datetime.now(timezone.utc).isoformat()})
        log = log[-100:]
        save_memory("data_quality_log", log)
    except Exception:
        pass


def validate_ohlc(df: pd.DataFrame, label: str = "") -> tuple:
    """
    Returns (clean_df, issues). `clean_df` has impossible rows removed;
    `issues` is a list of human-readable strings describing what was
    found, empty if the data looked clean. Never raises — a validation
    bug should never be able to take down a real fetch.
    """
    issues = []
    if df is None or df.empty:
        return df, issues
    try:
        work = df.copy()

        for col in ("Open", "High", "Low", "Close"):
            if col not in work.columns:
                return df, issues  # not a standard OHLC frame, don't guess

        # Physically impossible or non-numeric bars
        numeric_ok = work[["Open", "High", "Low", "Close"]].apply(pd.to_numeric, errors="coerce").notna().all(axis=1)
        positive   = (work[["Open", "High", "Low", "Close"]] > 0).all(axis=1)
        coherent   = (work["High"] >= work["Low"]) & \
                     (work["High"] >= work["Open"]) & (work["High"] >= work["Close"]) & \
                     (work["Low"]  <= work["Open"]) & (work["Low"]  <= work["Close"])
        valid = numeric_ok & positive & coherent
        n_bad = int((~valid).sum())
        if n_bad:
            issues.append(f"{label}: dropped {n_bad} physically impossible bar(s) (bad OHLC ordering, zero/negative, or non-numeric)")
        work = work[valid]

        # Duplicate timestamps — keep the last (most recently written) copy
        if work.index.duplicated().any():
            n_dup = int(work.index.duplicated().sum())
            issues.append(f"{label}: removed {n_dup} duplicate timestamp(s)")
            work = work[~work.index.duplicated(keep="last")]

        # Suspiciously large single-bar move — flagged, not dropped, since a
        # real flash move and a bad tick look identical from one bar alone.
        if len(work) > 1:
            pct_change = work["Close"].pct_change().abs()
            spikes = pct_change[pct_change > MAX_SINGLE_BAR_MOVE_PCT]
            if len(spikes):
                issues.append(f"{label}: {len(spikes)} bar(s) moved >{MAX_SINGLE_BAR_MOVE_PCT*100:.0f}% in a single bar — "
                               f"could be a real spike or a bad tick, kept but flagged")

        if issues:
            for i in issues:
                print(f"  [DataQuality] {i}")
            _log_issues(label, issues)

        return work, issues
    except Exception as e:
        print(f"  [DataQuality] Validation error ({label}): {e} — returning unvalidated data rather than blocking")
        return df, issues
