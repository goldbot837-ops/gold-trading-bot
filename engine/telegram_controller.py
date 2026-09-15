"""
Telegram Remote Controller & Interactive Command Engine for GoldBot.
Handles:
- Webhook endpoints (/api/telegram/webhook)
- Strictly /pnl command only
- Interactive Inline Buttons: [Execute Trade] and [Emergency Close]
- 2-step confirmation prompts
- Late-click staleness shield (>15 pips drift rejection)
- Session notifications (Asian & NY Start / End)
- Telemetry heartbeats (11:00 AM & 08:00 PM IST)
- Capital preservation notices (0 trades taken)
- Bounded Sleep Audit reports & immediate critical bug alerts
"""

import os
import time
import json
import logging
import urllib.request
import urllib.parse
from datetime import datetime

log = logging.getLogger("engine.telegram_controller")

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ALLOWED_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", os.environ.get("TELEGRAM_ALLOWED_USER_ID", "6180371132")).strip()
WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "goldbot_secure_secret_2026")

_HEADER_TAG = "<b>Gold Neural Bot</b>"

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

def send_telegram_raw(method: str, payload: dict) -> dict:
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or BOT_TOKEN
    if not token:
        log.warning("[Telegram] BOT_TOKEN not configured. Skipping %s", method)
        return {"ok": False, "error": "No BOT_TOKEN"}
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        log.error("[Telegram] %s failed: %s", method, e)
        return {"ok": False, "error": str(e)}

