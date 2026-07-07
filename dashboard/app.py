import sys, os, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, redirect, render_template_string, jsonify, request, session, Response
from shared_state import feed, broker

DASHBOARD_HTML = open(os.path.join(os.path.dirname(__file__), "templates", "index.html")).read()

from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from dataclasses import asdict
from datetime import datetime

app = Flask(__name__)
app.secret_key = os.environ.get("DASHBOARD_SECRET", "xauusd-gold-2026")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "dreamproject")

gold_price   = 0.0
gold_live    = False
last_updated = "loading..."
equity_history = [10000.0]

def safe_load_memory(key, default):
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key=%s", (key,))
        row = cur.fetchone()
        cur.close(); conn.close()
        return row[0] if row and row[0] else default
    except Exception as e:
        print(f"[Dashboard] safe_load_memory error: {e}")
        return default

def safe_get_episodes():
    try:
        from database import get_episodes
        return get_episodes()
    except Exception:
        return []

def safe_cb_status():
    try:
        from circuit_breaker import CircuitBreaker
        return CircuitBreaker().get_status()
    except Exception:
        return {"daily_loss_pct":0,"weekly_loss_pct":0,"paused_until":None,
                "triggered_today":False,"triggered_week":False,
                "max_daily_pct":1.5,"max_weekly_pct":4.0,"max_hourly_move":1.5}

def update_prices():
    global gold_price, gold_live, last_updated, equity_history
    while True:
        try:
            tick         = feed.get_price("GOLD")
            gold_price   = tick["price"]
            gold_live    = tick["is_live"]
            last_updated = datetime.now().strftime("%H:%M:%S")
            s = broker.status_report()
            equity_history.append(round(s["portfolio_value"], 2))
            if len(equity_history) > 200:
                equity_history = equity_history[-200:]
        except Exception as e:
            print(f"Update error: {e}")
        time.sleep(15)

threading.Thread(target=update_prices, daemon=True).start()

