"""
telegram_signal_service.py — XAUUSD Live Signal Generation & Signal Lifecycle Service.

Generates discretionary trade setups via Claude API, persists immutable signals,
and continuously monitors active signals with a restart-safe SignalLifecycleEngine.
Pushes verified lifecycle event updates (TP1, TP2, Protective Stop, Exit) to Telegram
with strict self-consistency pre-send assertions.

Required env vars:
  TELEGRAM_BOT_TOKEN   — from @BotFather
  TELEGRAM_CHAT_ID     — from @userinfobot
  ANTHROPIC_API_KEY    — from console.anthropic.com

Launch mode (Railway worker):
  Combined with the autotrader via the Procfile worker line so scheduled
  XAUUSD signals (SIGNAL_TIMES_UTC) are delivered to Telegram while live
  trading continues in parallel.
"""

import os
import sys
import time
import json
import re
import threading
import logging
import xml.etree.ElementTree as ET
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta

import requests
import numpy as np
import pandas as pd
import schedule

from advanced.market_data_provider import CompositeMarketDataProvider
from advanced.signal_lifecycle_engine import (
    SignalLifecycleEngine,
    POSITION_CLOSED,
    EXIT_TP3,
    EXIT_TRAILING_STOP_PROFIT,
    EXIT_SL,
)

log = logging.getLogger("telegram_signal_service")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
SIGNAL_TIMES_UTC = [t.strip() for t in os.environ.get("SIGNAL_TIMES_UTC", "07:00,12:00").split(",") if t.strip()]


# ── Dedup persistence (cross-process safety) ─────────────────────
def _load_initial_sent_today() -> Dict[str, str]:
    """Load the in-flight send dedup map from Postgres bot_memory so a
    restart or a duplicate process can't re-send a slot already delivered.

    Graceful fallback: on any DB hiccup return an empty map — a transient
    dedup reset is a safer failure mode than dropping the whole service.
    """
    try:
        from database import load_memory
        loaded = load_memory("telegram_sent_slots", default={})
        if isinstance(loaded, dict):
            return {str(k): str(v) for k, v in loaded.items()}
    except Exception as e:
        log.warning(f"[SignalService] Failed to load sent-slot state: {e}")
    return {}


def _save_sent_today() -> None:
    try:
        from database import save_memory
        save_memory("telegram_sent_slots", _sent_today)
    except Exception as e:
        log.warning(f"[SignalService] Failed to persist sent-slot state: {e}")


_sent_today = _load_initial_sent_today()  # persisted across restarts & duplicate processes
_market_provider = CompositeMarketDataProvider()
_active_engines: Dict[str, SignalLifecycleEngine] = {}
_lock = threading.Lock()


# ── Persistence Helpers ──────────────────────────────────────────
def _load_active_signals_state() -> Dict[str, dict]:
    try:
        from database import load_memory
        return load_memory("active_telegram_signals", default={})
    except Exception as e:
        log.warning(f"Failed to load active signals state: {e}")
        return {}


def _save_active_signals_state(state: Dict[str, dict]):
    try:
        from database import save_memory
        save_memory("active_telegram_signals", state)
    except Exception as e:
        log.warning(f"Failed to save active signals state: {e}")


# ── Consistency Guard ────────────────────────────────────────────
def assert_telegram_message_consistency(text: str, state_summary: dict):
    """Enforces that Telegram message text never contradicts engine state."""
    text_upper = text.upper()
    targets = state_summary.get("targets", {})
    tp3_hit = targets.get("tp3", False)
    exit_reason = state_summary.get("exit_reason", "")

    # Check for positive claim of TP3 hit
    is_claiming_tp3_positive = (
        ("TP3 REACHED" in text_upper or "TP3 HIT" in text_upper)
        and "TP3 REACHED: FALSE" not in text_upper
        and "TP3 NOT REACHED" not in text_upper
    )

    if is_claiming_tp3_positive and not tp3_hit:
        raise ValueError(
            f"Consistency Assertion Violation: Message claims TP3 hit, but state summary proves tp3={tp3_hit}"
        )

    if "WIN" in text_upper and exit_reason == EXIT_SL and not (targets.get("tp1") or targets.get("tp2")):
        raise ValueError(
            "Consistency Assertion Violation: Message claims WIN on pure SL exit without target progress"
        )


