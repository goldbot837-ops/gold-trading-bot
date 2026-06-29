"""
Email notifier for Gold Bot.
Sends email when trade opens or closes.
"""
import smtplib
import os
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

SENDER_EMAIL   = "goldbot837@gmail.com"
SENDER_PASS    = "mp43A0R_sy!-ovo-"
RECEIVER_EMAIL = "lokanayakuduaparichitudu@gmail.com"


def send_email(subject: str, body: str):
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
