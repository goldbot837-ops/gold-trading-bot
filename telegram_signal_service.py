"""
telegram_signal_service.py — standalone XAUUSD 5m trade-setup signal service.

Deliberately independent of gold_autotrader.py / dashboard / engine / agents /
strategies: no imports from any of them, no shared database, no shared state.
This is its own process, meant to run as its own Railway service. It does not
place trades, read the bot's positions, or affect the bot in any way — it only
reads public live gold price data and pushes a live discretionary trade
read-out to Telegram, twice a day.

Unlike a fixed if/else strategy, the actual trade judgment (direction, entry
zone, stop loss, targets, risk read) is produced by a live call to the Claude
API each cycle — the computed indicators below are the *inputs* to that
judgment, not the judgment itself.

Required env vars:
  TELEGRAM_BOT_TOKEN   — from @BotFather
  TELEGRAM_CHAT_ID     — from @userinfobot (or your own chat id)
  ANTHROPIC_API_KEY    — from console.anthropic.com (separate from Claude Code)
Optional:
  ANTHROPIC_MODEL      — defaults to claude-sonnet-5
  SIGNAL_TIMES_UTC     — comma-separated HH:MM in UTC, defaults to "07:00,12:00"
                          (London open, New York open)

Run once immediately (for testing a deploy) with: python telegram_signal_service.py --once
"""
import os
import sys
import time
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests
import numpy as np
import pandas as pd
import yfinance as yf
import schedule

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
SIGNAL_TIMES_UTC = [t.strip() for t in os.environ.get("SIGNAL_TIMES_UTC", "07:00,12:00").split(",") if t.strip()]

_sent_today = {}  # {"HH:MM": "YYYY-MM-DD"} — in-memory dedup guard, resets on restart