# ── Setup Text Parser ───────────────────────────────────────────
def parse_setup_text(setup_text: str) -> Optional[dict]:
    """Parse generated setup text into structured parameters."""
    if "NO SETUP" in setup_text.upper():
        return None

    try:
        dir_match = re.search(r"Direction:\s*(BUY|SELL|LONG|SHORT)", setup_text, re.I)
        direction = "LONG" if dir_match and ("BUY" in dir_match.group(1).upper() or "LONG" in dir_match.group(1).upper()) else "SHORT"

        entry_match = re.search(r"Entry zone:\s*\$?([\d.]+)\s*-\s*\$?([\d.]+)", setup_text, re.I)
        sl_match = re.search(r"Stop loss:\s*\$?([\d.]+)", setup_text, re.I)
        tp1_match = re.search(r"TP1:\s*\$?([\d.]+)", setup_text, re.I)
        tp2_match = re.search(r"TP2:\s*\$?([\d.]+)", setup_text, re.I)
        tp3_match = re.search(r"TP3:\s*\$?([\d.]+)", setup_text, re.I)

        if not (entry_match and sl_match and tp1_match and tp2_match and tp3_match):
            return None

        e_low = min(float(entry_match.group(1)), float(entry_match.group(2)))
        e_high = max(float(entry_match.group(1)), float(entry_match.group(2)))

        sig_id = f"SIG_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"

        return {
            "signal_id": sig_id,
            "version": 1,
            "symbol": "XAUUSD",
            "direction": direction,
            "entry_zone": {"low": e_low, "high": e_high},
            "initial_sl": float(sl_match.group(1)),
            "current_sl": float(sl_match.group(1)),
            "tp1": float(tp1_match.group(1)),
            "tp2": float(tp2_match.group(1)),
            "tp3": float(tp3_match.group(1)),
            "setup_text": setup_text,
            "created_at_utc": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        log.error(f"Error parsing setup text: {e}")
        return None


# ── Data fetch ────────────────────────────────────────────────────
def _flatten(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


def fetch_5m():
    df = _market_provider.get_candles_5m("XAU/USD", limit=150)
    if df is None or df.empty:
        from twelve_data_helper import get_5m
        df = get_5m("XAU/USD", "5d")
        if df is not None:
            df = df.tail(150)
    return df if df is not None else pd.DataFrame()


def fetch_daily():
    from twelve_data_helper import fetch_candles
    df = fetch_candles("XAU/USD", "1d", outputsize=10)
    if df is None or df.empty:
        return pd.DataFrame()
    return df


# ── Indicators ───────────────────────────────────────────────────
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
    if len(df) < 2:
        return None
    last = df.iloc[-2]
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
    try:
        from twelve_data_helper import fetch_candles
        df = fetch_candles("DXY", "1d", outputsize=10)
        if df is None or df.empty or len(df) < 2:
            return None
        last, prev = float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
        return {"last": round(last, 3), "pct_change": round((last - prev) / prev * 100, 3)}
    except Exception as e:
        log.warning(f"DXY fetch failed: {e}")
        return None


def fetch_gold_news(limit: int = 5):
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
        log.warning(f"News fetch failed: {e}")
        return None


def fetch_cot_gold():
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
        log.warning(f"COT fetch failed: {e}")
        return None


def volume_profile(df: pd.DataFrame, bins: int = 30, value_area_pct: float = 0.70):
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


from concurrent.futures import ThreadPoolExecutor


def build_digest() -> str:
    with ThreadPoolExecutor(max_workers=5) as executor:
        f_5m = executor.submit(fetch_5m)
        f_daily = executor.submit(fetch_daily)
        f_dxy = executor.submit(fetch_dxy)
        f_news = executor.submit(fetch_gold_news)
        f_cot = executor.submit(fetch_cot_gold)

        df5 = f_5m.result()
        dfd = f_daily.result()
        dxy = f_dxy.result()
        news = f_news.result()
        cot = f_cot.result()

    closes = df5["Close"]
    ema9, ema20 = ema(closes, 9), ema(closes, 20)
    rsi14 = rsi(closes, 14)
    pivots = daily_pivots(dfd)
    sh, sl = swing_points(df5)
    fvgs = find_fvgs(df5)
    avp = volume_profile(df5)
    sweep = detect_sweep(df5, sh, sl)

    today = df5.index[-1].date()
    session_df = df5[df5.index.date == today]
    session_high = float(session_df["High"].max()) if len(session_df) else None
    session_low = float(session_df["Low"].min()) if len(session_df) else None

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
    }
    return json.dumps(digest, indent=2)


SYSTEM_PROMPT = """You are a professional XAUUSD (gold) day-trading analyst. \
Produce ONE concrete 5-minute day-trade setup.

Reply in exactly this format, with real numbers, no placeholders:

Direction: BUY (LONG) or SELL (SHORT)
Entry zone: $X - $Y
Stop loss: $X
TP1: $X
TP2: $X
TP3: $X
Invalidation: <price/condition>
Rationale: <2-3 sentences citing structure>"""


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
            "max_tokens": 400,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": f"Live XAUUSD 5m data:\n{digest}"}],
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["content"][0]["text"]


def _ensure_identity_header(text: str) -> str:
    s = text.strip()
    if s.startswith("⚡ <b>Gold Neural Bot</b> ⚡") or s.startswith("⚡ Gold Neural Bot ⚡"):
        return text
    for old_tag in [
        "⚡ <b>Neural Web Bot</b> ⚡\n━━━━━━━━━━━━━━━━━━━━\n",
        "⚡ Neural Web Bot ⚡\n━━━━━━━━━━━━━━━━━━━━\n",
        "⚡ <b>Neural Gold Bot</b> ⚡\n━━━━━━━━━━━━━━━━━━━━\n",
        "⚡ Neural Gold Bot ⚡\n━━━━━━━━━━━━━━━━━━━━\n",
    ]:
        if text.startswith(old_tag):
            text = text[len(old_tag):]
            break
    header = "⚡ <b>Gold Neural Bot</b> ⚡\n━━━━━━━━━━━━━━━━━━━━\n"
    return header + text


def send_telegram(text: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "6180371132")
    if not (token and chat_id):
        log.warning("[SignalService] Telegram not configured — set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")
        return
    formatted_text = _ensure_identity_header(text)
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(url, json={"chat_id": chat_id, "text": formatted_text, "parse_mode": "HTML"}, timeout=10)
    if resp.status_code != 200:
        log.error(f"[SignalService] Telegram send failed: {resp.status_code} {resp.text}")
        raise RuntimeError(f"Telegram send failed: {resp.status_code}")


_monitor_health = {
    "started_at": datetime.now(timezone.utc).isoformat(),
    "last_monitor_cycle_at": None,
    "last_successful_observation_at": None,
    "active_signal_count": 0,
    "last_monitor_error": None
}


def get_monitor_health_status() -> dict:
    """Return health metrics for the signal lifecycle monitor worker thread."""
    with _lock:
        status = dict(_monitor_health)
        status["active_signal_count"] = len(_active_engines)
        return status


# ── Signal Lifecycle Monitoring Background Loop ────────────────────
def _monitor_active_signals_loop():
    log.info("[SignalService] Persistent signal lifecycle monitoring worker started.")
    while True:
        try:
            now_str = datetime.now(timezone.utc).isoformat()
            _monitor_health["last_monitor_cycle_at"] = now_str
            obs = _market_provider.get_latest_observation("XAUUSD")
            if not obs or obs.get("data_quality") != "VALID":
                try:
                    from engine.free_gold_feed import get_live_gold_spot
                    spot = get_live_gold_spot()
                    if spot and spot.get("price") and spot["price"] > 1000:
                        obs = {
                            "price": float(spot["price"]),
                            "data_quality": "VALID",
                            "received_at_utc": now_str,
                            "source": spot.get("source", "free_gold_feed")
                        }
                except Exception:
                    pass

            if obs and obs.get("data_quality") == "VALID":
                _monitor_health["last_successful_observation_at"] = obs.get("received_at_utc") or now_str
                with _lock:
                    state_store = _load_active_signals_state()
                    
                    # Instantiate any new engines from state
                    for sig_id, sig_data in state_store.items():
                        if sig_id not in _active_engines:
                            _active_engines[sig_id] = SignalLifecycleEngine(sig_data)

                    _monitor_health["active_signal_count"] = len(_active_engines)

                    keys_to_remove = []
                    for sig_id, engine in list(_active_engines.items()):
                        events = engine.process_observation(obs)
                        summary = engine.get_state_summary()

                        for evt in events:
                            event_type = evt["event_type"]
                            px = evt["price"]
                            
                            # Construct Telegram notification
                            if event_type == "TP1_REACHED":
                                msg = f"🎯 <b>XAUUSD Signal #{sig_id} Update</b>\nTP1 Reached @ ${px:,.2f}!\nStop moved to Breakeven (${engine.current_sl:,.2f})."
                            elif event_type == "TP2_REACHED":
                                msg = f"🎯🎯 <b>XAUUSD Signal #{sig_id} Update</b>\nTP2 Reached @ ${px:,.2f}!\nStop locked at TP1 level (${engine.current_sl:,.2f})."
                            elif event_type == "TP3_REACHED":
                                msg = f"🏆 <b>XAUUSD Signal #{sig_id} FINAL TP3 HIT!</b>\nTarget 3 reached @ ${px:,.2f}.\nTrade Closed with Full Targets."
                            elif event_type == "SIGNAL_EXITED":
                                if engine.exit_reason == EXIT_TRAILING_STOP_PROFIT:
                                    msg = f"🛡️ <b>XAUUSD Signal #{sig_id} Trade Closed</b>\nExit Reason: Protective Trailing Stop @ ${px:,.2f}\nFinal Outcome: PROFITABLE EXIT (TP1/TP2 Locked)\nTP3 Reached: FALSE"
                                elif engine.exit_reason == EXIT_SL:
                                    msg = f"❌ <b>XAUUSD Signal #{sig_id} Stop Loss Hit</b>\nExited @ ${px:,.2f}"
                                else:
                                    msg = f"ℹ️ <b>XAUUSD Signal #{sig_id} Closed</b>\nExit Reason: {engine.exit_reason} @ ${px:,.2f}"
                            else:
                                msg = None

                            if msg:
                                assert_telegram_message_consistency(msg, summary)
                                send_telegram(msg)

                            # Auto-sync event to Gold Brain DB & Continuous Learning Engine (0 API calls)
                            try:
                                from advanced.gold_brain_db import save_gold_brain_event, process_manual_outcome
                                s_num = int(sig_id) if str(sig_id).isdigit() else None
                                if s_num:
                                    save_gold_brain_event(s_num, event_type, f"Auto-detected tick hit at ${px:,.2f}")
                                    process_manual_outcome(s_num)
                            except Exception as e_gb:
                                log.warning("[SignalService] Auto-outcome sync to Gold Brain DB warning: %s", e_gb)

                        # Update persistent state
                        state_store[sig_id] = summary
                        if engine.position_state == POSITION_CLOSED:
                            keys_to_remove.append(sig_id)

                    _save_active_signals_state(state_store)
                    for k in keys_to_remove:
                        _active_engines.pop(k, None)

            _monitor_health["last_monitor_error"] = None
        except Exception as e:
            err_msg = str(e)
            log.error(f"[SignalService] Error in lifecycle monitoring loop: {err_msg}")
            _monitor_health["last_monitor_error"] = err_msg

        time.sleep(10)


# ── Telegram Interactive Command Handlers ────────────────────────
def _handle_funding_status_command():
    try:
        from engine.portfolio_state import get_funding_compliance_status
        from news_guard import is_red_folder_shield_active
        comp = get_funding_compliance_status()
        active_news, news_reason = is_red_folder_shield_active()

        stage_clean = (comp.get("stage") or "PHASE_1").replace("_", " ")
        cur_eq = comp.get("current_equity", 5000.0)
        tgt_eq = comp.get("target_equity", 5400.0)
        pnl = comp.get("current_profit", 0.0)
        prog = comp.get("progress_pct", 0.0)
        qdays = comp.get("qualifying_days", 0)
        rqdays = comp.get("required_qualifying_days", 3)
        buffer_rem = comp.get("daily_buffer_remaining", 75.0)
        trades_today = comp.get("today_trade_count", 0)
        max_trades = comp.get("max_daily_trades", 3)

        news_badge = f"⚠️ ACTIVE ({news_reason})" if active_news else "🟢 Clear (No High-Impact Lockout)"

        msg = (
            f"🏆 <b>PYKE $5K FUNDED ACCOUNT STATUS</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Cycle</b>: #{comp.get('cycle_number', 1)} ({stage_clean})\n"
            f"• <b>Current Equity</b>: <b>${cur_eq:,.2f} USD</b>\n"
            f"• <b>Net Realized P&L</b>: <b>{'+' if pnl>=0 else ''}${pnl:,.2f}</b>\n"
            f"• <b>Stage Target</b>: ${tgt_eq:,.2f} (+{prog:.1f}%)\n"
            f"• <b>Qualifying Days</b>: <b>{qdays} / {rqdays} Days</b> (≥+$25/day)\n"
            f"• <b>Daily Stop Buffer</b>: <b>${buffer_rem:,.2f}</b> remaining\n"
            f"• <b>Trades Today</b>: {trades_today} / {max_trades}\n"
            f"• <b>Hard Loss Floor</b>: $4,500.00 (-10.0% max loss)\n"
            f"• <b>News Risk Shield</b>: {news_badge}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"<i>Type /qualifying_days for daily breakdown, or /rules for prop firm rules.</i>"
        )
        send_telegram(msg)
    except Exception as e:
        log.error("[SignalService] _handle_funding_status_command error: %s", e)
        send_telegram(f"❌ Error fetching funding status: {e}")


def _handle_qualifying_days_command():
    try:
        from engine.portfolio_state import get_funding_compliance_status
        comp = get_funding_compliance_status()
        qdays_count = comp.get("qualifying_days", 0)
        req = comp.get("required_qualifying_days", 3)

        rows = []
        try:
            from engine.portfolio_state import _pool_conn
            with _pool_conn() as (conn, cur):
                cur.execute("SELECT trading_date, realized_pnl, trade_count FROM qualifying_days ORDER BY trading_date DESC LIMIT 10;")
                rows = cur.fetchall()
        except Exception:
            rows = []

        lines = [
            "📅 <b>QUALIFYING TRADING DAYS LEDGER</b>",
            "━━━━━━━━━━━━━━━━━━",
            "<b>Rule</b>: Minimum 3 individual trading days with net closed profit ≥ +$25.00",
            f"<b>Current Progress</b>: <b>{qdays_count} / {req} Days Completed</b>",
            "━━━━━━━━━━━━━━━━━━"
        ]
        if rows:
            lines.append("<b>Recorded Qualifying Days:</b>")
            for r in rows:
                date_str = str(r[0])
                profit = float(r[1])
                cnt = int(r[2])
                lines.append(f"• <b>{date_str}</b>: +${profit:,.2f} ({cnt} trades) ✅")
        else:
            lines.append("<i>No qualifying days recorded in active cycle yet. Book ≥+$25.00 in a day to register!</i>")

        lines.append("━━━━━━━━━━━━━━━━━━")
        send_telegram("\n".join(lines))
    except Exception as e:
        log.error("[SignalService] _handle_qualifying_days_command error: %s", e)
        send_telegram(f"❌ Error fetching qualifying days: {e}")


def _handle_rules_command():
    msg = (
        "📋 <b>PYKE $5,000 PROP CHALLENGE RULES</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "1️⃣ <b>Phase 1 Evaluation</b>:\n"
        "   • Target: <b>$5,400.00</b> (+8.0% / +$400)\n"
        "   • Min Qualifying Days: <b>3 Days</b> (≥+$25/day)\n\n"
        "2️⃣ <b>Phase 2 Verification</b>:\n"
        "   • Target: <b>$5,250.00</b> (+5.0% / +$250)\n"
        "   • Min Qualifying Days: <b>3 Days</b> (≥+$25/day)\n\n"
        "3️⃣ <b>Master Funded Account</b>:\n"
        "   • Target: None (Infinite Payouts)\n"
        "   • Profit Split: <b>80% Trader / 20% Firm</b>\n"
        "   • Payout Buffer: Minimum $5,000.00 equity\n\n"
        "🛑 <b>Risk Constraints</b>:\n"
        "   • Daily Loss Limit: <b>$100.00</b> (2.0%)\n"
        "   • Guardian Safety Stop: <b>$75.00</b> daily loss (blocks new trades)\n"
        "   • Max Total Drawdown: <b>$4,500.00 Floor</b> (10.0% max loss)\n"
        "   • Inactivity Timeout: 30 Calendar Days\n"
        "   • News Shield: Red-Folder Lockout (30m pre / 15m post)\n"
        "   • Weekend Gap Lockout: Closes new trades Friday 20:00 UTC\n"
        "━━━━━━━━━━━━━━━━━━"
    )
    send_telegram(msg)


def _handle_news_command():
    try:
        from news_guard import get_upcoming_high_impact, is_red_folder_shield_active
        active_news, news_reason = is_red_folder_shield_active()
        upcoming = get_upcoming_high_impact()

        lines = [
            "📰 <b>ECONOMIC CALENDAR & NEWS SHIELD</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"<b>Current Shield Status</b>: {'🔴 <b>BLOCKED</b> (' + news_reason + ')' if active_news else '🟢 <b>SAFE TO TRADE</b>'}",
            "━━━━━━━━━━━━━━━━━━",
            "<b>Upcoming High-Impact USD Events (48h):</b>"
        ]
        if upcoming:
            for u in upcoming[:8]:
                lines.append(f"• <b>{u['time']}</b>: {u['title']}")
        else:
            lines.append("<i>No high-impact USD events scheduled in the next 48 hours.</i>")

        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append("<i>Red Folder News Shield automatically suspends trading 30m before and 15m after high-impact events.</i>")
        send_telegram("\n".join(lines))
    except Exception as e:
        log.error("[SignalService] _handle_news_command error: %s", e)
        send_telegram(f"❌ Error fetching economic calendar: {e}")


# ── Telegram Command Poller Thread ────────────────────────────────
def _telegram_command_poller_loop():
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        log.info("[SignalService] Telegram credentials not set — command poller disabled.")
        return

    log.info("[SignalService] Telegram command poller started (listening for 'trade', '/funding', '/rules', etc.).")
    last_update_id = 0
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"

    while True:
        try:
            params = {"offset": last_update_id + 1, "timeout": 15}
            resp = requests.get(url, params=params, timeout=20)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok"):
                    results = data.get("result", [])
                    for result in results:
                        last_update_id = result.get("update_id", last_update_id)
                        message = result.get("message") or result.get("channel_post") or {}
                        raw_text = (message.get("text") or "").strip()
                        cmd = raw_text.lower()
                        
                        if cmd in ("trade", "/trade", "signal", "/signal", "run", "/run"):
                            log.info(f"[SignalService] Received Telegram command '{raw_text}' — triggering signal cycle.")
                            threading.Thread(target=run_cycle, args=(f"Telegram command ({raw_text})",), daemon=True).start()
                        elif cmd in ("/funding", "/funding_status", "/status"):
                            log.info(f"[SignalService] Received Telegram command '{raw_text}' — sending funding status.")
                            threading.Thread(target=_handle_funding_status_command, daemon=True).start()
                        elif cmd in ("/qualifying_days", "/qdays"):
                            log.info(f"[SignalService] Received Telegram command '{raw_text}' — sending qualifying days.")
                            threading.Thread(target=_handle_qualifying_days_command, daemon=True).start()
                        elif cmd in ("/rules", "/pyke_rules", "/help"):
                            log.info(f"[SignalService] Received Telegram command '{raw_text}' — sending challenge rules.")
                            threading.Thread(target=_handle_rules_command, daemon=True).start()
                        elif cmd in ("/news", "/calendar"):
                            log.info(f"[SignalService] Received Telegram command '{raw_text}' — sending news calendar.")
                            threading.Thread(target=_handle_news_command, daemon=True).start()
                        elif cmd in ("/pnl", "pnl"):
                            log.info(f"[SignalService] Received Telegram command '{raw_text}' — sending PnL telemetry.")
                            def _handle_pnl():
                                try:
                                    from engine.portfolio_state import get_active_trade_live_pnl
                                    telemetry = get_active_trade_live_pnl()
                                    if not telemetry.get("has_active_trade"):
                                        send_telegram(
                                            "📊 <b>ACTIVE TRADE TELEMETRY</b>\n"
                                            "━━━━━━━━━━━━━━━━━━━━\n"
                                            "No trade currently open.\n"
                                            f"Vault Capital: ${telemetry.get('current_equity', 5000.0):,.2f} (100% Preserved)\n"
                                            "Session status: Standby for next institutional setup."
                                        )
                                    else:
                                        pips = telemetry.get("pips", 0.0)
                                        dollar = telemetry.get("dollar_pnl", 0.0)
                                        color = "🟢 IN PROFIT" if pips >= 0 else "🔴 IN DRAWDOWN"
                                        send_telegram(
                                            f"📊 <b>ACTIVE TRADE TELEMETRY</b>\n"
                                            f"━━━━━━━━━━━━━━━━━━━━\n"
                                            f"Signal #{telemetry.get('signal_num', 163)} ({telemetry.get('side', 'SELL')})\n"
                                            f"Entry: ${telemetry.get('entry', 4385.0):,.2f} | Spot: ${telemetry.get('spot', 4385.0):,.2f}\n"
                                            f"Floating PnL: {pips:+.1f} Pips ({dollar:+.2f}) [{color}]\n"
                                            f"Stop Loss: ${telemetry.get('sl', 4395.0):,.2f}\n"
                                            f"Target 1: ${telemetry.get('tp1', 4375.0):,.2f} (Auto Break-Even)\n"
                                            f"Size: 0.01 Lots ($5K Funded Account)"
                                        )
                                except Exception as e:
                                    log.error(f"[SignalService] PnL command error: {e}")
                            threading.Thread(target=_handle_pnl, daemon=True).start()
                        elif cmd in ("/start", "start"):
                            send_telegram(
                                "👑 <b>GOLDBOT PRO TERMINAL LINKED</b>\n"
                                "━━━━━━━━━━━━━━━━━━━━\n"
                                "Your Telegram is armed to receive:\n"
                                "• Session open/close notifications\n"
                                "• High-precision sniper signals\n"
                                "• Interactive 1-click execution & emergency exit\n"
                                "• Type <b>/pnl</b> at any time for live trade telemetry.\n"
                                "• Type <b>/rules</b>, <b>/funding</b>, <b>/news</b>, or <b>/trade</b> for full control."
                            )

                    if results:
                        continue
        except Exception as e:
            log.debug(f"[SignalService] Command poller error: {e}")
        time.sleep(0.1)


_cycle_running_lock = threading.Lock()
_is_cycle_running = False


def run_cycle(slot_label: str = "manual", _slot: str = None):
    global _is_cycle_running
    t_start = time.perf_counter()
    log.info(f"[SignalService] Running cycle ({slot_label}) at {datetime.now(timezone.utc).isoformat()}")

    with _cycle_running_lock:
        if _is_cycle_running:
            log.info("[SignalService] Signal cycle already in progress — ignoring duplicate concurrent command.")
            return
        _is_cycle_running = True

    try:
        # Check weekend market status
        now_utc = datetime.now(timezone.utc)
        is_weekend = (now_utc.weekday() == 5) or (now_utc.weekday() == 6 and now_utc.hour < 22)
        if is_weekend:
            msg = (
                "⚠️ <b>XAUUSD Market Closed</b>\n\n"
                "Gold markets (COMEX futures & Spot XAUUSD) are currently closed for the weekend.\n"
                "Next live session opens Sunday @ 22:00 UTC (Monday 03:30 AM IST).\n\n"
                "Live signal generation and continuous monitoring will resume automatically when markets open."
            )
            try:
                send_telegram(msg)
            except Exception as e:
                log.warning(f"[SignalService] Weekend notification send failed: {e}")
            total_ms = round((time.perf_counter() - t_start) * 1000, 1)
            log.info(f"[SignalService] [WEEKEND_FAST_PATH] Market closed notification processed in {total_ms}ms.")
            return

        if not ANTHROPIC_API_KEY:
            log.warning("[SignalService] ANTHROPIC_API_KEY not set — skipping cycle")
            return

        # 1. Market Data Collection
        t_data_start = time.perf_counter()
        digest = build_digest()
        market_data_ms = round((time.perf_counter() - t_data_start) * 1000, 1)

        # 2. LLM Analysis & Setup Generation
        t_llm_start = time.perf_counter()
        setup = call_claude(digest)
        llm_ms = round((time.perf_counter() - t_llm_start) * 1000, 1)

        # 3. Telegram Publish & Validation
        t_pub_start = time.perf_counter()
        header = f"XAUUSD 5m — {slot_label}\n{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n\n"
        send_telegram(header + setup)
        # Mark dedup AFTER successful Telegram send — retry on next slot if send failed
        if _slot:
            _sent_today[_slot] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            _save_sent_today()  # persist so a restart / duplicate process sees the slot as delivered
        parsed = parse_setup_text(setup)
        telegram_ms = round((time.perf_counter() - t_pub_start) * 1000, 1)

        # 4. Database Persistence & Engine Registration
        t_db_start = time.perf_counter()
        if parsed:
            with _lock:
                engine = SignalLifecycleEngine(parsed)
                _active_engines[parsed["signal_id"]] = engine
                state_store = _load_active_signals_state()
                state_store[parsed["signal_id"]] = engine.get_state_summary()
                _save_active_signals_state(state_store)
            log.info(f"[SignalService] Signal #{parsed['signal_id']} registered for continuous monitoring.")
        db_ms = round((time.perf_counter() - t_db_start) * 1000, 1)

        total_ms = round((time.perf_counter() - t_start) * 1000, 1)
        log.info(
            f"[SignalService] [LIVE_SIGNAL_PATH] Cycle complete in {total_ms}ms | "
            f"Data: {market_data_ms}ms | LLM: {llm_ms}ms | "
            f"Telegram: {telegram_ms}ms | DB: {db_ms}ms"
        )
    except Exception as e:
        log.error(f"[SignalService] Cycle error: {e}")
        try:
            send_telegram(f"XAUUSD signal service error ({slot_label}): {e}")
        except Exception as notify_err:
            log.error(f"[SignalService] Failed to send error notification to Telegram: {notify_err}")
    finally:
        with _cycle_running_lock:
            _is_cycle_running = False


def _scheduled(slot: str):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _sent_today.get(slot) == today:
        return
    label = "London open" if slot == SIGNAL_TIMES_UTC[0] else "NY open" if len(SIGNAL_TIMES_UTC) > 1 and slot == SIGNAL_TIMES_UTC[1] else slot
    run_cycle(label, _slot=slot)


def main():
    if "--once" in sys.argv:
        run_cycle("manual test")
        return

    # Start continuous background monitoring thread
    t_mon = threading.Thread(target=_monitor_active_signals_loop, daemon=True)
    t_mon.start()

    # Start Telegram command polling thread ONLY when explicitly enabled.
    # Default OFF: getUpdates is a single-consumer API — running a second
    # poller against the same bot token (e.g. alongside the dashboard or a
    # sibling bot process) yields HTTP 409 conflict errors and steals
    # commands. Scheduled signals below are unaffected and always run.
    if os.environ.get("TELEGRAM_COMMAND_POLLER") == "1":
        t_poll = threading.Thread(target=_telegram_command_poller_loop, daemon=True)
        t_poll.start()
        log.info("[SignalService] Telegram command poller ENABLED (TELEGRAM_COMMAND_POLLER=1)")
    else:
        log.info("[SignalService] Telegram command poller disabled (set TELEGRAM_COMMAND_POLLER=1 to enable /trade etc.)")

    for t_slot in SIGNAL_TIMES_UTC:
        schedule.every().day.at(t_slot).do(_scheduled, slot=t_slot)
        log.info(f"[SignalService] Scheduled daily run at {t_slot} UTC")

    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()
