"""
Notifier for Gold Bot.
Sends email and/or Telegram messages when a trade opens or closes.
"""
import smtplib
import os
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

# All credentials come from the environment only — this file used to have
# a real Gmail app password committed in plain text, which is a genuine
# credential leak once pushed to a public/shared repo. If EMAIL_* isn't
# set, email notifications are just skipped (logged once) rather than
# failing loudly on every cycle.
SENDER_EMAIL   = os.environ.get("EMAIL_SENDER", "")
SENDER_PASS    = os.environ.get("EMAIL_PASSWORD", "")
RECEIVER_EMAIL = os.environ.get("EMAIL_RECEIVER", "")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")

_warned_email = False
_warned_telegram = False


def send_email(subject: str, body: str):
    global _warned_email
    if not (SENDER_EMAIL and SENDER_PASS and RECEIVER_EMAIL):
        if not _warned_email:
            print("[Notifier] Email not configured — set EMAIL_SENDER/EMAIL_PASSWORD/EMAIL_RECEIVER to enable it")
            _warned_email = True
        return
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"]    = SENDER_EMAIL
        msg["To"]      = RECEIVER_EMAIL

        html = f"""
        <html><body style="font-family:monospace;background:#0d0d0d;color:#fff;padding:20px">
        <div style="max-width:500px;margin:auto;background:#111;border-radius:12px;padding:24px;border:1px solid #222">
          <div style="color:#f5c518;font-size:18px;font-weight:700;margin-bottom:16px">⚡ Gold Bot Alert</div>
          <pre style="color:#fff;font-size:14px;line-height:1.6">{body}</pre>
          <div style="color:#444;font-size:11px;margin-top:16px">Sent at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
        </div>
        </body></html>
        """
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(html, "html"))

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(SENDER_EMAIL, SENDER_PASS)
            server.sendmail(SENDER_EMAIL, RECEIVER_EMAIL, msg.as_string())
        print(f"[Notifier] Email sent: {subject}")
    except Exception as e:
        print(f"[Notifier] Email failed: {e}")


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
    """Sends a plain-text message via a Telegram bot — near-instant mobile
    push notification, no email client needed. Set TELEGRAM_BOT_TOKEN (from
    @BotFather) and TELEGRAM_CHAT_ID (your own chat id, from @userinfobot or
    the bot's getUpdates response) to enable."""
    global _warned_telegram
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "6180371132")
    if not (token and chat_id):
        if not _warned_telegram:
            print("[Notifier] Telegram not configured — set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID to enable it")
            _warned_telegram = True
        return
    formatted_text = _ensure_identity_header(text)
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        resp = requests.post(url, json={"chat_id": chat_id, "text": formatted_text, "parse_mode": "HTML"}, timeout=10)
        if resp.status_code != 200:
            print(f"[Notifier] Telegram failed: {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[Notifier] Telegram error: {e}")


def notify_trade_opened(side: str, price: float, sl: float, tp: float, qty: float, strategy: str):
    emoji  = "🟢" if side == "LONG" else "🔴"
    subject = f"{emoji} Gold Bot — {side} trade opened at ${price:,.2f}"
    body = f"""
{emoji} TRADE OPENED
─────────────────────
Strategy  : {strategy}
Side      : {side}
Entry     : ${price:,.2f}
Lot Size  : {qty:.4f}
Stop Loss : ${sl:,.2f}
Take Profit: ${tp:,.2f}
─────────────────────
Gold Bot is managing this trade automatically.
"""
    send_email(subject, body)
    send_telegram(
        f"{emoji} <b>TRADE OPENED</b>\n"
        f"Strategy: {strategy}\nSide: {side}\nEntry: ${price:,.2f}\nLot: {qty:.4f}\n"
        f"SL: ${sl:,.2f}  |  TP: ${tp:,.2f}"
    )


def notify_trade_closed(side: str, open_price: float, close_price: float, pnl: float, reason: str, strategy: str):
    profit  = pnl >= 0
    emoji   = "✅" if profit else "❌"
    result  = "PROFIT" if profit else "LOSS"
    subject = f"{emoji} Gold Bot — Trade closed | {'+' if profit else ''}{pnl:.2f} USD"
    body = f"""
{emoji} TRADE CLOSED — {result}
─────────────────────
Strategy   : {strategy}
Side       : {side}
Entry      : ${open_price:,.2f}
Exit       : ${close_price:,.2f}
P&L        : {'+' if profit else ''}{pnl:.2f} USD
Close Reason: {reason}
─────────────────────
{"Great trade! Keep it up." if profit else "Don't worry — the bot learns from every trade."}
"""
    send_email(subject, body)
    send_telegram(
        f"{emoji} <b>TRADE CLOSED — {result}</b>\n"
        f"Strategy: {strategy}\nSide: {side}\nEntry: ${open_price:,.2f}\nExit: ${close_price:,.2f}\n"
        f"P&amp;L: {'+' if profit else ''}{pnl:.2f} USD\nReason: {reason}"
    )