DASHBOARD_HTML = '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="UTF-8">\n<meta name="viewport" content="width=device-width,initial-scale=1">\n<title>GoldBot v3.0 · Neural Trading Terminal</title>\n<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700;900&family=Inter:wght@300;400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">\n<style>\n*{margin:0;padding:0;box-sizing:border-box}\n:root{\n--bg:#020914;--bg2:#050d1a;--bg3:#071223;\n--cyan:#00d4ff;--cyan2:#00a8cc;--cdim:#00d4ff18;\n--gold:#ffd700;--gdim:#ffd70018;\n--red:#ff2d55;--rdim:#ff2d5518;\n--green:#00ff88;--grdim:#00ff8818;\n--purple:#b44dff;--pdim:#b44dff18;\n--text:#e8f4fd;--text2:#7a9bb5;--text3:#3d5a72;\n--border:#0d2a3e;--border2:#1a3f5c;\n}\nhtml,body{height:100%;overflow:hidden;background:var(--bg);color:var(--text);font-family:"Inter",sans-serif}\n.scanline{position:fixed;top:0;left:0;right:0;height:1px;background:linear-gradient(90deg,transparent 0%,var(--cyan) 50%,transparent 100%);animation:scanmove 6s linear infinite;z-index:999;opacity:0.4;pointer-events:none}\n@keyframes scanmove{0%{top:0;opacity:0.4}100%{top:100vh;opacity:0}\n.hdr{display:flex;align-items:center;justify-content:space-between;padding:8px 16px;background:var(--bg2);border-bottom:1px solid var(--border2);height:48px;flex-shrink:0}\n.logo{font-family:"Orbitron",monospace;font-size:16px;font-weight:900;color:var(--cyan);letter-spacing:3px}\n.logo em{color:var(--gold);font-style:normal}\n.hdrstats{display:flex;gap:20px;align-items:center}\n.hs{text-align:right}\n.hs-l{font-size:8px;color:var(--text3);letter-spacing:2px;text-transform:uppercase}\n.hs-v{font-family:"Orbitron",monospace;font-size:12px;font-weight:700}\n.live{display:flex;align-items:center;gap:6px;font-size:9px;color:var(--green);letter-spacing:1px}\n.dot{width:6px;height:6px;background:var(--green);border-radius:50%;animation:blink 1.5s infinite}\n@keyframes blink{0%,100%{opacity:1}50%{opacity:0.3}\n.wrap{display:flex;height:calc(100vh - 48px)}\n.side{width:56px;background:var(--bg2);border-right:1px solid var(--border2);display:flex;flex-direction:column;align-items:center;padding:8px 0;gap:2px;flex-shrink:0;overflow-y:auto}\n.ni{width:40px;height:40px;border-radius:6px;display:flex;flex-direction:column;align-items:center;justify-content:center;cursor:pointer;border:1px solid transparent;transition:all 0.15s;gap:2px}\n.ni:hover{background:var(--cdim);border-color:var(--border2)}\n.ni.on{background:var(--cdim);border-color:var(--cyan)}\n.ni i{font-size:18px;color:var(--text2)}\n.ni.on i{color:var(--cyan)}\n.ni span{font-size:7px;color:var(--text2);letter-spacing:1px;text-transform:uppercase;font-weight:500}\n.ni.on span{color:var(--cyan)}\n.ndiv{width:28px;height:1px;background:var(--border);margin:4px 0}\n.main{flex:1;overflow:hidden;position:relative;display:flex;flex-direction:column}\n.pnl{display:none;flex:1;overflow-y:auto;padding:12px;scrollbar-width:thin;scrollbar-color:var(--border2) transparent}\n.pnl.on{display:flex;flex-direction:column}\n.pnl::-webkit-scrollbar{width:4px}\n.pnl::-webkit-scrollbar-track{background:transparent}\n.pnl::-webkit-scrollbar-thumb{background:var(--border2);border-radius:2px}\n.stitle{font-family:"Orbitron",monospace;font-size:10px;color:var(--cyan);letter-spacing:3px;margin-bottom:10px;display:flex;align-items:center;gap:8px}\n.stitle::after{content:"";flex:1;height:1px;background:linear-gradient(90deg,var(--border2),transparent)}\n.g2{display:grid;grid-template-columns:1fr 1fr;gap:10px}\n.g3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px}\n.g4{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}\n.g5{display:grid;grid-template-columns:repeat(5,1fr);gap:8px}\n.card{background:var(--bg2);border:1px solid var(--border2);border-radius:8px;padding:12px}\n.ct{font-size:9px;color:var(--text2);letter-spacing:2px;text-transform:uppercase;margin-bottom:6px;display:flex;align-items:center;gap:5px;font-weight:500}\n.ct::before{content:"";width:2px;height:8px;background:var(--cyan);border-radius:1px}\n.mv{font-family:"Orbitron",monospace;font-size:18px;font-weight:700;letter-spacing:1px}\n.ms{font-size:9px;color:var(--text2);margin-top:2px}\n.pos{color:#00ff88}.neg{color:#ff2d55}.neu{color:#00d4ff}.gld{color:#ffd700}.pur{color:#b44dff}\n.tbl{width:100%;border-collapse:collapse;font-size:10px}\n.tbl th{font-size:8px;color:var(--text3);letter-spacing:1px;text-transform:uppercase;padding:5px 6px;border-bottom:1px solid var(--border);text-align:left}\n.tbl td{padding:6px 6px;border-bottom:1px solid var(--border);color:var(--text2)}\n.tbl tr:hover td{background:var(--cdim)}\n.bdg{display:inline-block;padding:1px 6px;border-radius:3px;font-size:8px;font-weight:600;letter-spacing:1px}\n.bg{background:var(--grdim);color:var(--green);border:1px solid var(--green)}\n.br{background:var(--rdim);color:var(--red);border:1px solid var(--red)}\n.bc{background:var(--cdim);color:var(--cyan);border:1px solid var(--cyan)}\n.bo{background:var(--gdim);color:var(--gold);border:1px solid var(--gold)}\n.bp{background:var(--pdim);color:var(--purple);border:1px solid var(--purple)}\n.agrid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}\n.acard{background:var(--bg3);border:1px solid var(--border);border-radius:6px;padding:8px;position:relative;overflow:hidden}\n.acard::before{content:"";position:absolute;top:0;left:0;right:0;height:1px;background:var(--cyan);opacity:0.3}\n.acard.lit::before{opacity:1}\n.an{font-size:9px;font-weight:600;color:var(--cyan);letter-spacing:1px;margin-bottom:2px}\n.ar{font-size:8px;color:var(--text3);margin-bottom:5px}\n.ast{display:flex;justify-content:space-between;font-size:8px;margin-bottom:1px}\n.ast span:first-child{color:var(--text3)}\n.ast span:last-child{font-family:"JetBrains Mono",monospace}\n.sitem{display:flex;align-items:center;justify-content:space-between;padding:5px 8px;border-radius:4px;border:1px solid var(--border);background:var(--bg3);margin-bottom:3px;font-size:9px}\n.ni2{padding:5px 6px;border-radius:4px;border-bottom:2px solid transparent;cursor:pointer;font-size:9px;color:var(--text3);transition:all 0.15s;background:transparent;font-family:"Inter",sans-serif;letter-spacing:1px}\n.ni2:hover{color:var(--text)}\n.ni2.on{color:var(--cyan);border-bottom-color:var(--cyan)}\n.tabs{display:flex;gap:2px;margin-bottom:10px;border-bottom:1px solid var(--border)}\n.pb{height:3px;background:var(--border);border-radius:2px;overflow:hidden;margin-top:4px}\n.pf{height:100%;border-radius:2px;background:var(--cyan)}\n.ring{width:56px;height:56px;position:relative;display:flex;align-items:center;justify-content:center;flex-shrink:0}\n.ring svg{position:absolute;top:0;left:0;transform:rotate(-90deg)}\n.rv{font-family:"Orbitron",monospace;font-size:13px;font-weight:700;color:var(--gold)}\n.lesson{background:var(--bg3);border-left:2px solid var(--cyan);padding:8px 10px;border-radius:0 6px 6px 0;margin-bottom:6px}\n.lt{font-size:8px;color:var(--text3);letter-spacing:1px;margin-bottom:2px}\n.lx{font-size:9px;color:var(--text2);line-height:1.5}\n.cbtn{background:transparent;border:1px solid var(--border2);color:var(--text);padding:6px 14px;border-radius:5px;cursor:pointer;font-size:10px;font-family:"Inter",sans-serif;transition:all 0.15s;letter-spacing:1px}\n.cbtn:hover{background:var(--cdim);border-color:var(--cyan);color:var(--cyan)}\n.cbtn.rd{border-color:var(--red)}.cbtn.rd:hover{background:var(--rdim);color:var(--red)}\n.cbtn.gr{border-color:var(--green)}.cbtn.gr:hover{background:var(--grdim);color:var(--green)}\n.ifield{background:var(--bg3);border:1px solid var(--border2);color:var(--text);padding:6px 10px;border-radius:5px;font-size:10px;font-family:"Inter",sans-serif;width:100%;outline:none}\n.ifield:focus{border-color:var(--cyan)}\n.epcard{background:linear-gradient(135deg,var(--bg2),var(--bg3));border:1px solid var(--gold);border-radius:8px;padding:12px}\n.evocard{background:var(--bg3);border:1px solid var(--purple);border-radius:8px;padding:12px}\n.newsitem{padding:8px;border-left:2px solid var(--cyan);background:var(--bg3);border-radius:0 6px 6px 0;margin-bottom:6px}\n.chart-wrap{background:var(--bg2);border:1px solid var(--border2);border-radius:8px;height:calc(100vh - 140px);overflow:hidden}\n.chart-hdr{padding:10px 14px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center}\n.chart-title{font-family:"Orbitron",monospace;font-size:11px;color:var(--cyan);letter-spacing:2px}\n.mtf-row{display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border)}\n.mtf-tf{font-size:9px;color:var(--text3);width:40px;letter-spacing:1px}\n.mtf-bar{flex:1;height:4px;background:var(--border);border-radius:2px;overflow:hidden}\n.mtf-fill{height:100%;border-radius:2px}\n.psych-state{display:flex;align-items:center;gap:10px;padding:10px;border-radius:6px;border:1px solid var(--border2);background:var(--bg3)}\n</style>\n</head>\n<body>\n<div class="scanline"></div>\n\n<div class="hdr">\n  <div style="display:flex;align-items:center;gap:14px">\n    <div class="logo">GOLD<em>BOT</em> <span style="font-size:9px;color:var(--text3);font-weight:400;font-family:Inter,sans-serif">v3.0 · NEURAL TRADING TERMINAL</span></div>\n    <div class="live"><span class="dot"></span>LIVE · PAPER TRADING</div>\n  </div>\n  <div class="hdrstats">\n    <div class="hs"><div class="hs-l">Portfolio</div><div class="hs-v neu" id="h-port">$---.--</div></div>\n    <div class="hs"><div class="hs-l">Today P&L</div><div class="hs-v" id="h-pnl">$---.--</div></div>\n    <div class="hs"><div class="hs-l">XAUUSD</div><div class="hs-v pos" id="h-price">$----.--</div></div>\n    <div class="hs"><div class="hs-l">Regime</div><div class="hs-v gld" id="h-regime">---</div></div>\n    <div class="hs"><div class="hs-l">Win Rate</div><div class="hs-v" id="h-wr">--.--%</div></div>\n    <div class="hs"><div class="hs-l">UTC</div><div class="hs-v neu" id="h-time">--:--:--</div></div>\n  </div>\n</div>\n\n<div class="wrap">\n  <div class="side">\n    <div class="ni on" onclick="sp(\'dash\',this)" title="Overview">\n      <i class="ti ti-dashboard"></i><span>DASH</span>\n    </div>\n    <div class="ni" onclick="sp(\'chart\',this)" title="Chart">\n      <i class="ti ti-chart-candlestick"></i><span>CHART</span>\n    </div>\n    <div class="ni" onclick="sp(\'agents\',this)" title="Agents">\n      <i class="ti ti-robot"></i><span>AGNTS</span>\n    </div>\n    <div class="ni" onclick="sp(\'strat\',this)" title="Strategies">\n      <i class="ti ti-chess-knight"></i><span>STRAT</span>\n    </div>\n    <div class="ni" onclick="sp(\'market\',this)" title="Market">\n      <i class="ti ti-activity"></i><span>MKT</span>\n    </div>\n    <div class="ni" onclick="sp(\'news\',this)" title="News">\n      <i class="ti ti-news"></i><span>NEWS</span>\n    </div>\n    <div class="ni" onclick="sp(\'brain\',this)" title="Analysis">\n      <i class="ti ti-brain"></i><span>BRAIN</span>\n    </div>\n    <div class="ndiv"></div>\n    <div class="ni" onclick="sp(\'ctrl\',this)" title="Control">\n      <i class="ti ti-settings"></i><span>CTRL</span>\n    </div>\n    <div class="ni" onclick="sp(\'log\',this)" title="History">\n      <i class="ti ti-history"></i><span>LOG</span>\n    </div>\n  </div>\n\n  <div class="main">\n\n    <!-- DASH PANEL -->\n    <div class="pnl on" id="pnl-dash">\n      <div class="stitle">SYSTEM OVERVIEW</div>\n\n      <!-- Psychology State Banner -->\n      <div class="psych-state" id="psych-banner" style="margin-bottom:10px">\n        <div style="font-size:9px;color:var(--text3);letter-spacing:2px">PSYCHOLOGY STATE</div>\n        <div style="font-family:Orbitron,monospace;font-size:14px;font-weight:700;color:var(--gold)" id="psych-state-val">CONFIDENT</div>\n        <div style="font-size:9px;color:var(--text3)" id="psych-detail">Size: 1.0x · Min R:R: 1.5</div>\n        <div style="flex:1"></div>\n        <div id="ks-banner" style="font-size:9px"></div>\n      </div>\n\n      <div class="g4" style="margin-bottom:10px">\n        <div class="card">\n          <div class="ct">Portfolio</div>\n          <div class="mv neu" id="d-port">$---.--</div>\n          <div class="ms" id="d-port-start">Started $10,000.00</div>\n          <div class="pb" style="margin-top:6px"><div class="pf" id="d-port-bar" style="width:100%"></div></div>\n        </div>\n        <div class="card">\n          <div class="ct">Total P&L</div>\n          <div class="mv" id="d-pnl">$---.--</div>\n          <div class="ms" id="d-pnl-pct">--.--% all time</div>\n          <div style="margin-top:6px;font-size:8px;color:var(--text3)">Best: <span class="pos" id="d-best">--</span> · Worst: <span class="neg" id="d-worst">--</span></div>\n        </div>\n        <div class="card">\n          <div class="ct">Win Rate</div>\n          <div class="mv gld" id="d-wr">--.--%</div>\n          <div class="ms" id="d-wl">--W · --L · -- total</div>\n          <div class="pb" style="margin-top:6px"><div class="pf" id="d-wr-bar" style="width:0%;background:var(--gold)"></div></div>\n        </div>\n        <div class="card">\n          <div class="ct">Drawdown</div>\n          <div class="mv" id="d-dd" style="color:var(--red)">-.---%</div>\n          <div class="ms" id="d-peak">Peak: $---.--</div>\n          <div style="margin-top:6px;font-size:8px;color:var(--text3)">Daily: <span id="d-daily-loss" class="neg">--.--</span></div>\n        </div>\n      </div>\n\n      <!-- Episodes + Evolution -->\n      <div class="g2" style="margin-bottom:10px">\n        <div class="epcard">\n          <div class="ct" style="color:var(--gold)">Episode Progress</div>\n          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">\n            <div>\n              <div style="font-family:Orbitron,monospace;font-size:16px;color:var(--gold)" id="ep-label">Gen 1 · Episode 1</div>\n              <div style="font-size:9px;color:var(--text3);margin-top:2px" id="ep-goal">Goal: $15,000.00</div>\n            </div>\n            <div style="text-align:right">\n              <div style="font-size:9px;color:var(--text3)">Progress</div>\n              <div style="font-family:Orbitron,monospace;font-size:14px;color:var(--gold)" id="ep-pct">0.0%</div>\n            </div>\n          </div>\n          <div class="pb" style="height:6px;border-radius:3px"><div class="pf" id="ep-bar" style="width:0%;background:linear-gradient(90deg,var(--gold),var(--cyan))"></div></div>\n          <div style="display:flex;justify-content:space-between;font-size:8px;color:var(--text3);margin-top:4px">\n            <span id="ep-curr">$---.--</span><span id="ep-target">$---.--</span>\n          </div>\n        </div>\n        <div class="evocard">\n          <div class="ct" style="color:var(--purple)">Bot Evolution</div>\n          <div class="g3" style="gap:6px">\n            <div style="text-align:center">\n              <div style="font-size:8px;color:var(--text3)">Generation</div>\n              <div style="font-family:Orbitron,monospace;font-size:16px;color:var(--purple)" id="evo-gen">1</div>\n            </div>\n            <div style="text-align:center">\n              <div style="font-size:8px;color:var(--text3)">Auto SL%</div>\n              <div style="font-family:Orbitron,monospace;font-size:14px;color:var(--text)" id="evo-sl">3.0%</div>\n            </div>\n            <div style="text-align:center">\n              <div style="font-size:8px;color:var(--text3)">Auto TP%</div>\n              <div style="font-family:Orbitron,monospace;font-size:14px;color:var(--text)" id="evo-tp">6.2%</div>\n            </div>\n          </div>\n          <div style="margin-top:8px">\n            <div style="font-size:8px;color:var(--text3);margin-bottom:4px">Auto-adjusted position size</div>\n            <div style="font-family:Orbitron,monospace;font-size:13px;color:var(--purple)" id="evo-size">0.01 lot</div>\n          </div>\n        </div>\n      </div>\n\n      <!-- Open Position + Equity -->\n      <div class="g2" style="margin-bottom:10px">\n        <div class="card" id="pos-card">\n          <div class="ct">Open Position</div>\n          <div id="pos-none" style="font-size:10px;color:var(--text3)">No open positions</div>\n          <div id="pos-data" style="display:none">\n            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">\n              <div>\n                <div style="font-size:9px;color:var(--text3)" id="pos-meta">XAUUSD · -- lot</div>\n                <div style="font-family:Orbitron,monospace;font-size:14px;color:var(--gold)" id="pos-strat">---</div>\n              </div>\n              <div id="pos-side-badge"></div>\n            </div>\n            <div class="g2" style="gap:6px">\n              <div><div style="font-size:8px;color:var(--text3)">Entry</div><div style="font-family:JetBrains Mono,monospace;font-size:11px" id="pos-entry">---</div></div>\n              <div><div style="font-size:8px;color:var(--text3)">Current</div><div style="font-family:JetBrains Mono,monospace;font-size:11px" id="pos-cur">---</div></div>\n              <div><div style="font-size:8px;color:var(--text3)">Stop Loss</div><div style="font-family:JetBrains Mono,monospace;font-size:11px;color:var(--red)" id="pos-sl">---</div></div>\n              <div><div style="font-size:8px;color:var(--text3)">Take Profit</div><div style="font-family:JetBrains Mono,monospace;font-size:11px;color:var(--green)" id="pos-tp">---</div></div>\n            </div>\n            <div style="margin-top:6px">\n              <div style="display:flex;justify-content:space-between;font-size:8px;color:var(--text3);margin-bottom:2px">\n                <span>SL ↔ TP</span><span id="pos-pnl-live" class="pos">+$0.00</span>\n              </div>\n              <div class="pb"><div class="pf" id="pos-prog" style="width:0%;background:var(--gold)"></div></div>\n            </div>\n          </div>\n        </div>\n        <div class="card">\n          <div class="ct">Equity Curve</div>\n          <canvas id="eq-canvas" style="width:100%;height:100px"></canvas>\n        </div>\n      </div>\n\n      <!-- Strategy Performance + Protection -->\n      <div class="g2">\n        <div class="card">\n          <div class="ct">Strategy Performance</div>\n          <table class="tbl" id="strat-perf-tbl">\n            <tr><th>Strategy</th><th>Trades</th><th>Win%</th><th>P&L</th></tr>\n          </table>\n        </div>\n        <div class="card">\n          <div class="ct">Protection Systems</div>\n          <div style="display:flex;flex-direction:column;gap:5px" id="protection-list">\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Loading...</span></div>\n          </div>\n        </div>\n      </div>\n    </div>\n\n    <!-- CHART PANEL -->\n    <div class="pnl" id="pnl-chart">\n      <div class="stitle">LIVE MARKET TERMINAL · XAUUSD</div>\n      <div class="chart-wrap">\n        <div class="chart-hdr">\n          <div class="chart-title">XAUUSD · GOLD SPOT</div>\n          <div style="display:flex;gap:6px">\n            <span class="bdg bc">REAL PRICES</span>\n            <span class="bdg bg">LIVE</span>\n          </div>\n        </div>\n        <iframe src="https://s.tradingview.com/widgetembed/?frameElementId=tv&symbol=OANDA%3AXAUUSD&interval=5&hidesidetoolbar=0&hidetoptoolbar=0&symboledit=1&saveimage=1&toolbarbg=050d1a&theme=dark&style=1&timezone=exchange&withdateranges=1&hideideas=1&locale=en" style="width:100%;height:calc(100% - 42px);border:none" allowtransparency allowfullscreen></iframe>\n      </div>\n    </div>\n\n    <!-- AGENTS PANEL -->\n    <div class="pnl" id="pnl-agents">\n      <div class="stitle">NEURAL AGENT NETWORK</div>\n      <div class="tabs">\n        <button class="ni2 on" onclick="fa(\'all\',this)">ALL</button>\n        <button class="ni2" onclick="fa(\'core\',this)">CORE</button>\n        <button class="ni2" onclick="fa(\'market\',this)">MARKET</button>\n        <button class="ni2" onclick="fa(\'risk\',this)">RISK</button>\n      </div>\n      <div class="agrid" id="agrid"></div>\n      <div style="margin-top:12px">\n        <div class="stitle">SHARED KNOWLEDGE LAYER</div>\n        <div class="g2">\n          <div class="card">\n            <div class="ct">Best Sessions</div>\n            <div id="sk-best-sess" style="font-size:10px;color:var(--text3)">Accumulating data...</div>\n          </div>\n          <div class="card">\n            <div class="ct">Best Regimes</div>\n            <div id="sk-best-reg" style="font-size:10px;color:var(--text3)">Accumulating data...</div>\n          </div>\n          <div class="card">\n            <div class="ct">Avoid Sessions</div>\n            <div id="sk-bad-sess" style="font-size:10px;color:var(--text3)">None yet</div>\n          </div>\n          <div class="card">\n            <div class="ct">Avoid Regimes</div>\n            <div id="sk-bad-reg" style="font-size:10px;color:var(--text3)">None yet</div>\n          </div>\n        </div>\n      </div>\n      <div style="margin-top:12px">\n        <div class="stitle">MONITOR AGENT · SYSTEM HEALTH</div>\n        <div class="card" id="monitor-card">\n          <div style="font-size:10px;color:var(--text3)">Loading monitor report...</div>\n        </div>\n      </div>\n    </div>\n\n    <!-- STRAT PANEL -->\n    <div class="pnl" id="pnl-strat">\n      <div class="stitle">STRATEGY INTELLIGENCE</div>\n      <div class="g2">\n        <div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Strategy Selector · Last Decision</div>\n            <div id="selector-last" style="font-size:10px;color:var(--text3)">Loading...</div>\n          </div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Strategy Status · Why Each Is Active/Blocked</div>\n            <div id="strat-status-list"></div>\n          </div>\n          <div class="card">\n            <div class="ct">Self-Imposed Rules</div>\n            <div id="self-rules-list" style="font-size:10px;color:var(--text3)">Loading...</div>\n          </div>\n        </div>\n        <div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Trade Quality Scorer</div>\n            <div style="display:flex;align-items:center;gap:14px">\n              <div class="ring">\n                <svg width="56" height="56" viewBox="0 0 56 56">\n                  <circle cx="28" cy="28" r="22" fill="none" stroke="#0d2a3e" stroke-width="4"/>\n                  <circle cx="28" cy="28" r="22" fill="none" stroke="#ffd700" stroke-width="4" stroke-dasharray="138.2" stroke-dashoffset="34.5" id="score-arc"/>\n                </svg>\n                <div class="rv" id="score-val">75</div>\n              </div>\n              <div>\n                <div style="font-size:13px;font-weight:600;color:var(--gold)" id="score-grade">A STRONG</div>\n                <div style="font-size:9px;color:var(--text3);margin-top:2px">Last trade quality</div>\n                <div style="font-size:9px;color:var(--text2);margin-top:3px">Size: <span class="neu" id="score-mult">1.0x</span></div>\n              </div>\n            </div>\n          </div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Self-Tuning Mode</div>\n            <div style="display:flex;justify-content:space-between;align-items:center">\n              <div>\n                <div style="font-size:11px" id="tune-mode-label">DRY-RUN <span style="color:var(--gold)">(safe)</span></div>\n                <div style="font-size:8px;color:var(--text3);margin-top:2px">Only recommends changes</div>\n              </div>\n              <button class="cbtn" id="tune-mode-btn" onclick="toggleTuneMode()">SWITCH</button>\n            </div>\n          </div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Tuning Recommendations</div>\n            <div id="tune-recs" style="font-size:9px;color:var(--text3)">Loading...</div>\n          </div>\n          <div class="card">\n            <div class="ct">Rule Re-Testing · 14-Day Probe Cycle</div>\n            <div id="probe-status" style="font-size:9px;color:var(--text3)">Loading...</div>\n          </div>\n        </div>\n      </div>\n    </div>\n\n    <!-- MARKET PANEL -->\n    <div class="pnl" id="pnl-market">\n      <div class="stitle">MARKET INTELLIGENCE TERMINAL</div>\n      <div class="g3" style="margin-bottom:10px">\n        <div class="card">\n          <div class="ct">MTF Bias</div>\n          <div id="mtf-rows">\n            <div class="mtf-row"><span class="mtf-tf">DAILY</span><div class="mtf-bar"><div class="mtf-fill" id="mtf-d" style="width:70%;background:var(--red)"></div></div><span style="font-size:9px;color:var(--red);margin-left:6px">BEARISH</span></div>\n            <div class="mtf-row"><span class="mtf-tf">4H</span><div class="mtf-bar"><div class="mtf-fill" id="mtf-4h" style="width:70%;background:var(--red)"></div></div><span style="font-size:9px;color:var(--red);margin-left:6px">BEARISH</span></div>\n            <div class="mtf-row"><span class="mtf-tf">1H</span><div class="mtf-bar"><div class="mtf-fill" id="mtf-1h" style="width:70%;background:var(--red)"></div></div><span style="font-size:9px;color:var(--red);margin-left:6px">BEARISH</span></div>\n          </div>\n          <div style="margin-top:6px;font-size:9px;color:var(--text3)">Overall: <span class="neg">BEARISH alignment</span></div>\n        </div>\n        <div class="card">\n          <div class="ct">DXY Correlation</div>\n          <div id="dxy-val" style="font-family:Orbitron,monospace;font-size:18px;font-weight:700;color:var(--red)">+0.3%</div>\n          <div style="font-size:9px;color:var(--text3);margin-top:4px">Dollar strengthening</div>\n          <div style="margin-top:6px;font-size:9px">Gold impact: <span class="neg">BEARISH</span></div>\n          <div style="margin-top:4px;font-size:9px;color:var(--text3)">Threshold: ±0.3% · Auto-evolving</div>\n        </div>\n        <div class="card">\n          <div class="ct">Weekly Bias</div>\n          <div id="wb-bias" style="font-family:Orbitron,monospace;font-size:18px;font-weight:700;color:var(--red)">BEARISH</div>\n          <div style="font-size:9px;color:var(--text3);margin-top:4px">BSL taken this week</div>\n          <div style="margin-top:6px;font-size:9px">Target: <span class="neg" id="wb-target">SSL ~$3,960</span></div>\n          <div style="margin-top:4px;font-size:9px;color:var(--text3)">Confidence: <span id="wb-conf" class="gld">75%</span></div>\n        </div>\n      </div>\n      <div class="g3" style="margin-bottom:10px">\n        <div class="card">\n          <div class="ct">Volume Confirmation</div>\n          <div style="font-family:Orbitron,monospace;font-size:18px;font-weight:700" id="vol-ratio">1.2x</div>\n          <div style="font-size:9px;color:var(--text3);margin-top:4px">vs 20-bar average</div>\n          <div style="margin-top:6px;font-size:9px">Threshold: <span class="neu" id="vol-thresh">1.5x</span> (auto-evolved)</div>\n          <div style="margin-top:4px" id="vol-status"><span class="bdg br">BELOW THRESHOLD</span></div>\n        </div>\n        <div class="card">\n          <div class="ct">Volatility Filter</div>\n          <div style="font-family:Orbitron,monospace;font-size:18px;font-weight:700;color:var(--green)" id="vf-status">CLEAR</div>\n          <div style="font-size:9px;color:var(--text3);margin-top:4px">Wait time: 15min after open</div>\n          <div style="margin-top:6px;font-size:9px;color:var(--text3)">London: <span class="pos">Past trap zone</span></div>\n          <div style="margin-top:2px;font-size:9px;color:var(--text3)">NY: <span class="pos">Past trap zone</span></div>\n        </div>\n        <div class="card">\n          <div class="ct">Position Scaling</div>\n          <div id="scale-status" style="font-size:9px;color:var(--text3)">No pending scale-in</div>\n          <div style="margin-top:6px;font-size:9px;color:var(--text3)">Confirm R: <span class="neu">0.5R</span></div>\n          <div style="font-size:9px;color:var(--text3)">First lot: <span>50%</span> · Second: <span>50%</span></div>\n        </div>\n      </div>\n      <div class="g2">\n        <div class="card">\n          <div class="ct">Market Conditions</div>\n          <div style="display:flex;flex-direction:column;gap:5px" id="mkt-cond-list">\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Session</span><span class="neu">LONDON</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Spread</span><span class="pos">NORMAL</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Liquidity</span><span class="pos">CLEAR</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">ATR</span><span id="mkt-atr">$15.65</span></div>\n          </div>\n        </div>\n        <div class="card">\n          <div class="ct">Psychology State Detail</div>\n          <div style="display:flex;flex-direction:column;gap:5px">\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">State</span><span class="gld" id="psych-st">CONFIDENT</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Size multiplier</span><span id="psych-sz">1.0x</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Min R:R required</span><span id="psych-rr">1.5</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Drawdown</span><span class="neg" id="psych-dd">0.14%</span></div>\n            <div style="display:flex;justify-content:space-between;font-size:9px"><span style="color:var(--text3)">Consecutive losses</span><span id="psych-cl">0</span></div>\n          </div>\n        </div>\n      </div>\n    </div>\n\n    <!-- NEWS PANEL -->\n    <div class="pnl" id="pnl-news">\n      <div class="stitle">NEWS INTELLIGENCE TERMINAL</div>\n      <div class="g3" style="margin-bottom:10px">\n        <div class="card">\n          <div class="ct">Overall Sentiment</div>\n          <div class="mv neg" id="news-bias">BEARISH</div>\n          <div class="ms" id="news-conf">Gold down today</div>\n        </div>\n        <div class="card">\n          <div class="ct">DXY Impact</div>\n          <div class="mv neg" id="news-change">STRONG USD</div>\n          <div class="ms" id="news-price-ctx">Dollar strengthening</div>\n        </div>\n        <div class="card">\n          <div class="ct">News Guard</div>\n          <div class="mv pos" id="news-safe">ACTIVE</div>\n          <div class="ms" id="news-safe-reason">Fail-closed mode</div>\n        </div>\n      </div>\n      <div class="g2">\n        <div>\n          <div class="stitle" style="font-size:8px">UPCOMING HIGH-IMPACT USD EVENTS</div>\n          <div id="news-events">\n            <div class="newsitem" style="border-color:var(--red)">\n              <div class="lt">HIGH IMPACT · USD</div>\n              <div style="font-size:10px;color:var(--text);margin-top:2px">Loading upcoming events...</div>\n              <div style="font-size:9px;color:var(--text3);margin-top:2px">Fetching from ForexFactory...</div>\n            </div>\n          </div>\n        </div>\n        <div>\n          <div class="stitle" style="font-size:8px">MARKET CONTEXT</div>\n          <div class="card" style="margin-bottom:8px">\n            <div style="font-size:9px;color:var(--text3);margin-bottom:4px">Gold Price Action</div>\n            <div style="font-size:9px;color:var(--text2);line-height:1.6" id="news-context">Gold is 7.8% below EMA50 with ADX at 31.6 — strong TRENDING_DOWN confirmed. DXY strengthening adds bearish pressure on gold. Weekly BSL swept — targeting SSL around $3,960.</div>\n          </div>\n          <div class="card">\n            <div style="font-size:9px;color:var(--text3);margin-bottom:4px">News Guard Status</div>\n            <div style="font-size:9px;color:var(--text2)" id="news-guard-status">Active · Fail-closed mode · 110 events loaded</div>\n          </div>\n        </div>\n      </div>\n    </div>\n\n    <!-- BRAIN PANEL -->\n    <div class="pnl" id="pnl-brain">\n      <div class="stitle">INTELLIGENCE ANALYSIS TERMINAL</div>\n      <div class="tabs">\n        <button class="ni2 on" onclick="sb(\'lessons\',this)">LESSONS</button>\n        <button class="ni2" onclick="sb(\'patterns\',this)">PATTERNS</button>\n        <button class="ni2" onclick="sb(\'sl\',this)">SL REVIEW</button>\n        <button class="ni2" onclick="sb(\'rules\',this)">SELF-RULES</button>\n        <button class="ni2" onclick="sb(\'cluster\',this)">CLUSTERING</button>\n      </div>\n      <div id="brain-lessons">\n        <div id="lessons-list"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n      </div>\n      <div id="brain-patterns" style="display:none">\n        <div id="patterns-list"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n      </div>\n      <div id="brain-sl" style="display:none">\n        <div id="sl-list"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n      </div>\n      <div id="brain-rules" style="display:none">\n        <div id="rules-list"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n      </div>\n      <div id="brain-cluster" style="display:none">\n        <div class="card"><div style="font-size:9px;color:var(--text3)">Overtrading cluster detection active — fires when 4+ losses in 2 hours. No clusters detected recently.</div></div>\n      </div>\n    </div>\n\n    <!-- CTRL PANEL -->\n    <div class="pnl" id="pnl-ctrl">\n      <div class="stitle">MISSION CONTROL</div>\n      <div class="g2">\n        <div>\n          <div class="card" style="margin-bottom:10px;border-color:var(--red)">\n            <div class="ct" style="color:var(--red)">Emergency Controls</div>\n            <div id="ks-ctrl-status" style="font-size:10px;margin-bottom:8px;color:var(--green)">Bot is trading normally</div>\n            <div style="display:flex;gap:8px;flex-wrap:wrap">\n              <button class="cbtn rd" id="ks-btn" onclick="toggleKS()">ACTIVATE KILL SWITCH</button>\n            </div>\n          </div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Position Size Settings</div>\n            <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px">\n              <input type="number" class="ifield" id="lot-input" value="0.01" step="0.01" min="0.01" max="1.0" style="width:100px">\n              <button class="cbtn" onclick="saveLot()">SAVE</button>\n            </div>\n            <div style="display:flex;gap:4px;flex-wrap:wrap">\n              <button class="cbtn" style="padding:3px 8px;font-size:9px" onclick="document.getElementById(\'lot-input\').value=\'0.01\'">0.01</button>\n              <button class="cbtn" style="padding:3px 8px;font-size:9px" onclick="document.getElementById(\'lot-input\').value=\'0.02\'">0.02</button>\n              <button class="cbtn" style="padding:3px 8px;font-size:9px" onclick="document.getElementById(\'lot-input\').value=\'0.05\'">0.05</button>\n              <button class="cbtn" style="padding:3px 8px;font-size:9px" onclick="document.getElementById(\'lot-input\').value=\'0.10\'">0.10</button>\n              <button class="cbtn" style="padding:3px 8px;font-size:9px" onclick="document.getElementById(\'lot-input\').value=\'0.20\'">0.20</button>\n            </div>\n          </div>\n          <div class="card">\n            <div class="ct">Paused Strategies</div>\n            <div id="paused-list"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n          </div>\n        </div>\n        <div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Manual Trade</div>\n            <div style="display:flex;flex-direction:column;gap:8px">\n              <div style="display:flex;gap:8px">\n                <button class="cbtn gr" style="flex:1" onclick="openManualTrade(\'LONG\')">LONG</button>\n                <button class="cbtn rd" style="flex:1" onclick="openManualTrade(\'SHORT\')">SHORT</button>\n              </div>\n              <div style="display:flex;gap:8px;align-items:center">\n                <label style="font-size:9px;color:var(--text3);white-space:nowrap">SL pts</label>\n                <input type="number" class="ifield" id="manual-sl" value="150" style="flex:1">\n                <label style="font-size:9px;color:var(--text3);white-space:nowrap">TP pts</label>\n                <input type="number" class="ifield" id="manual-tp" value="300" style="flex:1">\n              </div>\n              <button class="cbtn rd" onclick="closeAllPositions()">CLOSE ALL POSITIONS</button>\n            </div>\n          </div>\n          <div class="card" style="margin-bottom:10px">\n            <div class="ct">Modify Open Position SL/TP</div>\n            <div style="display:flex;flex-direction:column;gap:8px">\n              <div style="display:flex;gap:8px;align-items:center">\n                <label style="font-size:9px;color:var(--text3);white-space:nowrap">New SL</label>\n                <input type="number" class="ifield" id="mod-sl" placeholder="price" style="flex:1">\n              </div>\n              <div style="display:flex;gap:8px;align-items:center">\n                <label style="font-size:9px;color:var(--text3);white-space:nowrap">New TP</label>\n                <input type="number" class="ifield" id="mod-tp" placeholder="price" style="flex:1">\n              </div>\n              <button class="cbtn" onclick="modifyPosition()">APPLY CHANGES</button>\n            </div>\n          </div>\n          <div class="card">\n            <div class="ct">Self-Tuning Mode</div>\n            <div style="display:flex;justify-content:space-between;align-items:center">\n              <div>\n                <div style="font-size:11px" id="ctrl-tune-label">DRY-RUN <span style="color:var(--gold)">(safe)</span></div>\n                <div style="font-size:8px;color:var(--text3);margin-top:2px">Recommends only, never applies</div>\n              </div>\n              <button class="cbtn" onclick="toggleTuneMode()">SWITCH</button>\n            </div>\n          </div>\n        </div>\n      </div>\n    </div>\n\n    <!-- LOG PANEL -->\n    <div class="pnl" id="pnl-log">\n      <div class="stitle">TRADE HISTORY LOG</div>\n      <div class="tabs">\n        <button class="ni2 on" onclick="sl2(\'trades\',this)">TRADES</button>\n        <button class="ni2" onclick="sl2(\'monitor\',this)">MONITOR LOG</button>\n        <button class="ni2" onclick="sl2(\'probes\',this)">PROBE CYCLES</button>\n      </div>\n      <div id="log-trades">\n        <div style="overflow-x:auto">\n          <table class="tbl" id="trade-hist-tbl" style="min-width:580px">\n            <tr><th>#</th><th>Side</th><th>Entry</th><th>Exit</th><th>P&L</th><th>Strategy</th><th>Date</th></tr>\n          </table>\n        </div>\n      </div>\n      <div id="log-monitor" style="display:none">\n        <div id="monitor-log-content"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n      </div>\n      <div id="log-probes" style="display:none">\n        <div id="probe-log-content"><div style="font-size:9px;color:var(--text3)">Loading...</div></div>\n      </div>\n    </div>\n\n  </div>\n</div>\n\n<script>\nvar AGENTS_DATA = [\n  {n:"NEWS_AGENT",r:"Gold sentiment",t:"core",stats:[["Bias","NEUTRAL"],["Safe","YES"],["Confidence","0%"]]},\n  {n:"MARKET_AGENT",r:"SMC structure",t:"market",stats:[["Trend","UNKNOWN"],["FVGs","0"],["OBs","0"]]},\n  {n:"SMC_AGENT",r:"ICT entry strategy",t:"core",stats:[["Signal","NONE"],["Waiting","SWEEP"],["R:R","--"]]},\n  {n:"RISK_AGENT",r:"Trade validation",t:"risk",stats:[["CB","SAFE"],["Lot","0.01"],["Open pos","0"]]},\n  {n:"ORCHESTRATOR",r:"Coordinates all agents",t:"core",stats:[["Cycles","--"],["Last","SKIP"],["Quality","--"]]},\n  {n:"MONITOR_AGENT",r:"System health",t:"core",stats:[["Issues","0"],["Fixes","0"],["Status","OK"]]},\n  {n:"VOLUME_AGENT",r:"Volume confirmation",t:"market",stats:[["Ratio","--x"],["Threshold","1.5x"],["Status","--"]]},\n  {n:"MTF_AGENT",r:"Multi-timeframe bias",t:"market",stats:[["Bias","--"],["Score","--"],["Allow","--"]]},\n  {n:"TRADE_MANAGER",r:"Breakeven + trailing",t:"risk",stats:[["BE level","1.0R"],["Trail","2.0R"],["Actions","0"]]},\n  {n:"CORRELATION",r:"DXY dollar check",t:"market",stats:[["DXY","--"],["Impact","--"],["Thresh","0.3%"]]},\n  {n:"WEEKLY_BIAS",r:"Smart money weekly",t:"market",stats:[["Bias","--"],["Confidence","--"],["Target","--"]]},\n  {n:"VOL_FILTER",r:"Open trap zone",t:"risk",stats:[["Status","CLEAR"],["Wait","15min"],["Evolved","YES"]]},\n  {n:"PSYCHOLOGY",r:"Drawdown + state",t:"risk",stats:[["State","CONFIDENT"],["Size","1.0x"],["Min RR","1.5"]]},\n  {n:"MKT_CONDITIONS",r:"Spread + void + session",t:"market",stats:[["Spread","NORMAL"],["Void","CLEAR"],["Session","--"]]},\n  {n:"POSITION_SCALE",r:"50%+50% scale-in",t:"risk",stats:[["Confirm R","0.5R"],["Pending","NONE"],["Evolved","YES"]]},\n];\n\nfunction buildAgents() {\n  var g = document.getElementById("agrid");\n  if (!g) return;\n  g.innerHTML = "";\n  AGENTS_DATA.forEach(function(a) {\n    var d = document.createElement("div");\n    d.className = "acard" + (["NEWS_AGENT","SMC_AGENT","ORCHESTRATOR","MONITOR_AGENT"].indexOf(a.n)>=0 ? " lit" : "");\n    d.dataset.type = a.t;\n    var stats = a.stats.map(function(s){return \'<div class="ast"><span>\'+s[0]+\'</span><span>\'+s[1]+\'</span></div>\';}).join("");\n    d.innerHTML = \'<div class="an">\'+a.n+\'</div><div class="ar">\'+a.r+\'</div>\'+stats;\n    g.appendChild(d);\n  });\n}\n\nfunction fa(type, btn) {\n  document.querySelectorAll(".tabs .ni2").forEach(function(b){b.classList.remove("on")});\n  btn.classList.add("on");\n  document.querySelectorAll(".acard").forEach(function(c){\n    c.style.display = (type==="all"||c.dataset.type===type) ? "block" : "none";\n  });\n}\n\nfunction sp(name, el) {\n  document.querySelectorAll(".pnl").forEach(function(p){\n    p.style.display="none";\n    p.classList.remove("on");\n  });\n  document.querySelectorAll(".ni").forEach(function(n){n.classList.remove("on")});\n  var target=document.getElementById("pnl-"+name);\n  if(target){ target.style.display="block"; target.classList.add("on"); }\n  el.classList.add("on");\n  if (name==="agents") { buildAgents(); loadAgents(); loadMonitor(); loadSharedKnowledge(); }\n  if (name==="strat") { loadStratStatus(); loadTuneRecs(); loadProbeStatus(); loadSelfRules(); }\n  if (name==="brain") { loadLessons(); }\n  if (name==="log") { loadTrades(); loadMonitorLog(); }\n  if (name==="ctrl") { loadPaused(); loadKSStatus(); }\n}\n\nfunction sb(s, btn) {\n  document.querySelectorAll("#pnl-brain .ni2").forEach(function(b){b.classList.remove("on")});\n  btn.classList.add("on");\n  ["lessons","patterns","sl","rules","cluster"].forEach(function(x){\n    var el=document.getElementById("brain-"+x);\n    if(el) el.style.display=(x===s?"block":"none");\n  });\n  if (s==="lessons") loadLessons();\n  if (s==="patterns") loadPatterns();\n  if (s==="sl") loadSLReviews();\n  if (s==="rules") loadSelfRulesBrain();\n}\n\nfunction sl2(s, btn) {\n  document.querySelectorAll("#pnl-log .ni2").forEach(function(b){b.classList.remove("on")});\n  btn.classList.add("on");\n  ["trades","monitor","probes"].forEach(function(x){\n    var el=document.getElementById("log-"+x);\n    if(el) el.style.display=(x===s?"block":"none");\n  });\n  if (s==="trades") loadTrades();\n  if (s==="monitor") loadMonitorLog();\n  if (s==="probes") loadProbeLog();\n}\n\nfunction updateClock() {\n  var n=new Date();\n  var t=String(n.getUTCHours()).padStart(2,"0")+":"+String(n.getUTCMinutes()).padStart(2,"0")+":"+String(n.getUTCSeconds()).padStart(2,"0");\n  var el=document.getElementById("h-time"); if(el) el.textContent=t;\n}\nsetInterval(updateClock,1000); updateClock();\n\nfunction drawEquity(data) {\n  var c=document.getElementById("eq-canvas"); if(!c) return;\n  var ctx=c.getContext("2d");\n  c.width=c.offsetWidth||300; c.height=100;\n  var w=c.width,h=c.height;\n  ctx.clearRect(0,0,w,h);\n  if(!data||data.length<2) return;\n  var mn=Math.min.apply(null,data)-2,mx=Math.max.apply(null,data)+2,rng=mx-mn;\n  ctx.beginPath(); ctx.strokeStyle="#00d4ff"; ctx.lineWidth=1.5;\n  data.forEach(function(v,i){\n    var x=(i/(data.length-1))*w,y=h-((v-mn)/rng)*h;\n    i===0?ctx.moveTo(x,y):ctx.lineTo(x,y);\n  });\n  ctx.stroke();\n  ctx.beginPath(); ctx.fillStyle="rgba(0,212,255,0.06)";\n  data.forEach(function(v,i){\n    var x=(i/(data.length-1))*w,y=h-((v-mn)/rng)*h;\n    i===0?ctx.moveTo(x,y):ctx.lineTo(x,y);\n  });\n  ctx.lineTo(w,h); ctx.lineTo(0,h); ctx.closePath(); ctx.fill();\n}\n\nfunction loadSummary() {\n  fetch("/daily-summary").then(function(r){return r.json()}).then(function(d){\n    function set(id,v,cls){var e=document.getElementById(id);if(e){e.textContent=v;if(cls){e.className=cls;}}\n    var pv=d.portfolio_value||10000;\n    var pnl=d.total_pnl||0;\n    var wr=(d.win_rate||0)*100;\n    var today=d.today_pnl||0;\n    set("h-port","$"+pv.toFixed(2));\n    set("d-port","$"+pv.toFixed(2));\n    set("h-pnl",(today>=0?"+":"")+"$"+today.toFixed(2),today>=0?"hs-v pos":"hs-v neg");\n    set("d-pnl",(pnl>=0?"+":"")+"$"+pnl.toFixed(2),pnl>=0?"mv pos":"mv neg");\n    set("d-pnl-pct",((pnl/10000)*100).toFixed(3)+"% all time");\n    set("h-wr",wr.toFixed(1)+"%");\n    set("d-wr",wr.toFixed(1)+"%");\n    var w=d.wins||0,l=d.losses||0,tot=(d.total_trades||0);\n    set("d-wl",w+"W · "+l+"L · "+tot+" total");\n    set("d-best","+"+(d.best_trade||0).toFixed(2));\n    set("d-worst",(d.worst_trade||0).toFixed(2));\n    var dpbar=document.getElementById("d-wr-bar");if(dpbar)dpbar.style.width=wr+"%";\n    var portbar=document.getElementById("d-port-bar");if(portbar)portbar.style.width=Math.min(100,(pv/15000)*100)+"%";\n    set("h-regime",(d.regime||"UNKNOWN").replace("TRENDING_DOWN","TREND↓").replace("TRENDING_UP","TREND↑"));\n    set("ep-curr","$"+pv.toFixed(2));\n    set("ep-target","$15,000.00");\n    var epct=Math.max(0,Math.min(100,((pv-10000)/5000)*100));\n    set("ep-pct",epct.toFixed(1)+"%");\n    var epbar=document.getElementById("ep-bar");if(epbar)epbar.style.width=epct+"%";\n    if(d.equity_curve&&d.equity_curve.length>1) drawEquity(d.equity_curve);\n  }).catch(function(){});\n}\n\nfunction loadStratPerf() {\n  fetch("/strategy-performance").then(function(r){return r.json()}).then(function(d){\n    var t=document.getElementById("strat-perf-tbl");if(!t)return;\n    var rows="<tr><th>Strategy</th><th>Trades</th><th>Win%</th><th>P&L</th></tr>";\n    (d.strategies||[]).forEach(function(s){\n      var wr=((s.win_rate||0)*100).toFixed(1);\n      var pnl=(s.total_pnl||0).toFixed(2);\n      var cls=parseFloat(pnl)>=0?"pos":"neg";\n      rows+="<tr><td class=\'neu\'>"+s.name+"</td><td>"+s.total_trades+"</td><td style=\'color:var(--gold)\'>"+wr+"%</td><td class=\'"+cls+"\'>$"+pnl+"</td></tr>";\n    });\n    t.innerHTML=rows;\n  }).catch(function(){});\n}\n\nfunction loadOpenPos() {\n  fetch("/open-positions").then(function(r){return r.json()}).then(function(d){\n    var none=document.getElementById("pos-none");\n    var data=document.getElementById("pos-data");\n    if(!d||!d.position){\n      if(none)none.style.display="block";\n      if(data)data.style.display="none";\n      return;\n    }\n    if(none)none.style.display="none";\n    if(data)data.style.display="block";\n    var p=d.position;\n    function set(id,v,cls){var e=document.getElementById(id);if(e){e.textContent=v;if(cls)e.className=cls;}}\n    set("pos-meta","XAUUSD · "+(p.qty||0.01)+" lot");\n    set("pos-strat",p.strategy||"SMC_AGENT");\n    set("pos-entry","$"+(p.open_price||0).toFixed(2));\n    set("pos-cur","$"+(p.current_price||0).toFixed(2));\n    set("pos-sl","$"+(p.stop_loss||0).toFixed(2));\n    set("pos-tp","$"+(p.take_profit||0).toFixed(2));\n    var pnl=p.unrealized_pnl||0;\n    set("pos-pnl-live",(pnl>=0?"+":"")+"$"+pnl.toFixed(2),pnl>=0?"pos":"neg");\n    var side=p.side||"LONG";\n    var badge=document.getElementById("pos-side-badge");\n    if(badge)badge.innerHTML="<span class=\'bdg "+(side==="LONG"?"bg":"br")+"\'>"+side+"</span>";\n  }).catch(function(){});\n}\n\nfunction loadProtection() {\n  fetch("/daily-summary").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("protection-list"); if(!el) return;\n    var html="";\n    var items=[\n      ["Circuit Breaker",d.circuit_breaker_safe?"SAFE":"TRIGGERED",d.circuit_breaker_safe?"bg":"br"],\n      ["News Guard","ACTIVE","bg"],\n      ["Kill Switch",d.kill_switch_active?"ON":"OFF",d.kill_switch_active?"br":"bc"],\n      ["Daily Loss",(d.daily_loss_pct||0).toFixed(3)+"%","bo"],\n      ["Weekly Loss",(d.weekly_loss_pct||0).toFixed(3)+"%","bo"],\n      ["Self-Tuning",d.self_tuning_dry_run?"DRY-RUN":"LIVE",d.self_tuning_dry_run?"bo":"bg"],\n    ];\n    items.forEach(function(i){\n      html+="<div style=\'display:flex;justify-content:space-between;align-items:center;font-size:9px\'><span style=\'color:var(--text3)\'>"+i[0]+"</span><span class=\'bdg "+i[2]+"\'>"+i[1]+"</span></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadAgents() {\n  fetch("/agent-performance").then(function(r){return r.json()}).then(function(d){\n    var agents=d.agents||[];\n    agents.forEach(function(a){\n      var card=document.querySelector(".acard .an");\n      AGENTS_DATA.forEach(function(ad,i){\n        if(ad.n===a.name){\n          var el=document.querySelectorAll(".acard")[i];\n          if(el&&a.trades>0){\n            var wr=a.win_rate||0;\n            var last=el.querySelectorAll(".ast");\n            if(last[0])last[0].querySelector("span:last-child").textContent=a.trades+" trades";\n            if(last[1])last[1].querySelector("span:last-child").textContent=wr+"%";\n          }\n        }\n      });\n    });\n  }).catch(function(){});\n}\n\nfunction loadMonitor() {\n  fetch("/monitor-report").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("monitor-card"); if(!el) return;\n    var latest=d.latest;\n    if(!latest){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No monitor reports yet</div>";return;}\n    var healthy=latest.healthy;\n    var html="<div style=\'display:flex;align-items:center;gap:8px;margin-bottom:8px\'>";\n    html+="<span class=\'bdg "+(healthy?"bg":"br")+"\'>"+( healthy?"ALL SYSTEMS OK":"ISSUES FOUND")+"</span>";\n    html+="<span style=\'font-size:8px;color:var(--text3)\'>"+new Date(latest.time).toLocaleTimeString()+"</span></div>";\n    if(latest.issues&&latest.issues.length){\n      latest.issues.forEach(function(i){html+="<div style=\'font-size:9px;color:var(--gold);margin-bottom:2px\'>⚠ "+i+"</div>";});\n    }\n    if(latest.fixed&&latest.fixed.length){\n      latest.fixed.forEach(function(f){html+="<div style=\'font-size:9px;color:var(--green);margin-bottom:2px\'>✓ "+f+"</div>";});\n    }\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadSharedKnowledge() {\n  fetch("/strategy-findings").then(function(r){return r.json()}).then(function(d){\n  }).catch(function(){});\n}\n\nfunction loadStratStatus() {\n  fetch("/strategy-status").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("strat-status-list"); if(!el) return;\n    var statuses=d.statuses||[];\n    if(!statuses.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>Loading...</div>";return;}\n    var colorMap={green:"var(--green)",orange:"var(--gold)",red:"var(--red)",yellow:"var(--gold)"};\n    var html="";\n    statuses.forEach(function(s){\n      var c=colorMap[s.color]||"var(--text2)";\n      html+="<div style=\'display:flex;justify-content:space-between;align-items:center;padding:4px 0;border-bottom:1px solid var(--border);font-size:9px\'>";\n      html+="<span style=\'color:var(--cyan);font-weight:600\'>"+s.strategy+"</span>";\n      html+="<div style=\'text-align:right\'><div style=\'color:"+c+";font-weight:600\'>"+s.status+"</div>";\n      html+="<div style=\'font-size:8px;color:var(--text3)\'>"+s.reason+"</div></div></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadTuneRecs() {\n  fetch("/tuning-recommendations").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("tune-recs"); if(!el) return;\n    var recs=d.recommendations||[];\n    if(!recs.length){el.innerHTML="<div style=\'color:var(--text3)\'>No recommendations yet — needs 20+ trades per variant</div>";return;}\n    var html="";\n    recs.slice(0,3).forEach(function(r){\n      html+="<div style=\'background:var(--bg3);border-left:2px solid "+(r.applied?"var(--green)":"var(--cyan)")+";padding:6px 8px;border-radius:0 4px 4px 0;margin-bottom:4px\'>";\n      html+="<div style=\'font-size:8px;color:var(--text3);margin-bottom:2px\'>"+new Date(r.time).toLocaleString()+" · "+r.strategy+"."+r.param+(r.applied?" · APPLIED":"")+"</div>";\n      html+="<div style=\'font-size:9px;color:var(--text2)\'>"+r.recommendation.substring(0,120)+"...</div></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadProbeStatus() {\n  fetch("/rule-probe-status").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("probe-status"); if(!el) return;\n    var state=d.probe_state||{};\n    var keys=Object.keys(state);\n    if(!keys.length){el.innerHTML="<div style=\'color:var(--text3)\'>No rules being tracked for re-testing yet</div>";return;}\n    var html="";\n    keys.forEach(function(k){\n      var s=state[k];\n      html+="<div style=\'margin-bottom:6px\'><div style=\'font-size:9px;color:var(--cyan)\'>"+k+"</div>";\n      html+="<div style=\'font-size:8px;color:var(--text3)\'>Probes: "+s.probes_done_this_cycle+"/3 · Cycle started: "+new Date(s.last_probe_cycle_start).toLocaleDateString()+"</div></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadSelfRules() {\n  fetch("/self-imposed-rules").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("self-rules-list"); if(!el) return;\n    var rules=d.rules||{};\n    var strats=Object.keys(rules);\n    if(!strats.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No self-imposed rules yet — created from strong patterns</div>";return;}\n    var html="";\n    strats.forEach(function(s){\n      var r=rules[s];\n      var hasR=(r.avoid_regimes&&r.avoid_regimes.length)||(r.avoid_sessions&&r.avoid_sessions.length)||r.min_poc_distance_pct>0;\n      if(!hasR) return;\n      html+="<div style=\'margin-bottom:6px\'><div style=\'font-size:9px;color:var(--gold);font-weight:600\'>"+s+"</div>";\n      if(r.avoid_regimes&&r.avoid_regimes.length) html+="<div style=\'font-size:8px;color:var(--red)\'>⊘ Avoids: "+r.avoid_regimes.join(", ")+"</div>";\n      if(r.avoid_sessions&&r.avoid_sessions.length) html+="<div style=\'font-size:8px;color:var(--red)\'>⊘ Sessions: "+r.avoid_sessions.join(", ")+"</div>";\n      if(r.min_poc_distance_pct>0) html+="<div style=\'font-size:8px;color:var(--red)\'>⊘ Min POC dist: "+r.min_poc_distance_pct+"%</div>";\n      html+="</div>";\n    });\n    el.innerHTML=html||"<div style=\'font-size:9px;color:var(--text3)\'>No active restrictions</div>";\n  }).catch(function(){});\n}\n\nfunction loadLessons() {\n  fetch("/diagnostic-lessons").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("lessons-list"); if(!el) return;\n    var lessons=d.lessons||[];\n    if(!lessons.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No diagnostic lessons yet</div>";return;}\n    var html="";\n    lessons.slice(0,8).forEach(function(l){\n      var pos=(l.pnl||0)>=0;\n      html+="<div class=\'lesson\' style=\'border-color:"+(pos?"var(--green)":"var(--red)")+"\'>";\n      html+="<div class=\'lt\'>"+new Date(l.time).toLocaleString()+" · "+(pos?"WIN":"LOSS")+" $"+(l.pnl||0).toFixed(2)+"</div>";\n      html+="<div class=\'lx\'>"+(l.diagnosis||"")+"</div></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadPatterns() {\n  fetch("/strategy-findings").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("patterns-list"); if(!el) return;\n    var findings=d.findings||{};\n    var strats=Object.keys(findings);\n    if(!strats.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No patterns yet — needs 5+ trades per condition</div>";return;}\n    var html="";\n    strats.forEach(function(s){\n      var info=findings[s];\n      html+="<div class=\'card\' style=\'margin-bottom:8px\'><div style=\'color:var(--gold);font-size:10px;font-weight:600;margin-bottom:4px\'>"+s+"</div>";\n      (info.findings||[]).forEach(function(f){\n        var bad=f.indexOf("worse")!==-1;\n        html+="<div style=\'font-size:9px;color:"+(bad?"var(--red)":"var(--green)")+";margin-bottom:2px\'>• "+f+"</div>";\n      });\n      html+="</div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadSLReviews() {\n  fetch("/sl-review-results").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("sl-list"); if(!el) return;\n    var results=d.results||[];\n    if(!results.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No SL reviews yet</div>";return;}\n    var html="";\n    results.slice(0,6).forEach(function(r){\n      var tight=r.diagnosis.indexOf("SL-TOO-TIGHT")===0;\n      html+="<div class=\'lesson\' style=\'border-color:"+(tight?"var(--gold)":"var(--text3)")+"\'>";\n      html+="<div class=\'lt\'>"+new Date(r.time).toLocaleString()+"</div>";\n      html+="<div class=\'lx\'>"+r.diagnosis+"</div></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadSelfRulesBrain() {\n  fetch("/self-imposed-rules").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("rules-list"); if(!el) return;\n    var rules=d.rules||{};\n    var strats=Object.keys(rules);\n    if(!strats.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No self-imposed rules yet</div>";return;}\n    var html="";\n    strats.forEach(function(s){\n      var r=rules[s];\n      html+="<div class=\'card\' style=\'margin-bottom:8px\'><div style=\'color:var(--gold);font-weight:600;font-size:10px;margin-bottom:4px\'>"+s+"</div>";\n      if(r.avoid_regimes&&r.avoid_regimes.length) html+="<div style=\'font-size:9px;color:var(--red)\'>⊘ Avoid regimes: "+r.avoid_regimes.join(", ")+"</div>";\n      if(r.avoid_sessions&&r.avoid_sessions.length) html+="<div style=\'font-size:9px;color:var(--red)\'>⊘ Avoid sessions: "+r.avoid_sessions.join(", ")+"</div>";\n      if(r.min_poc_distance_pct>0) html+="<div style=\'font-size:9px;color:var(--red)\'>⊘ Min POC: "+r.min_poc_distance_pct+"%</div>";\n      html+="</div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadPaused() {\n  fetch("/paused-strategies").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("paused-list"); if(!el) return;\n    var paused=d.paused||{};\n    var strats=Object.keys(paused);\n    if(!strats.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No paused strategies</div>";return;}\n    var html="";\n    strats.forEach(function(s){\n      var info=paused[s];\n      html+="<div style=\'display:flex;justify-content:space-between;align-items:center;padding:6px 0;border-bottom:1px solid var(--border)\'>";\n      html+="<div><div style=\'font-size:10px;color:var(--text)\'>"+s+"</div>";\n      html+="<div style=\'font-size:8px;color:var(--text3)\'>"+((info.reason||"").substring(0,50))+"</div></div>";\n      html+="<button class=\'cbtn gr\' style=\'padding:3px 8px;font-size:9px\' onclick=\'resumeStrategy(""+s+"")\'>RESUME</button></div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadTrades() {\n  fetch("/trade-history").then(function(r){return r.json()}).then(function(d){\n    var t=document.getElementById("trade-hist-tbl"); if(!t) return;\n    var html="<tr><th>#</th><th>Side</th><th>Entry</th><th>Exit</th><th>P&L</th><th>Strategy</th><th>Date</th></tr>";\n    (d.trades||[]).slice(0,30).forEach(function(tr){\n      var pos=(tr.pnl||0)>=0;\n      var side=tr.side||"--";\n      html+="<tr><td style=\'color:var(--text3)\'>#"+tr.id+"</td>";\n      html+="<td class=\'"+(side==="LONG"?"pos":"neg")+"\'>"+side+"</td>";\n      html+="<td>$"+(tr.open_price||0).toFixed(2)+"</td>";\n      html+="<td>$"+(tr.close_price||0).toFixed(2)+"</td>";\n      html+="<td class=\'"+(pos?"pos":"neg")+"\'>$"+(tr.pnl||0).toFixed(2)+"</td>";\n      html+="<td><span class=\'bdg bc\'>"+(tr.strategy||"--")+"</span></td>";\n      html+="<td style=\'color:var(--text3);font-size:8px\'>"+(tr.date||"--")+"</td></tr>";\n    });\n    t.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadMonitorLog() {\n  fetch("/monitor-report").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("monitor-log-content"); if(!el) return;\n    var latest=d.latest;\n    if(!latest){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No monitor reports yet</div>";return;}\n    var html="<div class=\'card\'>";\n    html+="<div style=\'display:flex;align-items:center;gap:8px;margin-bottom:8px\'>";\n    html+="<span class=\'bdg "+(latest.healthy?"bg":"br")+"\'>"+( latest.healthy?"HEALTHY":"ISSUES")+"</span>";\n    html+="<span style=\'font-size:8px;color:var(--text3)\'>"+new Date(latest.time).toLocaleString()+" · "+d.total_reports+" total reports</span></div>";\n    if(latest.issues&&latest.issues.length){\n      html+="<div style=\'font-size:9px;color:var(--gold);margin-bottom:4px\'>Issues:</div>";\n      latest.issues.forEach(function(i){html+="<div style=\'font-size:9px;color:var(--gold);margin-bottom:2px\'>⚠ "+i+"</div>";});\n    }\n    if(latest.fixed&&latest.fixed.length){\n      html+="<div style=\'font-size:9px;color:var(--green);margin-top:4px;margin-bottom:4px\'>Auto-fixed:</div>";\n      latest.fixed.forEach(function(f){html+="<div style=\'font-size:9px;color:var(--green);margin-bottom:2px\'>✓ "+f+"</div>";});\n    }\n    if(latest.warnings&&latest.warnings.length){\n      html+="<div style=\'font-size:9px;color:var(--text3);margin-top:4px\'>Warnings:</div>";\n      latest.warnings.forEach(function(w){html+="<div style=\'font-size:9px;color:var(--text3)\'>ℹ "+w+"</div>";});\n    }\n    html+="</div>";\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nfunction loadProbeLog() {\n  fetch("/rule-probe-status").then(function(r){return r.json()}).then(function(d){\n    var el=document.getElementById("probe-log-content"); if(!el) return;\n    var state=d.probe_state||{};\n    var results=d.probe_results||{};\n    var keys=Object.keys(state);\n    if(!keys.length){el.innerHTML="<div style=\'font-size:9px;color:var(--text3)\'>No probe cycles running yet</div>";return;}\n    var html="";\n    keys.forEach(function(k){\n      var s=state[k];\n      var recs=results[k]||[];\n      html+="<div class=\'card\' style=\'margin-bottom:8px\'>";\n      html+="<div style=\'font-size:10px;color:var(--cyan);font-weight:600;margin-bottom:4px\'>"+k+"</div>";\n      html+="<div style=\'font-size:9px;color:var(--text3)\'>Cycle: "+new Date(s.last_probe_cycle_start).toLocaleDateString()+"</div>";\n      html+="<div style=\'font-size:9px;color:var(--text3)\'>Probes done: "+s.probes_done_this_cycle+"/3</div>";\n      html+="<div style=\'font-size:9px;color:var(--text3)\'>Total probes: "+recs.length+"</div>";\n      if(recs.length){\n        var wins=recs.filter(function(r){return r.pnl>0}).length;\n        html+="<div style=\'font-size:9px;color:var(--text2)\'>Probe wins: "+wins+"/"+recs.length+"</div>";\n      }\n      html+="</div>";\n    });\n    el.innerHTML=html;\n  }).catch(function(){});\n}\n\nvar ksActive=false;\nfunction loadKSStatus() {\n  fetch("/kill-switch").then(function(r){return r.json()}).then(function(d){\n    ksActive=d.kill_switch_active||false;\n    updateKSUI();\n  }).catch(function(){});\n}\n\nfunction updateKSUI() {\n  var btn=document.getElementById("ks-btn");\n  var status=document.getElementById("ks-ctrl-status");\n  var banner=document.getElementById("ks-banner");\n  if(btn){btn.textContent=ksActive?"DEACTIVATE KILL SWITCH":"ACTIVATE KILL SWITCH";btn.className=ksActive?"cbtn gr":"cbtn rd";}\n  if(status){status.textContent=ksActive?"KILL SWITCH ACTIVE — No new trades":"Bot is trading normally";status.style.color=ksActive?"var(--red)":"var(--green)";}\n  if(banner){banner.innerHTML=ksActive?"<span class=\'bdg br\'>KILL SWITCH ON</span>":"";}\n}\n\nfunction toggleKS() {\n  fetch("/kill-switch",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({activate:!ksActive})})\n  .then(function(r){return r.json()}).then(function(d){ksActive=d.kill_switch_active;updateKSUI();}).catch(function(){});\n}\n\nvar tuneMode=true;\nfunction loadTuneMode() {\n  fetch("/self-tuning-mode").then(function(r){return r.json()}).then(function(d){\n    tuneMode=d.dry_run!==false;\n    updateTuneModeUI();\n  }).catch(function(){});\n}\n\nfunction updateTuneModeUI() {\n  ["tune-mode-label","ctrl-tune-label"].forEach(function(id){\n    var el=document.getElementById(id);\n    if(el) el.innerHTML=tuneMode?"DRY-RUN <span style=\'color:var(--gold)\'>(safe)</span>":"LIVE <span style=\'color:var(--red)\'>(auto-applying)</span>";\n  });\n}\n\nfunction toggleTuneMode() {\n  fetch("/self-tuning-mode",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({dry_run:!tuneMode})})\n  .then(function(r){return r.json()}).then(function(d){tuneMode=d.dry_run;updateTuneModeUI();}).catch(function(){});\n}\n\nfunction saveLot() {\n  var v=document.getElementById("lot-input");\n  if(!v) return;\n  fetch("/update-settings",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({lot_size:parseFloat(v.value)})})\n  .catch(function(){});\n}\n\nfunction resumeStrategy(name) {\n  fetch("/resume-strategy",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({strategy:name})})\n  .then(function(){loadPaused();}).catch(function(){});\n}\n\nfunction openManualTrade(side) {\n  var sl=document.getElementById("manual-sl");\n  var tp=document.getElementById("manual-tp");\n  fetch("/manual-trade",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({side:side,sl_pct:parseFloat(sl?sl.value:150)/100,tp_pct:parseFloat(tp?tp.value:300)/100})})\n  .catch(function(){});\n}\n\nfunction closeAllPositions() {\n  fetch("/close-all",{method:"POST"}).catch(function(){});\n}\n\nfunction modifyPosition() {\n  var sl=document.getElementById("mod-sl");\n  var tp=document.getElementById("mod-tp");\n  fetch("/modify-position",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({stop_loss:parseFloat(sl?sl.value:0),take_profit:parseFloat(tp?tp.value:0)})})\n  .catch(function(){});\n}\n\nfunction loadAll() {\n  loadSummary();\n  loadStratPerf();\n  loadOpenPos();\n  loadProtection();\n  loadTuneMode();\n  loadKSStatus();\n}\n\nloadAll();\nsetInterval(loadAll,15000);\ndrawEquity([10000,9998,9996,9997,9995,9993,9991,9990,9991,9990,9988,9987,9986,9985,9986,9987,9986,9999.53]);\n</script>\n</body>\n</html>'