# ── Data fetch ────────────────────────────────────────────────────
def _flatten(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


def fetch_5m():
    df = yf.download("GC=F", period="5d", interval="5m", auto_adjust=True, progress=False)
    return _flatten(df).tail(150)


def fetch_daily():
    df = yf.download("GC=F", period="10d", interval="1d", auto_adjust=True, progress=False)
    return _flatten(df)


# ── Indicators (self-contained — no shared code with the bot) ──────
def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def daily_pivots(df_daily: pd.DataFrame) -> dict:
    """Standard floor pivots from the previous COMPLETE day's OHLC —
    df_daily's last row is today's still-forming bar, so use iloc[-2]."""
    prev = df_daily.iloc[-2]
    pdh, pdl, pdc = float(prev["High"]), float(prev["Low"]), float(prev["Close"])
    pp = (pdh + pdl + pdc) / 3
    return {
        "PP": pp, "R1": 2 * pp - pdl, "R2": pp + (pdh - pdl),
        "S1": 2 * pp - pdh, "S2": pp - (pdh - pdl),
        "PDH": pdh, "PDL": pdl, "PDC": pdc,
    }


def swing_points(df: pd.DataFrame, w: int = 3, lookback: int = 60):
    highs, lows = df["High"].values, df["Low"].values
    n = len(df)
    sh, sl = [], []
    start = max(w, n - lookback)
    for i in range(start, n - w):
        if highs[i] == max(highs[i - w:i + w + 1]):
            sh.append((df.index[i], float(highs[i])))
        if lows[i] == min(lows[i - w:i + w + 1]):
            sl.append((df.index[i], float(lows[i])))
    return sh[-4:], sl[-4:]


def find_fvgs(df: pd.DataFrame, lookback: int = 30):
    """3-candle fair value gaps, both directions, over the last `lookback` bars."""
    out = []
    n = len(df)
    start = max(1, n - lookback)
    highs, lows = df["High"].values, df["Low"].values
    for i in range(start, n - 1):
        hi_prev, lo_next = highs[i - 1], lows[i + 1]
        lo_prev, hi_next = lows[i - 1], highs[i + 1]
        if lo_next > hi_prev:
            out.append({"direction": "BULLISH", "low": round(float(hi_prev), 2),
                         "high": round(float(lo_next), 2), "time": str(df.index[i])})
        if hi_next < lo_prev:
            out.append({"direction": "BEARISH", "low": round(float(hi_next), 2),
                         "high": round(float(lo_prev), 2), "time": str(df.index[i])})
    return out[-6:]


def detect_sweep(df: pd.DataFrame, sh, sl):
    """Did the latest closed candle pierce the most recent swing high/low
    and then close back inside it? Same liquidity-sweep definition the rest
    of this project's strategies use — a probe beyond a level that fails to
    hold, not just 'price went up'."""
    if len(df) < 2:
        return None
    last = df.iloc[-2]  # last fully closed candle
    o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
    if sh:
        level = sh[-1][1]
        if h > level and c < level:
            return {"direction": "SHORT", "swept_level": round(level, 2), "wick": round(h, 2)}
    if sl:
        level = sl[-1][1]
        if l < level and c > level:
            return {"direction": "LONG", "swept_level": round(level, 2), "wick": round(l, 2)}
    return None


def fetch_dxy():
    """US Dollar Index — free via yfinance, no API key. Returns last close and
    % change vs the prior close, same style the bot's own dashboard reports."""
    try:
        df = yf.download("DX-Y.NYB", period="5d", interval="1d", auto_adjust=True, progress=False)
        df = _flatten(df)
        if len(df) < 2:
            return None
        last, prev = float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
        return {"last": round(last, 3), "pct_change": round((last - prev) / prev * 100, 3)}
    except Exception as e:
        print(f"[SignalService] DXY fetch failed: {e}")
        return None


def fetch_gold_news(limit: int = 5):
    """Free Yahoo Finance RSS headline feed for gold futures — no API key."""
    try:
        resp = requests.get(
            "https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC=F&region=US&lang=en-US",
            headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        items = root.findall(".//item")[:limit]
        return [it.findtext("title") for it in items if it.findtext("title")]
    except Exception as e:
        print(f"[SignalService] News fetch failed: {e}")
        return None


def fetch_cot_gold():
    """CFTC's own public reporting API (Legacy COT, Gold - COMEX) — free,
    no API key. 'Managed Money' = the large-speculator category, the same
    institutional-positioning read the bot's dashboard shows."""
    try:
        resp = requests.get(
            "https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
            params={"$where": "market_and_exchange_names='GOLD - COMMODITY EXCHANGE INC.'",
                    "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 2},
            timeout=15,
        )
        resp.raise_for_status()
        rows = resp.json()
        if len(rows) < 1:
            return None
        latest = rows[0]
        net_long = int(latest["m_money_positions_long_all"]) - int(latest["m_money_positions_short_all"])
        out = {"as_of": latest["report_date_as_yyyy_mm_dd"][:10], "managed_money_net_long": net_long}
        if len(rows) > 1:
            prev = rows[1]
            prev_net = int(prev["m_money_positions_long_all"]) - int(prev["m_money_positions_short_all"])
            out["week_over_week_change"] = net_long - prev_net
        return out
    except Exception as e:
        print(f"[SignalService] COT fetch failed: {e}")
        return None


def volume_profile(df: pd.DataFrame, bins: int = 30, value_area_pct: float = 0.70):
    """Anchored on today's session (real GC=F futures volume, unlike spot FX)."""
    if "Volume" not in df.columns or df["Volume"].sum() <= 0:
        return None
    today = df.index[-1].date()
    seg = df[df.index.date == today]
    if len(seg) < 5:
        seg = df.tail(60)
    lo, hi = float(seg["Low"].min()), float(seg["High"].max())
    if hi <= lo:
        return None
    width = (hi - lo) / bins
    counts = np.zeros(bins)
    for _, row in seg.iterrows():
        c, v = float(row["Close"]), float(row["Volume"])
        b = min(int((c - lo) / width), bins - 1)
        counts[b] += v
    poc_bin = int(np.argmax(counts))
    poc = lo + (poc_bin + 0.5) * width
    order = np.argsort(-counts)
    total, cum, included = counts.sum(), 0.0, []
    for b in order:
        if cum >= value_area_pct * total:
            break
        included.append(b)
        cum += counts[b]
    included.sort()
    return {"poc": round(poc, 2), "val": round(lo + included[0] * width, 2),
            "vah": round(lo + (included[-1] + 1) * width, 2)}


# ── Build the live data digest fed to Claude ────────────────────────
def build_digest() -> str:
    df5 = fetch_5m()
    dfd = fetch_daily()

    closes = df5["Close"]
    ema9, ema20 = ema(closes, 9), ema(closes, 20)
    rsi14 = rsi(closes, 14)
    pivots = daily_pivots(dfd)
    sh, sl = swing_points(df5)
    fvgs = find_fvgs(df5)
    avp = volume_profile(df5)
    sweep = detect_sweep(df5, sh, sl)
    dxy = fetch_dxy()
    news = fetch_gold_news()
    cot = fetch_cot_gold()

    today = df5.index[-1].date()
    session_df = df5[df5.index.date == today]
    session_high = float(session_df["High"].max()) if len(session_df) else None
    session_low = float(session_df["Low"].min()) if len(session_df) else None

    # Raw recent candles, not just the last one — this is what actually lets
    # the model trace momentum/exhaustion/structure the way a human reading
    # the chart would, instead of reasoning off summary stats alone.
    recent = df5.tail(40)
    raw_candles = [
        {"time": str(idx), "open": round(float(r["Open"]), 2), "high": round(float(r["High"]), 2),
         "low": round(float(r["Low"]), 2), "close": round(float(r["Close"]), 2)}
        for idx, r in recent.iterrows()
    ]

    digest = {
        "as_of_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "recent_5m_candles_oldest_to_newest": raw_candles,
        "ema9": round(float(ema9.iloc[-1]), 2),
        "ema20": round(float(ema20.iloc[-1]), 2),
        "rsi14": round(float(rsi14.iloc[-1]), 2),
        "daily_pivots": {k: round(v, 2) for k, v in pivots.items()},
        "session_high": round(session_high, 2) if session_high else None,
        "session_low": round(session_low, 2) if session_low else None,
        "recent_swing_highs": [{"time": str(t), "price": p} for t, p in sh],
        "recent_swing_lows": [{"time": str(t), "price": p} for t, p in sl],
        "fair_value_gaps": fvgs,
        "anchored_volume_profile": avp,
        "liquidity_sweep": sweep,
        "dxy_us_dollar_index": dxy,
        "cot_institutional_positioning": cot,
        "recent_gold_news_headlines": news,
        "note": "Any field above that is null means that data source failed "
                "this cycle — say so explicitly rather than inventing a "
                "number or headline for it.",
    }
    return json.dumps(digest, indent=2)


# ── Claude call — the actual live reasoning ─────────────────────────
SYSTEM_PROMPT = """You are a professional XAUUSD (gold) day-trading analyst. \
You will be given live 5-minute market data: the last ~40 raw 5-minute \
candles (read these yourself to judge momentum, exhaustion, and structure — \
don't just rely on the summary fields), EMA9/EMA20, RSI14, daily pivot \
levels, recent swing highs/lows, fair value gaps, a detected liquidity sweep \
if one just occurred, an anchored volume profile if available, the US Dollar \
Index (DXY) level and % change, CFTC COT institutional positioning, and \
recent gold news headlines. Using liquidity sweep, market structure shift \
(MSS — judge this yourself from the raw candles and swing points, the same \
way you would by reading a chart), fair value gap (FVG), pivot levels, \
support/resistance (from swing structure), anchored volume profile, trend \
structure, EMA, RSI, and the fundamental context (DXY, COT, news), produce \
ONE concrete 5-minute day-trade setup.

Reply in exactly this format, with real numbers, no placeholders:

Direction: BUY (LONG) or SELL (SHORT)
Entry zone: $X - $Y
Stop loss: $X
TP1: $X
TP2: $X
TP3: $X
Invalidation: <price/condition>
Rationale: <2-3 sentences citing the specific structure — sweep, MSS, FVG, \
pivot, EMA/RSI reading — that justifies this, and any caveat (e.g. overbought \
RSI, unconfirmed MSS, thin data) a trader should know>

If the data does not support a clean setup right now (e.g. inside a value \
area with no structure edge), say so plainly instead of forcing a trade — \
reply "NO SETUP: <why>" instead of the table."""


def call_claude(digest: str) -> str:
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": ANTHROPIC_MODEL,
            "max_tokens": 700,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": f"Live XAUUSD 5m data:\n{digest}"}],
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["content"][0]["text"]


# ── Telegram push ────────────────────────────────────────────────
def send_telegram(text: str):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("[SignalService] Telegram not configured — set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    resp = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=10)
    if resp.status_code != 200:
        print(f"[SignalService] Telegram send failed: {resp.status_code} {resp.text}")


# ── Cycle ────────────────────────────────────────────────────────
def run_cycle(slot_label: str = "manual"):
    print(f"[SignalService] Running cycle ({slot_label}) at {datetime.now(timezone.utc).isoformat()}")
    if not ANTHROPIC_API_KEY:
        print("[SignalService] ANTHROPIC_API_KEY not set — skipping cycle")
        return
    try:
        digest = build_digest()
        setup = call_claude(digest)
        header = f"XAUUSD 5m — {slot_label}\n{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n\n"
        send_telegram(header + setup)
        print("[SignalService] Sent.")
    except Exception as e:
        print(f"[SignalService] Cycle error: {e}")
        send_telegram(f"XAUUSD signal service error ({slot_label}): {e}")


def _scheduled(slot: str):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _sent_today.get(slot) == today:
        return
    _sent_today[slot] = today
    label = "London open" if slot == SIGNAL_TIMES_UTC[0] else "NY open" if len(SIGNAL_TIMES_UTC) > 1 and slot == SIGNAL_TIMES_UTC[1] else slot
    run_cycle(label)


def main():
    if "--once" in sys.argv:
        run_cycle("manual test")
        return

    for t in SIGNAL_TIMES_UTC:
        schedule.every().day.at(t).do(_scheduled, slot=t)
        print(f"[SignalService] Scheduled daily run at {t} UTC")

    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()