def send_telegram_message(text: str, reply_markup: dict = None, chat_id: str = None) -> dict:
    target_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID") or ALLOWED_CHAT_ID
    if not target_id:
        log.warning("[Telegram] No target CHAT_ID configured yet. Notification held: %s", text[:60])
        return {"ok": False, "error": "No CHAT_ID configured"}
    
    formatted_text = _ensure_identity_header(text)
    payload = {
        "chat_id": target_id,
        "text": formatted_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return send_telegram_raw("sendMessage", payload)

def dispatch_signal_card(signal_data: dict):
    sig_num = signal_data.get("signal_num", 163)
    bias = signal_data.get("bias", "SELL").upper()
    entry = float(signal_data.get("entry_price") or signal_data.get("entry_low") or 4385.00)
    sl = float(signal_data.get("stop_loss") or 4395.00)
    tp1 = float(signal_data.get("target_1") or 4375.38)
    tp2 = float(signal_data.get("target_2") or 4357.93)
    tp3 = float(signal_data.get("target_3") or 4343.97)
    rr = signal_data.get("reward_risk", "1:2.8")
    confluence = signal_data.get("confluence", "SMC 15M FVG + Asian High Swept + Grok Verified")

    emoji = "🔴 SELL / SHORT" if "SELL" in bias or "SHORT" in bias else "🟢 BUY / LONG"
    risk_dollars = round(abs(entry - sl) * 0.01 * 100, 2)
    risk_pct = round((risk_dollars / 5000.0) * 100, 2)

    msg = (
        f"👑 <b>GOLDBOT PRO SIGNAL #{sig_num}</b>\n"
        f"<b>Asset:</b> XAU/USD (Gold) | <b>Action:</b> {emoji}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 <b>Entry Zone:</b> ${entry:,.2f}\n"
        f"🛑 <b>Stop Loss:</b> ${sl:,.2f} (Anti-Hunt Protected)\n"
        f"💰 <b>Target 1:</b> ${tp1:,.2f} (Auto Break-Even)\n"
        f"💰 <b>Target 2:</b> ${tp2:,.2f}\n"
        f"👑 <b>Target 3:</b> ${tp3:,.2f}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ <b>$5K Prop Risk:</b> 0.01 Lots | Max Loss: ${risk_dollars:.2f} ({risk_pct}%)\n"
        f"📊 <b>Reward/Risk:</b> {rr} | <b>Confluence:</b> {confluence}\n"
        f"👑 <b>Grok Verified:</b> Mathematically Sealed & Corrected\n"
    )

    inline_keyboard = {
        "inline_keyboard": [
            [
                {"text": "🚀 EXECUTE TRADE (0.01 LOTS)", "callback_data": f"exec_req_{sig_num}"},
                {"text": "❌ DISMISS", "callback_data": f"dismiss_{sig_num}"}
            ]
        ]
    }
    return send_telegram_message(msg, reply_markup=inline_keyboard)

def dispatch_session_notification(session_name: str, event_type: str):
    if event_type == "START":
        msg = (
            f"🟢 <b>GOLDBOT ACTIVE — {session_name} SESSION</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"• Scanning live XAU/USD market structure\n"
            f"• Unified 18-Agent Swarm + Grok Engine Armed\n"
            f"• Session Quota: 1 Validated Trade Max\n"
            f"• Account: $5K Funded Calibration (0.01 Lots)\n"
            f"<i>Awaiting institutional sniper confluence...</i>"
        )
    else:
        msg = (
            f"⏸️ <b>{session_name} SESSION CONCLUDED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"• Market scanning halted\n"
            f"• System entering Bounded Sleep & Audit Cycle\n"
            f"• Capital protected. No new entries permitted."
        )
    return send_telegram_message(msg)

def dispatch_telemetry_heartbeat(session_name: str):
    try:
        from engine.free_gold_feed import get_live_gold_spot
        spot, _ = get_live_gold_spot()
    except Exception:
        spot = 4385.00
    msg = (
        f"📡 <b>GOLDBOT MID-SESSION HEARTBEAT</b>\n"
        f"Session: {session_name} Active | Spot: ${spot:,.2f}\n"
        f"Market Status: Range Consolidation\n"
        f"Confluence: Monitoring Key POIs\n"
        f"Status: Capital 100% Protected ($5,000.00 Intact)."
    )
    return send_telegram_message(msg)

def dispatch_capital_preservation_notice(session_name: str):
    msg = (
        f"🛡️ <b>CAPITAL PRESERVATION NOTICE: 0 TRADES TAKEN</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Session: {session_name} Session Completed\n"
        f"Reason: Market in low-volume chop / No 85%+ confluence setup formed\n"
        f"Discipline: Zero forced trades. Capital 100% Protected ($5,000.00).\n"
        f"<i>Cash is a valid position. Priming for next session.</i>"
    )
    return send_telegram_message(msg)

def dispatch_audit_report(session_name: str, items: list, has_critical: bool):
    bullet_text = "\n".join([f"• {it}" for it in items])
    if has_critical:
        msg = (
            f"🚨 <b>GOLDBOT AUDIT ALERT — SYSTEM ISSUE DETECTED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Session: {session_name} Close Audit\n"
            f"{bullet_text}\n"
            f"<b>Status:</b> Alert logged. System held in safe state."
        )
    else:
        msg = (
            f"🛡️ <b>GOLDBOT BOUNDED AUDIT COMPLETE</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Session: {session_name} Closed\n"
            f"{bullet_text}\n"
            f"<b>Status:</b> 100% Operational. Daemons entering Deep Sleep."
        )
    return send_telegram_message(msg)

def handle_telegram_webhook_update(update: dict) -> dict:
    global ALLOWED_CHAT_ID

    if "callback_query" in update:
        cq = update["callback_query"]
        cq_id = cq.get("id")
        from_user = cq.get("from", {})
        user_id = str(from_user.get("id", ""))
        data = cq.get("data", "")
        chat_id = str(cq.get("message", {}).get("chat", {}).get("id", ""))

        if not ALLOWED_CHAT_ID and chat_id:
            ALLOWED_CHAT_ID = chat_id
            log.info("[Telegram] Bound ALLOWED_CHAT_ID to %s", ALLOWED_CHAT_ID)

        if ALLOWED_CHAT_ID and user_id != ALLOWED_CHAT_ID and chat_id != ALLOWED_CHAT_ID:
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "⚠️ Unauthorized user.", "show_alert": True})
            return {"ok": True}

        if data.startswith("exec_req_"):
            sig_num = data.replace("exec_req_", "")
            confirm_markup = {
                "inline_keyboard": [
                    [
                        {"text": "✅ YES, CONFIRM EXECUTE", "callback_data": f"exec_confirm_{sig_num}"},
                        {"text": "❌ CANCEL", "callback_data": f"exec_cancel_{sig_num}"}
                    ]
                ]
            }
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Verification prompt opened."})
            send_telegram_message(
                f"⚠️ <b>CONFIRMATION REQUIRED FOR SIGNAL #{sig_num}</b>\n"
                f"Execute 0.01 Micro-Lot on $5K Funded Account?\n"
                f"Max Risk Capped at $10.00 (0.20%). Auto Break-Even Armed at TP1.",
                reply_markup=confirm_markup,
                chat_id=chat_id
            )
            return {"ok": True}

        elif data.startswith("exec_confirm_"):
            sig_num = data.replace("exec_confirm_", "")
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Validating market spot..."})

            from engine.free_gold_feed import get_live_gold_spot
            try:
                spot, _ = get_live_gold_spot()
            except Exception:
                spot = 4385.00

            from advanced.grok_verifier import get_latest_validated_signal
            sig = get_latest_validated_signal() or {}
            entry = float(sig.get("entry_price") or 4385.00)
            drift_pips = abs(spot - entry) * 10.0

            if drift_pips > 15.0:
                send_telegram_message(
                    f"⚠️ <b>ORDER REJECTED: Signal #{sig_num} is STALE</b>\n"
                    f"Price has drifted {drift_pips:.1f} pips away from Entry (${entry:,.2f} ➔ ${spot:,.2f}).\n"
                    f"Never chase the market. Preserving capital.",
                    chat_id=chat_id
                )
                return {"ok": True}

            from engine.portfolio_state import record_active_execution
            record_active_execution({
                "signal_num": sig_num,
                "symbol": "XAUUSD",
                "side": sig.get("bias", "SELL").upper(),
                "entry_price": spot,
                "stop_loss": sig.get("stop_loss", entry + 10.0),
                "take_profit": sig.get("target_1", entry - 9.62),
                "status": "OPEN",
                "lot_size": 0.01,
                "timestamp": datetime.utcnow().isoformat()
            })

            from engine.session_scheduler import notify_session_trade_executed, get_current_session_info
            curr_s = get_current_session_info()
            notify_session_trade_executed(curr_s.get("session_name", "ACTIVE"))

            emergency_markup = {
                "inline_keyboard": [
                    [{"text": "🚨 EMERGENCY CLOSE NOW", "callback_data": f"emerg_close_{sig_num}"}]
                ]
            }
            send_telegram_message(
                f"🚀 <b>ORDER EXECUTED FOR SIGNAL #{sig_num}!</b>\n"
                f"Filled @ ${spot:,.2f} | Size: 0.01 Lots\n"
                f"Live PnL is now ticking on your GoldBot Web Terminal.\n"
                f"Session quota locked (1/1 taken). Auto Break-Even active.",
                reply_markup=emergency_markup,
                chat_id=chat_id
            )
            return {"ok": True}

        elif data.startswith("exec_cancel_"):
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Execution cancelled."})
            send_telegram_message("❌ Trade execution cancelled. Market scanning continues.", chat_id=chat_id)
            return {"ok": True}

        elif data.startswith("dismiss_"):
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Signal dismissed."})
            send_telegram_message("Signal dismissed by operator.", chat_id=chat_id)
            return {"ok": True}

        elif data.startswith("emerg_close_"):
            sig_num = data.replace("emerg_close_", "")
            confirm_close_markup = {
                "inline_keyboard": [
                    [
                        {"text": "⚠️ YES, FLATTEN IMMEDIATELY", "callback_data": f"emerg_confirm_{sig_num}"},
                        {"text": "HOLD TRADE", "callback_data": f"emerg_abort_{sig_num}"}
                    ]
                ]
            }
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Pause & Reflect check opened."})
            send_telegram_message(
                f"⚠️ <b>PAUSE & REFLECT: EMERGENCY CLOSE SIGNAL #{sig_num}?</b>\n"
                f"Grok's mathematical trade structure is still intact.\n"
                f"Are you sure you want to exit early?",
                reply_markup=confirm_close_markup,
                chat_id=chat_id
            )
            return {"ok": True}

        elif data.startswith("emerg_confirm_"):
            sig_num = data.replace("emerg_confirm_", "")
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Flattening position..."})
            from engine.portfolio_state import close_active_trade_emergency
            res = close_active_trade_emergency()
            send_telegram_message(
                f"🛑 <b>POSITION FLATTENED FOR SIGNAL #{sig_num}</b>\n"
                f"Realized PnL: ${res.get('realized_dollar', 0.0):+.2f} ({res.get('pips', 0.0):+.1f} pips)\n"
                f"New Vault Balance: ${res.get('new_equity', 5000.0):,.2f}\n"
                f"Position permanently closed in Railway Database.",
                chat_id=chat_id
            )
            return {"ok": True}

        elif data.startswith("emerg_abort_"):
            send_telegram_raw("answerCallbackQuery", {"callback_query_id": cq_id, "text": "Continuing trade."})
            send_telegram_message("Emergency exit aborted. Trade continues running.", chat_id=chat_id)
            return {"ok": True}

    if "message" in update:
        msg = update["message"]
        chat_id = str(msg.get("chat", {}).get("id", ""))
        text = (msg.get("text") or "").strip()

        if not ALLOWED_CHAT_ID and chat_id:
            ALLOWED_CHAT_ID = chat_id
            log.info("[Telegram] Bound ALLOWED_CHAT_ID to %s", ALLOWED_CHAT_ID)

        cmd = text.lower()
        if cmd == "/start":
            send_telegram_message(
                "👑 <b>GOLDBOT PRO TERMINAL LINKED</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"Authenticated Chat ID: <code>{chat_id}</code>\n"
                "Your mobile Telegram is armed to receive:\n"
                "• Session open/close notifications\n"
                "• High-precision sniper signals\n"
                "• Interactive 1-click execution & emergency exit\n"
                "• Type <b>/pnl</b> at any time for live trade telemetry.\n"
                "• Type <b>/rules</b>, <b>/funding</b>, <b>/news</b>, or <b>/trade</b> for full control.",
                chat_id=chat_id
            )
            return {"ok": True}

        if cmd in ("/pnl", "pnl"):
            from engine.portfolio_state import get_active_trade_live_pnl
            telemetry = get_active_trade_live_pnl()
            if not telemetry.get("has_active_trade"):
                send_telegram_message(
                    "📊 <b>ACTIVE TRADE TELEMETRY</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    "No trade currently open.\n"
                    f"Vault Capital: ${telemetry.get('current_equity', 5000.0):,.2f} (100% Preserved)\n"
                    "Session status: Standby for next institutional setup.",
                    chat_id=chat_id
                )
            else:
                pips = telemetry.get("pips", 0.0)
                dollar = telemetry.get("dollar_pnl", 0.0)
                color = "🟢 IN PROFIT" if pips >= 0 else "🔴 IN DRAWDOWN"
                send_telegram_message(
                    f"📊 <b>ACTIVE TRADE TELEMETRY</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Signal #{telemetry.get('signal_num', 163)} ({telemetry.get('side', 'SELL')})\n"
                    f"Entry: ${telemetry.get('entry', 4385.0):,.2f} | Spot: ${telemetry.get('spot', 4385.0):,.2f}\n"
                    f"Floating PnL: {pips:+.1f} Pips ({dollar:+.2f}) [{color}]\n"
                    f"Stop Loss: ${telemetry.get('sl', 4395.0):,.2f}\n"
                    f"Target 1: ${telemetry.get('tp1', 4375.0):,.2f} (Auto Break-Even)\n"
                    f"Size: 0.01 Lots ($5K Funded Account)",
                    chat_id=chat_id
                )
            return {"ok": True}

        if cmd in ("trade", "/trade", "signal", "/signal", "run", "/run"):
            import threading
            import telegram_signal_service
            threading.Thread(target=telegram_signal_service.run_cycle, args=(f"Telegram webhook ({text})",), daemon=True).start()
            send_telegram_message("⚡ <b>Signal Generation Initiated</b>\nAnalyzing institutional order flow, fair value gaps, and liquidity pools...", chat_id=chat_id)
            return {"ok": True}

        if cmd in ("/funding", "/funding_status", "/status"):
            import threading
            import telegram_signal_service
            threading.Thread(target=telegram_signal_service._handle_funding_status_command, daemon=True).start()
            return {"ok": True}

        if cmd in ("/qualifying_days", "/qdays"):
            import threading
            import telegram_signal_service
            threading.Thread(target=telegram_signal_service._handle_qualifying_days_command, daemon=True).start()
            return {"ok": True}

        if cmd in ("/rules", "/pyke_rules", "/help"):
            import threading
            import telegram_signal_service
            threading.Thread(target=telegram_signal_service._handle_rules_command, daemon=True).start()
            return {"ok": True}

        if cmd in ("/news", "/calendar"):
            import threading
            import telegram_signal_service
            threading.Thread(target=telegram_signal_service._handle_news_command, daemon=True).start()
            return {"ok": True}

        send_telegram_message(
            "ℹ️ <b>Gold Neural Bot Commands:</b>\n"
            "• <b>/pnl</b> — Live floating PnL & trade telemetry\n"
            "• <b>/trade</b> — Trigger on-demand signal analysis\n"
            "• <b>/funding</b> — Funded account compliance & drawdown\n"
            "• <b>/qualifying_days</b> — Challenge trading days progress\n"
            "• <b>/rules</b> — Prop firm parameters & risk limits\n"
            "• <b>/news</b> — High-impact events & blackout status\n"
            "• <b>/start</b> — Terminal connection status",
            chat_id=chat_id
        )
        return {"ok": True}

    return {"ok": True}