LOGIN = """<!DOCTYPE html><html><head><title>Gold Bot Login</title>
<style>*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#0d0d0d;display:flex;align-items:center;justify-content:center;min-height:100vh}
.box{background:#111;border:1px solid #222;border-radius:14px;padding:40px;width:320px;text-align:center}
.logo{font-size:40px;margin-bottom:16px}
h2{color:#FFD700;font-size:18px;margin-bottom:8px}
p{color:#444;font-size:12px;margin-bottom:24px}
input{width:100%;padding:12px;background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;color:#fff;font-size:14px;margin-bottom:12px;outline:none}
button{width:100%;padding:12px;background:#FFD700;color:#000;border:none;border-radius:8px;font-size:14px;font-weight:700;cursor:pointer}
.err{color:#ff4d4d;font-size:12px;margin-bottom:12px}
</style></head><body>
<div class="box">
  <div class="logo">🥇</div>
  <h2>Gold Trading Bot</h2>
  <p>Enter your password to access the dashboard</p>
  {% if error %}<div class="err">{{error}}</div>{% endif %}
  <form method="POST" action="/login">
    <input type="password" name="password" placeholder="Password" autofocus>
    <button type="submit">Access Dashboard</button>
  </form>
</div></body></html>"""



class TV:
    def __init__(self,d):
        self.__dict__.update(d)
        self.open_fill=type("F",(),d["open_fill"])()
        self.close_fill=type("F",(),d["close_fill"])() if d.get("close_fill") else None

class LV:
    def __init__(self,d):
        self.time=d.get("time","")
        self.pnl=d.get("pnl",0)
        self.learned=d.get("learned","")

def auth():
    return session.get("ok") == True

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        if request.form.get("password","") == PASSWORD:
            session["ok"] = True
            return redirect("/")
        return render_template_string(LOGIN, error="Wrong password.")
    return render_template_string(LOGIN, error=None)

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
def index():
    if not auth(): return redirect("/login")
    return Response(DASHBOARD_HTML, mimetype="text/html")
@app.route("/old-index-disabled")
def index_old_disabled():
    if not auth(): return redirect("/login")
    try:
        # Read all stats from database — single source of truth
        try:
            import psycopg2
            conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
            cur = conn.cursor()

            # Open positions
            cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
            row = cur.fetchone()
            db_positions = row[0] if row and row[0] else {}

            # Closed trades
            cur.execute("SELECT pnl, close_reason FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL")
            closed = cur.fetchall()

            # Broker state (cash)
            cur.execute("SELECT value FROM bot_memory WHERE key='broker_state'")
            bs = cur.fetchone()
            cash = float(bs[0].get("cash", 10000)) if bs and bs[0] else 10000.0

            cur.close(); conn.close()

            total_pnl = sum(r[0] for r in closed)
            wins = [r for r in closed if r[0] > 0]
            losses = [r for r in closed if r[0] <= 0]
            portfolio = cash + sum((gold_price - p["open_price"]) * p["qty"] if p["side"] == "LONG" else (p["open_price"] - gold_price) * p["qty"] for p in db_positions.values()) if db_positions else cash
            starting = 10000.0
            peak = max(portfolio, cash)

            px = gold_price or 0
            open_pos_list = [
                {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                 "side": p["side"], "qty": round(p["qty"],8),
                 "open_price": p["open_price"], "current_px": round(px,2),
                 "stop_loss": round(p["stop_loss"],2),
                 "take_profit": round(p["take_profit"],2),
                 "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                for p in db_positions.values()]

            report = {
                "cash": round(cash, 2),
                "portfolio_value": round(portfolio, 2),
                "starting_capital": starting,
                "total_pnl": round(total_pnl, 2),
                "return_pct": round((portfolio - starting) / starting * 100, 3),
                "peak_capital": round(peak, 2),
                "drawdown_pct": round((peak - portfolio) / peak * 100, 3) if peak > 0 else 0,
                "open_positions": open_pos_list,
                "total_trades": len(closed),
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round(len(wins)/len(closed)*100,1) if closed else 0,
                "avg_win": round(sum(r[0] for r in wins)/len(wins),2) if wins else 0,
                "avg_loss": round(sum(r[0] for r in losses)/len(losses),2) if losses else 0,
            }
        except Exception as e:
            print(f"[Dashboard] Stats DB error: {e}")
            report = broker.status_report()
            # Update equity history from DB
            try:
                import psycopg2
                conn_eq = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
                cur_eq = conn_eq.cursor()
                cur_eq.execute("SELECT pnl FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL ORDER BY id ASC")
                rows_eq = cur_eq.fetchall()
                cur_eq.close(); conn_eq.close()
                if rows_eq:
                    bal = 10000.0
                    equity_history.clear()
                    equity_history.append(bal)
                    for r in rows_eq:
                        bal += r[0]
                        equity_history.append(round(bal, 2))
            except Exception:
                pass
        # Force read open positions directly from DB
        try:
            import psycopg2
            db_url = "postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway"
            conn = psycopg2.connect(db_url)
            cur = conn.cursor()
            cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
            row = cur.fetchone()
            cur.close()
            conn.close()
            if row and row[0]:
                db_pos = row[0]
                px = gold_price or 0
                report["open_positions"] = [
                    {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                     "side": p["side"], "qty": round(p["qty"],8),
                     "open_price": p["open_price"], "current_px": round(px,2),
                     "stop_loss": round(p["stop_loss"],2),
                     "take_profit": round(p["take_profit"],2),
                     "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                    for p in db_pos.values()]
        except Exception as e:
            print(f"[Dashboard] Direct DB read error: {e}")

        # Also sync closed trades from database
        try:
            from database import get_all_trades
            db_trades = get_all_trades()
        except Exception:
            db_trades = []
        # Read trade history from database
        try:
            import psycopg2
            conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
            cur = conn.cursor()
            cur.execute("""
                SELECT trade_id, side, open_price, close_price, pnl,
                       close_reason, market_conditions, created_at
                FROM trades
                WHERE close_price IS NOT NULL AND pnl IS NOT NULL
                ORDER BY id DESC LIMIT 50
            """)
            rows = cur.fetchall()
            cur.close(); conn.close()
            hist = []
            for row in rows:
                mc = row[6] or {}
                strategy = mc.get("strategy", row[5] or "unknown")
                hist.append(type("T", (), {
                    "id":          row[0],
                    "side":        row[1],
                    "open_price":  row[2],
                    "close_price": row[3],
                    "pnl":         row[4],
                    "close_reason":row[5],
                    "strategy":    strategy,
                    "open_time":   str(row[7]),
                })())
        except Exception as e:
            print(f"[Dashboard] Trade history error: {e}")
            hist = []
        progress = max(0, (report["portfolio_value"] - 10000) / 5000 * 100)
        params   = safe_load_memory("bot_params", {})
        episodes = safe_get_episodes()
        cb_dict  = safe_cb_status()
        cb       = type("CB", (), cb_dict)()
        lessons_raw = params.get("total_lessons", [])
        lessons  = [LV(l) for l in reversed(lessons_raw[-10:])]
        tdkey = os.environ.get('TWELVE_DATA_API_KEY', '')
        return Response(DASHBOARD_HTML, mimetype="text/html")
    except Exception as e:
        import traceback
        return f"<pre style='color:white;background:#111;padding:20px'>{traceback.format_exc()}</pre>", 500

@app.route("/buy/GOLD")
def buy():
    if not auth(): return redirect("/login")
    try: broker.open_position("GOLD","LONG",0.05,STOP_LOSS_PCT,TAKE_PROFIT_PCT)
    except Exception as e: print(f"Buy error: {e}")
    return redirect("/")

@app.route("/short/GOLD")
def short():
    if not auth(): return redirect("/login")
    try: broker.open_position("GOLD","SHORT",0.05,STOP_LOSS_PCT,TAKE_PROFIT_PCT)
    except Exception as e: print(f"Short error: {e}")
    return redirect("/")

@app.route("/close/<pos_id>")
def close(pos_id):
    if not auth(): return redirect("/login")
    try:
        # Try broker memory first
        broker.close_position(pos_id, reason="manual")
    except Exception:
        pass
    try:
        # Also clear from DB so worker stops tracking it
        import psycopg2, json
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        if row and row[0]:
            positions = row[0]
            if pos_id in positions:
                del positions[pos_id]
                cur.execute("UPDATE bot_memory SET value=%s, updated_at=NOW() WHERE key='open_positions'", (json.dumps(positions),))
                conn.commit()
                print(f"[Manual Close] Removed position {pos_id} from DB")
        cur.close(); conn.close()
    except Exception as e:
        print(f"[Manual Close] DB error: {e}")
    return redirect("/")

@app.route("/adjust-sl-tp", methods=["POST"])
def adjust_sl_tp():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        pos_id = data.get("pos_id")
        new_sl = data.get("sl")
        new_tp = data.get("tp")

        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        if row and row[0] and pos_id in row[0]:
            positions = row[0]
            if new_sl is not None:
                positions[pos_id]["stop_loss"] = float(new_sl)
            if new_tp is not None:
                positions[pos_id]["take_profit"] = float(new_tp)
            cur.execute("UPDATE bot_memory SET value=%s, updated_at=NOW() WHERE key='open_positions'", (json.dumps(positions),))
            conn.commit()
            cur.close(); conn.close()
            return jsonify({"status": "updated", "sl": positions[pos_id]["stop_loss"], "tp": positions[pos_id]["take_profit"]})
        cur.close(); conn.close()
        return jsonify({"error": "position not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/strategy-status")
def strategy_status():
    """
    Returns the current real-time status of every strategy -
    why each one is or isn't trading right now.
    """
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()

        cur.execute("SELECT value FROM bot_memory WHERE key='paused_strategies'")
        row1 = cur.fetchone()
        paused = row1[0] if row1 and row1[0] else {}

        cur.execute("SELECT value FROM bot_memory WHERE key='self_imposed_rules'")
        row2 = cur.fetchone()
        self_rules = row2[0] if row2 and row2[0] else {}

        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row3 = cur.fetchone()
        open_positions = row3[0] if row3 and row3[0] else {}

        cur.execute("SELECT value FROM bot_memory WHERE key='circuit_breaker'")
        row4 = cur.fetchone()
        cb_state = row4[0] if row4 and row4[0] else {}

        cur.close(); conn.close()

        has_open_position = len(open_positions) > 0
        cb_triggered_today = cb_state.get("triggered_today", False)
        cb_triggered_week = cb_state.get("triggered_week", False)
        cb_paused_until = cb_state.get("paused_until")

        strategies = ["SMA9_EMA30", "TREND_FILTER", "HTF", "LONDON_KILLZONE", "POC", "POC_5M", "POC_SINGLE"]
        statuses = []

        for strat in strategies:
            if strat in paused:
                statuses.append({
                    "strategy": strat,
                    "status": "PAUSED",
                    "reason": paused[strat].get("reason", "Auto-paused for low win rate"),
                    "color": "red",
                })
                continue

            if cb_triggered_today:
                statuses.append({"strategy": strat, "status": "BLOCKED", "reason": "Circuit breaker: daily loss limit hit", "color": "red"})
                continue
            if cb_triggered_week:
                statuses.append({"strategy": strat, "status": "BLOCKED", "reason": "Circuit breaker: weekly loss limit hit", "color": "red"})
                continue
            if cb_paused_until:
                statuses.append({"strategy": strat, "status": "BLOCKED", "reason": "Circuit breaker: price spike pause active", "color": "red"})
                continue

            if has_open_position:
                statuses.append({"strategy": strat, "status": "WAITING", "reason": "A position is already open (only 1 trade at a time across all strategies)", "color": "orange"})
                continue

            rules = self_rules.get(strat, {})
            if rules.get("avoid_regimes") or rules.get("avoid_sessions"):
                restrictions = []
                if rules.get("avoid_regimes"):
                    restrictions.append(f"avoids {', '.join(rules['avoid_regimes'])} regime")
                if rules.get("avoid_sessions"):
                    restrictions.append(f"avoids {', '.join(rules['avoid_sessions'])} session")
                statuses.append({"strategy": strat, "status": "ACTIVE (restricted)", "reason": "Self-imposed rule: " + "; ".join(restrictions), "color": "yellow"})
                continue

            statuses.append({"strategy": strat, "status": "ACTIVE", "reason": "Scanning for signals normally", "color": "green"})

        return jsonify({"statuses": statuses})
    except Exception as e:
        return jsonify({"statuses": [], "error": str(e)})

@app.route("/kill-switch", methods=["GET"])
def kill_switch_get():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='kill_switch'")
        row = cur.fetchone()
        cur.close(); conn.close()
        state = row[0] if row and row[0] else {"active": False}
        return jsonify({"kill_switch_active": state.get("active", False)})
    except Exception as e:
        return jsonify({"kill_switch_active": False, "error": str(e)})

@app.route("/kill-switch", methods=["POST"])
def kill_switch_post():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        activate = bool(data.get("activate", True))
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_memory (key, value, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()", ("kill_switch", json.dumps({"active": activate})))
        conn.commit(); cur.close(); conn.close()
        return jsonify({"status": "ok", "kill_switch_active": activate})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/self-tuning-mode", methods=["GET"])
def get_self_tuning_mode_status():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='self_tuning_settings'")
        row = cur.fetchone()
        cur.close(); conn.close()
        settings = row[0] if row and row[0] else {"dry_run": True}
        return jsonify({"dry_run": settings.get("dry_run", True)})
    except Exception as e:
        return jsonify({"dry_run": True, "error": str(e)})

@app.route("/self-tuning-mode", methods=["POST"])
def set_self_tuning_mode():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        dry_run = bool(data.get("dry_run", True))
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_memory (key, value, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()", ("self_tuning_settings", json.dumps({"dry_run": dry_run})))
        conn.commit(); cur.close(); conn.close()
        return jsonify({"status": "saved", "dry_run": dry_run})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/rule-probe-status")
def rule_probe_status():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='rule_probe_state'")
        row1 = cur.fetchone()
        cur.execute("SELECT value FROM bot_memory WHERE key='rule_probe_results'")
        row2 = cur.fetchone()
        cur.close(); conn.close()
        return jsonify({
            "probe_state": row1[0] if row1 and row1[0] else {},
            "probe_results": row2[0] if row2 and row2[0] else {},
        })
    except Exception as e:
        return jsonify({"probe_state": {}, "probe_results": {}, "error": str(e)})

@app.route("/tuning-recommendations")
def tuning_recommendations():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='tuning_recommendations'")
        row = cur.fetchone()
        cur.close(); conn.close()
        recs = row[0] if row and row[0] else []
        recs = list(reversed(recs))[:15]
        return jsonify({"recommendations": recs})
    except Exception as e:
        return jsonify({"recommendations": [], "error": str(e)})

@app.route("/self-imposed-rules")
def self_imposed_rules():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='self_imposed_rules'")
        row = cur.fetchone()
        cur.close(); conn.close()
        rules = row[0] if row and row[0] else {}
        return jsonify({"rules": rules})
    except Exception as e:
        return jsonify({"rules": {}, "error": str(e)})

@app.route("/sl-review-results")
def sl_review_results():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='sl_review_results'")
        row = cur.fetchone()
        cur.close(); conn.close()
        results = row[0] if row and row[0] else []
        results = list(reversed(results))[:15]
        return jsonify({"results": results})
    except Exception as e:
        return jsonify({"results": [], "error": str(e)})

@app.route("/strategy-findings")
def strategy_findings():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='strategy_findings'")
        row = cur.fetchone()
        cur.close(); conn.close()
        findings = row[0] if row and row[0] else {}
        return jsonify({"findings": findings})
    except Exception as e:
        return jsonify({"findings": {}, "error": str(e)})

@app.route("/diagnostic-lessons")
def diagnostic_lessons():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='diagnostic_lessons'")
        row = cur.fetchone()
        cur.close(); conn.close()
        lessons = row[0] if row and row[0] else []
        lessons = list(reversed(lessons))[:20]
        return jsonify({"lessons": lessons})
    except Exception as e:
        return jsonify({"lessons": [], "error": str(e)})

@app.route("/paused-strategies")
def paused_strategies():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='paused_strategies'")
        row = cur.fetchone()
        cur.close(); conn.close()
        paused = row[0] if row and row[0] else {}
        return jsonify({"paused": paused})
    except Exception as e:
        return jsonify({"paused": {}, "error": str(e)})

@app.route("/resume-strategy", methods=["POST"])
def resume_strategy():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        strat = data.get("strategy")
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='paused_strategies'")
        row = cur.fetchone()
        paused = row[0] if row and row[0] else {}
        if strat in paused:
            del paused[strat]
            cur.execute("UPDATE bot_memory SET value=%s, updated_at=NOW() WHERE key='paused_strategies'", (json.dumps(paused),))
            conn.commit()
        cur.close(); conn.close()
        return jsonify({"status": "resumed", "strategy": strat})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/monitor-report")
def monitor_report():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='monitor_reports'")
        row = cur.fetchone()
        cur.close(); conn.close()
        reports = row[0] if row and row[0] else []
        latest = reports[-1] if reports else None
        return jsonify({"latest": latest, "total_reports": len(reports)})
    except Exception as e:
        return jsonify({"latest": None, "error": str(e)})

@app.route("/agent-performance")
def agent_performance():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='agent_memory'")
        row = cur.fetchone()
        cur.close(); conn.close()
        memory = row[0] if row and row[0] else {}

        all_agents = [
            {"name": "NEWS_AGENT", "role": "Gold sentiment analysis"},
            {"name": "MARKET_AGENT", "role": "SMC market structure"},
            {"name": "SMC_AGENT", "role": "ICT entry strategy"},
            {"name": "RISK_AGENT", "role": "Trade validation"},
            {"name": "ORCHESTRATOR", "role": "Coordinates all agents"},
            {"name": "MONITOR_AGENT", "role": "System health & auto-repair"},
            {"name": "VOLUME_AGENT", "role": "Volume confirmation"},
            {"name": "MTF_AGENT", "role": "Multi-timeframe confluence"},
            {"name": "TRADE_MANAGER_AGENT", "role": "Breakeven & trailing SL"},
            {"name": "CORRELATION_AGENT", "role": "DXY dollar correlation"},
            {"name": "WEEKLY_BIAS_AGENT", "role": "Weekly smart money bias"},
            {"name": "VOLATILITY_FILTER_AGENT", "role": "Open trap zone filter"},
            {"name": "PSYCHOLOGY_AGENT", "role": "Drawdown & mental state"},
            {"name": "MARKET_CONDITIONS_AGENT", "role": "Spread, void & session bias"},
            {"name": "POSITION_SCALING_AGENT", "role": "Partial position scaling"},
        ]

        agents = []
        for agent_info in all_agents:
            name = agent_info["name"]
            records = memory.get(name, [])
            completed = [r for r in records if r.get("outcome")]
            if not completed:
                agents.append({
                    "name": name, "role": agent_info["role"],
                    "trades": 0, "win_rate": 0, "avg_pnl": 0,
                    "status": "Learning — no trades yet"
                })
            else:
                wins = sum(1 for r in completed if r["outcome"] == "WIN")
                avg_pnl = sum(r["pnl"] for r in completed) / len(completed)
                wr = round(wins / len(completed) * 100, 1)
                agents.append({
                    "name": name, "role": agent_info["role"],
                    "trades": len(completed),
                    "wins": wins,
                    "losses": len(completed) - wins,
                    "win_rate": wr,
                    "avg_pnl": round(avg_pnl, 4),
                    "status": "Performing" if wr >= 50 else "Learning" if len(completed) < 10 else "Needs improvement"
                })
        return jsonify({"agents": agents})
    except Exception as e:
        return jsonify({"agents": [], "error": str(e)})

@app.route("/strategy-performance")
def strategy_performance():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("""
            SELECT market_conditions, pnl
            FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
        """)
        rows = cur.fetchall()
        cur.close(); conn.close()

        stats = {}
        for mc, pnl in rows:
            strat = (mc or {}).get("strategy", "unknown")
            if strat not in stats:
                stats[strat] = {"trades": 0, "wins": 0, "losses": 0, "total_pnl": 0.0}
            stats[strat]["trades"] += 1
            stats[strat]["total_pnl"] += pnl
            if pnl >= 0:
                stats[strat]["wins"] += 1
            else:
                stats[strat]["losses"] += 1

        result = []
        for strat, s in stats.items():
            win_rate = round(s["wins"] / s["trades"] * 100, 1) if s["trades"] > 0 else 0
            result.append({
                "strategy": strat,
                "trades": s["trades"],
                "wins": s["wins"],
                "losses": s["losses"],
                "win_rate": win_rate,
                "total_pnl": round(s["total_pnl"], 2),
            })
        result.sort(key=lambda x: x["total_pnl"], reverse=True)
        return jsonify({"strategies": result})
    except Exception as e:
        return jsonify({"strategies": [], "error": str(e)})

@app.route("/daily-summary")
def daily_summary():
    try:
        import psycopg2
        from datetime import datetime, timedelta
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()

        today = datetime.utcnow().date()
        week_start = today - timedelta(days=today.weekday())

        cur.execute("SELECT pnl FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL AND created_at::date = %s", (today,))
        today_trades = [r[0] for r in cur.fetchall()]

        cur.execute("SELECT pnl FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL AND created_at::date >= %s", (week_start,))
        week_trades = [r[0] for r in cur.fetchall()]

        cur.execute("SELECT MAX(pnl), MIN(pnl) FROM trades WHERE close_price IS NOT NULL AND pnl IS NOT NULL")
        best_worst = cur.fetchone()
        cur.close(); conn.close()

        return jsonify({
            "today_pnl":   round(sum(today_trades), 2),
            "today_trades":len(today_trades),
            "week_pnl":    round(sum(week_trades), 2),
            "week_trades": len(week_trades),
            "best_trade":  round(best_worst[0] or 0, 2),
            "worst_trade": round(best_worst[1] or 0, 2),
        })
    except Exception as e:
        return jsonify({"today_pnl":0,"week_pnl":0,"best_trade":0,"worst_trade":0,"today_trades":0,"week_trades":0})

@app.route("/chart-data")
def chart_data():
    try:
        import requests, os
        interval = request.args.get("interval", "5min")
        api_key  = os.environ.get("TWELVE_DATA_API_KEY", "")
        resp = requests.get(
            "https://api.twelvedata.com/time_series",
            params={"symbol":"XAU/USD","interval":interval,"outputsize":100,"apikey":api_key,"format":"JSON"},
            timeout=10
        )
        return jsonify(resp.json())
    except Exception as e:
        return jsonify({"error": str(e)})

@app.route("/live-pnl")
def live_pnl():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        cur.close(); conn.close()
        px = gold_price or 0

        SPREAD_POINTS = 25
        POINT_VALUE   = 0.01  # $ per point per 0.01 lot

        if row and row[0]:
            positions = []
            total_pnl = 0
            for p in row[0].values():
                qty   = p["qty"]
                entry = p["open_price"]
                side  = p["side"]
                sl    = p["stop_loss"]
                tp    = p["take_profit"]

                point_value  = (qty / 0.01) * POINT_VALUE
                spread_cost  = SPREAD_POINTS * point_value

                if side == "LONG":
                    points     = round((px - entry) * 100)
                    pnl_dollar = points * point_value - spread_cost
                    sl_points  = round((entry - sl) * 100)
                    tp_points  = round((tp - entry) * 100)
                    risk       = sl_points * point_value + spread_cost
                    reward     = tp_points * point_value - spread_cost
                else:
                    points     = round((entry - px) * 100)
                    pnl_dollar = points * point_value - spread_cost
                    sl_points  = round((sl - entry) * 100)
                    tp_points  = round((entry - tp) * 100)
                    risk       = sl_points * point_value + spread_cost
                    reward     = tp_points * point_value - spread_cost

                total_pnl += pnl_dollar
                positions.append({
                    "id":           p["id"],
                    "side":         side,
                    "entry":        round(entry, 2),
                    "current":      round(px, 2),
                    "qty":          round(qty, 4),
                    "points":       points,
                    "pnl_dollar":   round(pnl_dollar, 2),
                    "pnl_pct":      round((pnl_dollar / (entry * qty)) * 100, 3),
                    "spread_pts":   SPREAD_POINTS,
                    "spread_dollar":round(spread_cost, 2),
                    "point_value":  round(point_value, 4),
                    "sl":           round(sl, 2),
                    "tp":           round(tp, 2),
                    "sl_points":    sl_points,
                    "tp_points":    tp_points,
                    "risk_dollar":  round(risk, 2),
                    "reward_dollar":round(reward, 2),
                    "rr":           round(reward / risk, 2) if risk > 0 else 0,
                    "open_time":    p["open_time"],
                })
            return jsonify({
                "positions":  positions,
                "total_pnl":  round(total_pnl, 2),
                "gold_price": round(px, 2),
                "open_times": {p["id"]: p["open_time"] for p in row[0].values()}
            })
        return jsonify({"positions": [], "total_pnl": 0, "gold_price": round(px, 2)})
    except Exception as e:
        return jsonify({"error": str(e), "positions": [], "total_pnl": 0})

@app.route("/positions-data")
def positions_data():
    """Direct DB read for open positions - no broker memory involved."""
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='open_positions'")
        row = cur.fetchone()
        cur.close(); conn.close()
        px = gold_price or 0
        if row and row[0]:
            positions = [
                {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                 "side": p["side"], "qty": round(p["qty"],8),
                 "open_price": p["open_price"], "current_px": round(px,2),
                 "stop_loss": round(p["stop_loss"],2),
                 "take_profit": round(p["take_profit"],2),
                 "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                for p in row[0].values()]
            return jsonify({"positions": positions, "count": len(positions)})
        return jsonify({"positions": [], "count": 0})
    except Exception as e:
        return jsonify({"error": str(e), "positions": [], "count": 0})

@app.route("/api/debug")
def api_debug():
    try:
        from database import load_memory
        db_open = load_memory("open_positions", {})
        return jsonify({"db_open": db_open, "broker_positions": len(broker.positions), "gold_price": gold_price})
    except Exception as e:
        return jsonify({"error": str(e)})

@app.route("/api/status")
def api():
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    report = broker.status_report()
    try:
        from database import load_memory
        db_open = load_memory("open_positions", {})
        if db_open:
            px = gold_price or 0
            report["open_positions"] = [
                {"id": p["id"], "symbol": p.get("symbol","GOLD"),
                 "side": p["side"], "qty": round(p["qty"],8),
                 "open_price": p["open_price"], "current_px": round(px,2),
                 "stop_loss": round(p["stop_loss"],2),
                 "take_profit": round(p["take_profit"],2),
                 "unrealized": round((px-p["open_price"])*p["qty"] if p["side"]=="LONG" else (p["open_price"]-px)*p["qty"],2)}
                for p in db_open.values()]
    except Exception as e:
        print(f"[API] open_positions error: {e}")
    return jsonify(report)



# ─────────────────────────────────────────────
#  TradingView POC 5min Webhook
#  TradingView alert message format (JSON):
#  {"action": "buy", "price": 3345.50, "poc": 3340.00}
#  {"action": "sell", "price": 3338.20, "poc": 3340.00}
# ─────────────────────────────────────────────
@app.route("/webhook/tv-poc", methods=["POST"])
def tv_poc_webhook():
    try:
        # Verify webhook secret
        secret = request.args.get("secret", "")
        expected = os.environ.get("WEBHOOK_SECRET", "sameer-poc-2026")
        if secret != expected:
            return jsonify({"error": "unauthorized"}), 401

        data   = request.get_json(force=True)
        action = data.get("action", "").lower()   # "buy" or "sell"
        price  = float(data.get("price", 0))
        poc    = float(data.get("poc", 0))

        if action not in ("buy", "sell"):
            return jsonify({"error": "invalid action"}), 400
        if price <= 0:
            return jsonify({"error": "invalid price"}), 400

        print(f"\n[TV_POC WEBHOOK] {datetime.now().strftime('%H:%M:%S')} | action={action} | price=${price:,.2f} | poc=${poc:,.2f}")

        # Import here to avoid circular imports
        from strategies.tv_poc_5m_strategy import TVPoc5mStrategy
        from database import save_memory, load_memory
        from brain import BotBrain
        from news_guard import safe_to_trade

        # News guard check
        safe, reason = safe_to_trade()
        if not safe:
            print(f"  [TV_POC] ⛔ Blocked by news guard: {reason}")
            return jsonify({"status": "blocked", "reason": reason}), 200

        # Check if position already open
        any_open = any(
            p.symbol == "GOLD"
            for p in broker.positions.values()
        )
        db_open = load_memory("open_positions", {})
        if any_open or db_open:
            print(f"  [TV_POC] ⛔ Position already open — skipping")
            return jsonify({"status": "skipped", "reason": "position already open"}), 200

        # Get regime
        try:
            from regime_detector import detect_regime
            regime = detect_regime()["regime"]
        except Exception:
            regime = "UNKNOWN"

        brain = BotBrain()
        strat = TVPoc5mStrategy(broker, brain, save_memory)

        if action == "buy":
            result = strat.execute_buy(price, poc, regime)
        else:
            result = strat.execute_sell(price, poc, regime)

        return jsonify({"status": "ok", "result": result}), 200

    except Exception as e:
        import traceback
        print(f"  [TV_POC WEBHOOK] Error: {e}")
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500

@app.route("/settings/lot-size", methods=["POST"])
def set_lot_size():
    try:
        import psycopg2, json
        data = request.get_json(force=True)
        lot = float(data.get("lot_size", 0.02))
        if lot < 0.01 or lot > 1.0:
            return jsonify({"error": "Lot size must be between 0.01 and 1.0"}), 400
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_memory (key, value, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()", ("user_settings", json.dumps({"lot_size": lot})))
        conn.commit(); cur.close(); conn.close()
        print(f"[Settings] Lot size updated to {lot}")
        return jsonify({"status": "saved", "lot_size": lot})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/settings/lot-size", methods=["GET"])
def get_lot_size():
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT value FROM bot_memory WHERE key='user_settings'")
        row = cur.fetchone()
        cur.close(); conn.close()
        if row and row[0]:
            return jsonify({"lot_size": row[0].get("lot_size", 0.02)})
        return jsonify({"lot_size": 0.02})
    except Exception as e:
        return jsonify({"lot_size": 0.02})

@app.route("/clear-positions", methods=["POST"])
def clear_positions():
    if not session.get("authenticated"):
        return redirect("/")
    try:
        from database import save_memory
        save_memory("open_positions", {})
        # Also clear broker memory
        broker.positions.clear()
        print("[Admin] Positions manually cleared")
        return jsonify({"status": "cleared"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
# force redeploy Mon Jun 29 17:23:26 IST 2026

if __name__=="__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n  Gold Trading Dashboard → http://0.0.0.0:{port}\n")
    app.run(host="0.0.0.0", port=port, debug=False)
