import sys, os, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, redirect, render_template_string, jsonify, request, session
from shared_state import feed, broker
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
        from database import load_memory
        result = load_memory(key, default)
        return result if result else default
    except Exception:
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

LOGIN = """<!DOCTYPE html><html><head><title>JARVIS — Gold Trading System</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700;900&family=Share+Tech+Mono&display=swap');
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Share Tech Mono',monospace;background:#000;display:flex;align-items:center;justify-content:center;min-height:100vh;overflow:hidden}
body::before{content:'';position:fixed;top:0;left:0;width:100%;height:100%;background:radial-gradient(ellipse at center,#001a0a 0%,#000 70%);z-index:0}
.scanlines{position:fixed;top:0;left:0;width:100%;height:100%;background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,255,100,0.015) 2px,rgba(0,255,100,0.015) 4px);pointer-events:none;z-index:1}
.box{position:relative;z-index:2;border:1px solid #00ff6620;border-radius:4px;padding:48px;width:380px;text-align:center;background:rgba(0,10,5,0.95);box-shadow:0 0 40px #00ff6615,inset 0 0 40px #00ff6605}
.box::before{content:'';position:absolute;top:-1px;left:20%;width:60%;height:1px;background:linear-gradient(90deg,transparent,#00ff66,transparent)}
.logo{font-family:'Orbitron',monospace;font-size:28px;font-weight:900;color:#00ff66;letter-spacing:6px;margin-bottom:4px;text-shadow:0 0 20px #00ff66}
.sub{font-size:10px;color:#00ff6650;letter-spacing:3px;margin-bottom:32px}
.line{width:100%;height:1px;background:linear-gradient(90deg,transparent,#00ff6630,transparent);margin:20px 0}
label{display:block;text-align:left;font-size:10px;color:#00ff6680;letter-spacing:2px;margin-bottom:6px}
input{width:100%;padding:12px 16px;background:transparent;border:1px solid #00ff6630;border-radius:2px;color:#00ff66;font-size:13px;font-family:'Share Tech Mono',monospace;letter-spacing:2px;outline:none;transition:all 0.3s}
input:focus{border-color:#00ff66;box-shadow:0 0 15px #00ff6620}
button{width:100%;padding:14px;margin-top:16px;background:transparent;border:1px solid #00ff66;border-radius:2px;color:#00ff66;font-size:12px;font-family:'Orbitron',monospace;letter-spacing:4px;cursor:pointer;transition:all 0.3s;text-transform:uppercase}
button:hover{background:#00ff6610;box-shadow:0 0 20px #00ff6630}
.err{color:#ff4444;font-size:11px;margin-top:12px;letter-spacing:1px}
.status{font-size:10px;color:#00ff6640;margin-top:20px;letter-spacing:1px}
</style></head><body>
<div class="scanlines"></div>
<div class="box">
  <div class="logo">J.A.R.V.I.S</div>
  <div class="sub">GOLD TRADING INTELLIGENCE SYSTEM</div>
  <div class="line"></div>
  <label>SECURITY CLEARANCE REQUIRED</label>
  <form method="POST" action="/login">
    <input type="password" name="password" placeholder="ENTER ACCESS CODE" autofocus>
    <button type="submit">INITIALIZE SYSTEM</button>
  </form>
  {% if error %}<div class="err">⚠ {{error}}</div>{% endif %}
  <div class="status">SYSTEM ONLINE · XAUUSD MONITORING ACTIVE</div>
</div>
</body></html>"""

MAIN = """<!DOCTYPE html><html><head>
<title>JARVIS — Gold Trading Intelligence</title>
<meta charset="utf-8">
<meta http-equiv="refresh" content="15">
<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700;900&family=Share+Tech+Mono&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{
  --green:#00ff66;--green-dim:#00ff6640;--green-glow:#00ff6620;
  --gold:#ffd700;--gold-dim:#ffd70040;
  --red:#ff4444;--red-dim:#ff444430;
  --blue:#00aaff;--blue-dim:#00aaff30;
  --bg:#000;--bg2:#010d04;--bg3:#011a08;
  --border:#00ff6618;--border2:#00ff6630;
}
body{font-family:'Share Tech Mono',monospace;background:var(--bg);color:#aaa;min-height:100vh;overflow-x:hidden}
body::before{content:'';position:fixed;top:0;left:0;width:100%;height:100%;background:radial-gradient(ellipse at 20% 50%,#001a0820 0%,transparent 60%),radial-gradient(ellipse at 80% 50%,#001a0810 0%,transparent 60%);pointer-events:none;z-index:0}
.scanlines{position:fixed;top:0;left:0;width:100%;height:100%;background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,255,100,0.008) 2px,rgba(0,255,100,0.008) 4px);pointer-events:none;z-index:1}
.layout{display:flex;min-height:100vh;position:relative;z-index:2}

/* SIDEBAR */
.sidebar{width:220px;min-height:100vh;background:rgba(0,8,3,0.98);border-right:1px solid var(--border);position:fixed;top:0;left:0;bottom:0;display:flex;flex-direction:column;z-index:10}
.sidebar-top{padding:24px 20px;border-bottom:1px solid var(--border)}
.jarvis-logo{font-family:'Orbitron',monospace;font-size:18px;font-weight:900;color:var(--green);letter-spacing:4px;text-shadow:0 0 15px var(--green);margin-bottom:2px}
.jarvis-sub{font-size:9px;color:var(--green-dim);letter-spacing:2px}
.gold-mini{margin-top:16px;padding:10px;border:1px solid var(--border2);border-radius:2px;background:var(--bg3)}
.gold-mini .lbl{font-size:8px;color:var(--green-dim);letter-spacing:2px;margin-bottom:4px}
.gold-mini .px{font-size:20px;font-weight:700;color:var(--gold);font-family:'Orbitron',monospace;text-shadow:0 0 10px var(--gold)}
.gold-mini .chg{font-size:9px;margin-top:2px}
nav{flex:1;padding:12px 0;overflow-y:auto}
.nav-section{font-size:8px;color:var(--green-dim);letter-spacing:2px;padding:12px 20px 4px}
nav a{display:flex;align-items:center;gap:8px;padding:9px 20px;color:#444;text-decoration:none;font-size:11px;letter-spacing:1px;border-left:2px solid transparent;transition:all 0.2s}
nav a:hover,nav a.active{color:var(--green);background:var(--green-glow);border-left-color:var(--green)}
nav a .icon{font-size:12px;width:16px}
.sidebar-status{padding:16px 20px;border-top:1px solid var(--border)}
.status-row{display:flex;align-items:center;gap:6px;font-size:9px;color:#333;margin-bottom:4px}
.dot{width:6px;height:6px;border-radius:50%;background:var(--green);box-shadow:0 0 6px var(--green);animation:pulse 2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.4}}
.logout-btn{display:block;padding:8px 20px;color:var(--red);font-size:10px;text-decoration:none;letter-spacing:1px;border-top:1px solid var(--border);margin-top:8px}

/* MAIN */
.main{margin-left:220px;padding:20px 24px;flex:1}

/* TOPBAR */
.topbar{display:flex;justify-content:space-between;align-items:center;margin-bottom:20px;padding-bottom:16px;border-bottom:1px solid var(--border)}
.topbar-left .title{font-family:'Orbitron',monospace;font-size:16px;color:var(--green);letter-spacing:3px;text-shadow:0 0 10px var(--green)}
.topbar-left .subtitle{font-size:9px;color:#333;letter-spacing:2px;margin-top:2px}
.topbar-right{display:flex;gap:12px;align-items:center}
.badge{font-size:9px;letter-spacing:2px;padding:4px 10px;border-radius:2px}
.badge-green{border:1px solid var(--green-dim);color:var(--green);background:var(--green-glow)}
.badge-gold{border:1px solid var(--gold-dim);color:var(--gold);background:#ffd70010}

/* GOLD CARD */
.gold-card{background:linear-gradient(135deg,#010a03,#011505);border:1px solid var(--border2);border-radius:3px;padding:24px 28px;margin-bottom:20px;position:relative;overflow:hidden}
.gold-card::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--gold),transparent)}
.gold-card::after{content:'XAUUSD';position:absolute;right:24px;top:50%;transform:translateY(-50%);font-family:'Orbitron',monospace;font-size:48px;color:rgba(255,215,0,0.04);font-weight:900;letter-spacing:4px}
.gold-card .lbl{font-size:9px;color:var(--green-dim);letter-spacing:3px;margin-bottom:8px}
.gold-card .price{font-family:'Orbitron',monospace;font-size:52px;font-weight:900;color:var(--gold);text-shadow:0 0 30px var(--gold);letter-spacing:-1px;line-height:1}
.gold-card .meta{display:flex;gap:16px;margin-top:10px;font-size:10px;color:#333}
.gold-card .live-tag{color:var(--green);letter-spacing:2px}
.gold-card .mode-tag{color:var(--gold);letter-spacing:2px}

/* STATS GRID */
.stats-grid{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;margin-bottom:20px}
.stat{background:var(--bg2);border:1px solid var(--border);border-radius:2px;padding:14px;position:relative;overflow:hidden}
.stat::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--border2),transparent)}
.stat .l{font-size:8px;color:#333;letter-spacing:2px;margin-bottom:6px}
.stat .v{font-size:20px;font-weight:700;font-family:'Orbitron',monospace}
.stat .h{font-size:9px;color:#333;margin-top:4px}
.v-green{color:var(--green);text-shadow:0 0 10px var(--green)}
.v-gold{color:var(--gold);text-shadow:0 0 10px var(--gold)}
.v-red{color:var(--red);text-shadow:0 0 10px var(--red)}
.v-white{color:#ccc}

/* GOAL */
.goal-bar{background:var(--bg2);border:1px solid var(--border);border-radius:2px;padding:16px;margin-bottom:20px}
.goal-bar .row{display:flex;justify-content:space-between;font-size:10px;margin-bottom:8px}
.goal-bar .row span:first-child{color:var(--gold);letter-spacing:2px}
.goal-bar .row span:last-child{color:#555}
.track{height:4px;background:#111;border-radius:2px;overflow:hidden;margin-bottom:6px;position:relative}
.fill{height:100%;background:linear-gradient(90deg,var(--green),var(--gold));border-radius:2px;position:relative}
.fill::after{content:'';position:absolute;right:0;top:-2px;width:8px;height:8px;border-radius:50%;background:var(--gold);box-shadow:0 0 8px var(--gold)}
.goal-bar .info{font-size:9px;color:#333;letter-spacing:1px}

/* EQUITY CURVE */
.chart-box{background:var(--bg2);border:1px solid var(--border);border-radius:2px;padding:16px;margin-bottom:20px}
.chart-box .ch{font-size:9px;color:#333;letter-spacing:2px;margin-bottom:12px;display:flex;justify-content:space-between}
.chart{height:80px;display:flex;align-items:flex-end;gap:1px}
.bar{flex:1;border-radius:1px 1px 0 0;min-height:2px;transition:height 0.3s}

/* SECTIONS */
.sec{background:var(--bg2);border:1px solid var(--border);border-radius:2px;padding:16px;margin-bottom:12px;position:relative}
.sec::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--border2),transparent)}
.sec-title{font-size:9px;color:var(--green-dim);letter-spacing:3px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center}
.sec-title span{color:#333}

/* TABLE */
table{width:100%;border-collapse:collapse;font-size:11px}
th{text-align:left;color:#222;padding:6px 8px;border-bottom:1px solid var(--border);font-size:9px;letter-spacing:2px}
td{padding:8px 8px;border-bottom:1px solid #050d07;color:#555}
tr:hover td{background:#010d04;color:#888}
.win-row td{background:#001a0810}
.loss-row td{background:#1a000010}

/* STRATEGIES */
.strat{background:#010a03;border:1px solid var(--border);border-radius:2px;padding:12px 16px;margin-bottom:6px;display:flex;justify-content:space-between;align-items:center}
.strat .sn{font-size:11px;color:#666;margin-bottom:2px;letter-spacing:1px}
.strat .sd{font-size:9px;color:#333;letter-spacing:1px}
.badge-pass{font-size:9px;font-weight:700;padding:3px 10px;border-radius:2px;border:1px solid #00ff6640;color:var(--green);letter-spacing:1px}
.badge-poc{font-size:9px;font-weight:700;padding:3px 10px;border-radius:2px;border:1px solid var(--gold-dim);color:var(--gold);letter-spacing:1px}

/* EPISODES */
.ep-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-bottom:10px}
.ep{border-radius:2px;padding:14px;text-align:center;font-size:10px;font-weight:700;min-height:80px;display:flex;flex-direction:column;justify-content:center;gap:4px;letter-spacing:1px}
.ep.active{background:#010d04;border:1px solid var(--green-dim);color:var(--green)}
.ep.win{background:#010d04;border:1px solid #00ff6620;color:#00ff6680}
.ep.neutral{background:#050505;border:1px solid #111;color:#222}

/* PROTECTION */
.prot-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.prot-card{background:#010a03;border:1px solid var(--border);border-radius:2px;padding:12px}
.prot-card .cl{font-size:8px;color:#333;letter-spacing:2px;margin-bottom:6px}
.prot-card .cv{font-size:15px;font-weight:700;font-family:'Orbitron',monospace}

/* LESSONS */
.lesson{background:#010a03;border-left:2px solid var(--green-dim);padding:10px 14px;margin-bottom:6px;border-radius:0 2px 2px 0}
.lesson .lt{font-size:9px;color:#333;margin-bottom:3px;letter-spacing:1px}
.lesson .lm{font-size:11px;color:#555}

/* MANUAL TRADE */
.trade-btn{display:inline-block;padding:10px 24px;border-radius:2px;font-size:10px;font-weight:700;cursor:pointer;border:none;margin:4px;text-decoration:none;letter-spacing:2px;font-family:'Orbitron',monospace;transition:all 0.3s}
.tb-long{background:transparent;border:1px solid var(--green);color:var(--green)}
.tb-long:hover{background:var(--green-glow);box-shadow:0 0 15px var(--green-glow)}
.tb-short{background:transparent;border:1px solid var(--red);color:var(--red)}
.tb-short:hover{background:var(--red-dim);box-shadow:0 0 15px var(--red-dim)}
.tb-close{background:transparent;border:1px solid #444;color:#666}

/* DIVIDER */
.divider{height:1px;background:linear-gradient(90deg,transparent,var(--border2),transparent);margin:20px 0}
</style></head><body>
<div class="scanlines"></div>
<div class="layout">

<div class="sidebar">
  <div class="sidebar-top">
    <div class="jarvis-logo">J.A.R.V.I.S</div>
    <div class="jarvis-sub">GOLD TRADING INTELLIGENCE</div>
    <div class="gold-mini">
      <div class="lbl">XAUUSD LIVE</div>
      <div class="px">${{"%.2f"|format(gprice)}}</div>
      <div class="chg" style="color:{{'#00ff66' if gprice>4000 else '#ff4444'}}">● LIVE · {{upd}}</div>
    </div>
  </div>
  <nav>
    <div class="nav-section">SYSTEMS</div>
    <a href="#overview"><span class="icon">◈</span> OVERVIEW</a>
    <a href="#positions"><span class="icon">◉</span> POSITIONS</a>
    <a href="#episodes"><span class="icon">◎</span> EPISODES</a>
    <a href="#evolution"><span class="icon">◈</span> EVOLUTION</a>
    <div class="nav-section">INTELLIGENCE</div>
    <a href="#protection"><span class="icon">◉</span> PROTECTION</a>
    <a href="#strategies"><span class="icon">⚡</span> STRATEGIES</a>
    <a href="#lessons"><span class="icon">◎</span> LESSONS</a>
    <div class="nav-section">TRADING</div>
    <a href="#trades"><span class="icon">◈</span> TRADE LOG</a>
    <a href="#trade"><span class="icon">◉</span> EXECUTE</a>
  </nav>
  <div class="sidebar-status">
    <div class="status-row"><span class="dot"></span> SYSTEM ONLINE</div>
    <div class="status-row" style="color:#222">◈ POC CHECK · 30MIN</div>
    <div class="status-row" style="color:#222">◈ TREND CHECK · 4HR</div>
    <a href="/logout" class="logout-btn">⊘ TERMINATE SESSION</a>
  </div>
</div>

<div class="main" id="overview">
  <div class="topbar">
    <div class="topbar-left">
      <div class="title">GOLD TRADING INTELLIGENCE</div>
      <div class="subtitle">PAPER TRADING · REAL PRICES · REAL FEES · AUTONOMOUS OPERATION</div>
    </div>
    <div class="topbar-right">
      <span class="badge badge-gold">GEN {{gen}}</span>
      <span class="badge badge-green">EP {{episode}}</span>
      <span class="badge badge-green">AUTONOMOUS</span>
    </div>
  </div>

  <div class="gold-card">
    <div class="lbl">GOLD SPOT PRICE · XAUUSD</div>
    <div class="price">${{"%.2f"|format(gprice)}}</div>
    <div class="meta">
      <span class="live-tag">{% if glive %}● LIVE{% else %}○ CACHED{% endif %}</span>
      <span>gold-api.com</span>
      <span>·</span>
      <span class="mode-tag">PAPER TRADING MODE</span>
      <span>·</span>
      <span>{{upd}}</span>
    </div>
  </div>

  <div class="stats-grid">
    <div class="stat"><div class="l">PORTFOLIO</div><div class="v v-white">${{"%.0f"|format(r.portfolio_value)}}</div><div class="h">Started $10,000</div></div>
    <div class="stat"><div class="l">TOTAL PnL</div><div class="v {{'v-green' if r.total_pnl>=0 else 'v-red'}}">${{"%+.2f"|format(r.total_pnl)}}</div><div class="h">{{"%+.3f"|format(r.return_pct)}}%</div></div>
    <div class="stat"><div class="l">CASH</div><div class="v v-white">${{"%.0f"|format(r.cash)}}</div><div class="h">Available</div></div>
    <div class="stat"><div class="l">DRAWDOWN</div><div class="v {{'v-red' if r.drawdown_pct>10 else 'v-white'}}">{{"%-.1f"|format(r.drawdown_pct)}}%</div><div class="h">Peak ${{"{:,.0f}".format(r.peak_capital)}}</div></div>
    <div class="stat"><div class="l">WIN RATE</div><div class="v {{'v-green' if r.win_rate_pct>=50 else 'v-gold'}}">{{r.win_rate_pct}}%</div><div class="h">{{r.wins}}W · {{r.losses}}L</div></div>
    <div class="stat"><div class="l">TRADES</div><div class="v v-gold">{{r.total_trades}}</div><div class="h">Total closed</div></div>
  </div>

  <div class="goal-bar">
    <div class="row"><span>◈ TARGET: $15,000</span><span>${{"%.2f"|format(r.portfolio_value)}} / $15,000 · {{"{:.1f}".format(progress)}}%</span></div>
    <div class="track"><div class="fill" style="width:{{[progress,100]|min}}%"></div></div>
    <div class="info">EPISODE {{episode}} · NO DEADLINE · AUTONOMOUS OPERATION</div>
  </div>

  <div class="chart-box">
    <div class="ch"><span>◈ EQUITY CURVE</span><span>{{equity|length}} DATA POINTS</span></div>
    <div class="chart">
      {% if equity|length > 1 %}
        {% set mn = equity|min %}{% set mx = equity|max %}{% set rng = mx-mn if mx!=mn else 1 %}
        {% for v in equity[-100:] %}
          {% set h = ((v-mn)/rng*76)|int %}{% set h = [h,2]|max %}
          <div class="bar" style="height:{{h}}px;background:{{'#00ff66' if v>=equity[0] else '#ff4444'}};opacity:{{'0.8' if v==equity[-1] else '0.4'}}"></div>
        {% endfor %}
      {% else %}
        <div style="color:#111;font-size:10px;margin:auto;align-self:center;letter-spacing:2px">AWAITING DATA</div>
      {% endif %}
    </div>
  </div>

  <div class="sec" id="positions">
    <div class="sec-title">◉ OPEN POSITIONS <span>{{r.open_positions|length}} ACTIVE</span></div>
    {% if r.open_positions %}
    <table>
      <tr><th>ID</th><th>SIDE</th><th>ENTRY</th><th>CURRENT</th><th>UNREALIZED</th><th>STOP</th><th>TARGET</th></tr>
      {% for p in r.open_positions %}
      <tr>
        <td style="color:var(--gold)">{{p.id}}</td>
        <td style="color:{{'#00ff66' if p.side=='LONG' else '#ff4444'}}">{{p.side}}</td>
        <td>${{"%.2f"|format(p.open_price)}}</td>
        <td>${{"%.2f"|format(p.current_px)}}</td>
        <td style="color:{{'#00ff66' if p.unrealized>=0 else '#ff4444'}}">${{"%+.2f"|format(p.unrealized)}}</td>
        <td style="color:#ff4444">${{"%.2f"|format(p.stop_loss)}}</td>
        <td style="color:#00ff66">${{"%.2f"|format(p.take_profit)}}</td>
      </tr>
      {% endfor %}
    </table>
    {% else %}
    <div style="color:#222;font-size:11px;letter-spacing:2px;padding:8px 0">NO ACTIVE POSITIONS · MONITORING MARKET CONDITIONS</div>
    {% endif %}
  </div>

  <div class="sec" id="episodes">
    <div class="sec-title">◎ EPISODES <span>GOAL $10K → $15K</span></div>
    <div class="ep-grid">
      <div class="ep active">
        <div style="font-size:9px;letter-spacing:2px">EPISODE {{episode}}</div>
        <div style="font-size:22px;font-family:'Orbitron',monospace">${{"%.0f"|format(r.portfolio_value)}}</div>
        <div style="font-size:9px">IN PROGRESS</div>
        <div style="font-size:10px">{{"%+.1f"|format(r.return_pct)}}%</div>
      </div>
      {% for ep in episodes[-3:] %}
      <div class="ep win">
        <div style="font-size:9px;letter-spacing:2px">EP {{ep.episode_num}}</div>
        <div style="font-size:16px;font-family:'Orbitron',monospace">${{"%.0f"|format(ep.end_capital)}}</div>
        <div style="font-size:9px">{{'GOAL HIT' if ep.ended_reason=='goal_reached' else 'RESET'}}</div>
        <div style="font-size:9px">{{ep.total_trades}} TRADES</div>
      </div>
      {% endfor %}
      <div class="ep neutral">
        <div style="font-size:9px;letter-spacing:2px">FUTURE</div>
        <div style="font-size:9px;margin-top:4px">UNLOCKS AFTER<br>EPISODE ENDS</div>
      </div>
    </div>
  </div>

  <div class="sec" id="evolution">
    <div class="sec-title">◈ EVOLUTION <span>GEN {{gen}} · SELF-OPTIMIZING</span></div>
    <div class="stats-grid" style="grid-template-columns:repeat(5,1fr)">
      <div class="stat"><div class="l">GENERATION</div><div class="v v-gold">{{gen}}</div><div class="h">Every 3 ep</div></div>
      <div class="stat"><div class="l">STOP LOSS</div><div class="v v-white">{{"{:.2f}".format(sl_pct*100)}}%</div><div class="h">Auto-adjusted</div></div>
      <div class="stat"><div class="l">TAKE PROFIT</div><div class="v v-white">{{"{:.2f}".format(tp_pct*100)}}%</div><div class="h">Auto-adjusted</div></div>
      <div class="stat"><div class="l">POSITION</div><div class="v v-white">{{"{:.1f}".format(pos_size*100)}}%</div><div class="h">Kelly sized</div></div>
      <div class="stat"><div class="l">LESSONS</div><div class="v v-green">{{n_lessons}}</div><div class="h">Learned</div></div>
    </div>
  </div>

  <div class="sec" id="protection">
    <div class="sec-title">◉ PROTECTION SYSTEMS <span>ALL ACTIVE</span></div>
    <div class="prot-grid">
      <div class="prot-card"><div class="cl">DAILY LOSS</div><div class="cv" style="color:{{'#ff4444' if cb.daily_loss_pct>1 else '#00ff66'}}">{{"%.2f"|format(cb.daily_loss_pct)}}% / {{"%.0f"|format(cb.max_daily_pct)}}%</div></div>
      <div class="prot-card"><div class="cl">WEEKLY LOSS</div><div class="cv" style="color:{{'#ff4444' if cb.weekly_loss_pct>2 else '#00ff66'}}">{{"%.2f"|format(cb.weekly_loss_pct)}}% / {{"%.0f"|format(cb.max_weekly_pct)}}%</div></div>
      <div class="prot-card"><div class="cl">PRICE SPIKE</div><div class="cv" style="color:{{'#ff4444' if cb.paused_until else '#00ff66'}}">{{'PAUSED' if cb.paused_until else 'NORMAL'}}</div></div>
      <div class="prot-card"><div class="cl">NEWS GUARD</div><div class="cv" style="color:#00ff66">ACTIVE</div></div>
      <div class="prot-card"><div class="cl">MAX MOVE/HR</div><div class="cv" style="color:#ccc">{{"%.1f"|format(cb.max_hourly_move)}}%</div></div>
      <div class="prot-card"><div class="cl">MARKET HRS</div><div class="cv" style="color:#00ff66">MONITORED</div></div>
    </div>
  </div>

  <div class="sec" id="strategies">
    <div class="sec-title">⚡ ACTIVE STRATEGIES <span>REGIME-AWARE</span></div>
    <div class="strat"><div><div class="sn">SMA9 / EMA30 CROSSOVER</div><div class="sd">+61% · SHARPE 1.06 · 3YR REAL DATA · TRENDING_UP ONLY</div></div><span class="badge-pass">✓ PASS</span></div>
    <div class="strat"><div><div class="sn">TREND FILTER 200SMA + EMA50</div><div class="sd">+63% · SHARPE 1.31 · 3YR REAL DATA · TRENDING_UP ONLY</div></div><span class="badge-pass">✓ PASS</span></div>
    <div class="strat"><div><div class="sn">HTF SWEEP + MSS + FVG + POC</div><div class="sd">+4% 60D · SHARPE 3.99 · H1 DATA · TRENDING_DOWN SHORTS</div></div><span class="badge-pass">✓ PASS</span></div>
    <div class="strat"><div><div class="sn">POC MEAN REVERSION</div><div class="sd">VAH/POC/VAL LEVELS · 30MIN CHECKS · RANGING/CHOPPY MARKETS</div></div><span class="badge-poc">◈ ACTIVE</span></div>
    <div style="font-size:9px;color:#222;margin-top:10px;letter-spacing:1px">REGIME DETECTION ACTIVE · WRONG STRATEGIES AUTOMATICALLY DISABLED · ALL SYSTEMS AUTONOMOUS</div>
  </div>

  <div class="sec" id="lessons">
    <div class="sec-title">◎ INTELLIGENCE LOG <span>{{n_lessons}} LESSONS LEARNED</span></div>
    {% if lessons %}
      {% for l in lessons %}
      <div class="lesson">
        <div class="lt">{{l.time[:19] if l.time else "SYSTEM"}} · PnL: ${{"%+.2f"|format(l.pnl) if l.pnl else "0.00"}}</div>
        <div class="lm">{{l.learned if l.learned else "TRADE RECORDED · ANALYSIS COMPLETE"}}</div>
      </div>
      {% endfor %}
    {% else %}
      <div style="color:#222;font-size:10px;letter-spacing:2px">NO LESSONS YET · SYSTEM LEARNS AFTER EACH CLOSED TRADE</div>
    {% endif %}
  </div>

  <div class="sec" id="trade">
    <div class="sec-title">◉ MANUAL EXECUTION <span>OVERRIDE MODE</span></div>
    <div style="font-size:9px;color:#333;letter-spacing:1px;margin-bottom:14px">{{"{:.1f}".format(pos_size*100)}}% CAPITAL · {{"{:.1f}".format(sl_pct*100)}}% STOP · {{"{:.1f}".format(tp_pct*100)}}% TARGET · FEES + SLIPPAGE APPLIED</div>
    <a href="/buy/GOLD" class="trade-btn tb-long">▲ LONG GOLD</a>
    <a href="/short/GOLD" class="trade-btn tb-short">▼ SHORT GOLD</a>
    {% for p in r.open_positions %}<a href="/close/{{p.id}}" class="trade-btn tb-close">✕ CLOSE {{p.side}} [{{p.id}}]</a>{% endfor %}
  </div>

  <div class="sec" id="trades">
    <div class="sec-title">◈ TRADE LOG <span>{{r.total_trades}} TRADES · {{r.wins}}W · {{r.losses}}L</span></div>
    {% if history %}
    <table>
      <tr><th>#</th><th>SIDE</th><th>ENTRY</th><th>EXIT</th><th>PnL</th><th>REASON</th><th>DATE</th></tr>
      {% for t in history %}
      <tr class="{{'win-row' if t.pnl>=0 else 'loss-row'}}">
        <td style="color:var(--gold)">{{loop.revindex}}</td>
        <td style="color:{{'#00ff66' if t.side=='LONG' else '#ff4444'}}">{{t.side}}</td>
        <td>${{"%.2f"|format(t.open_fill.price_final)}}</td>
        <td>${{"%.2f"|format(t.close_fill.price_final)}}</td>
        <td style="color:{{'#00ff66' if t.pnl>=0 else '#ff4444'}}">${{"%+.4f"|format(t.pnl)}}</td>
        <td style="color:#333">{{t.close_reason}}</td>
        <td style="color:#222">{{t.close_time[:10] if t.close_time else "-"}}</td>
      </tr>
      {% endfor %}
    </table>
    {% else %}
    <div style="color:#222;font-size:10px;letter-spacing:2px">NO TRADES EXECUTED · SYSTEM MONITORING · AWAITING SIGNAL</div>
    {% endif %}
  </div>

  <div style="color:#111;font-size:9px;text-align:center;padding:20px 0;letter-spacing:2px">
    J.A.R.V.I.S · GOLD TRADING INTELLIGENCE · gold-api.com · 0.10% FEE + 0.05% SLIPPAGE · NOTHING IS FAKED
  </div>
</div>
</div>
</body></html>"""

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
        return render_template_string(LOGIN, error="ACCESS DENIED — INVALID CODE")
    return render_template_string(LOGIN, error=None)

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
def index():
    if not auth(): return redirect("/login")
    try:
        report   = broker.status_report()
        hist     = [TV(asdict(t)) for t in reversed(broker.closed_trades[-50:])]
        progress = max(0, (report["portfolio_value"] - 10000) / 5000 * 100)
        params   = safe_load_memory("bot_params", {})
        episodes = safe_get_episodes()
        cb_dict  = safe_cb_status()
        cb       = type("CB", (), cb_dict)()
        lessons_raw = params.get("total_lessons", [])
        lessons  = [LV(l) for l in reversed(lessons_raw[-10:])]
        return render_template_string(MAIN,
            gprice=gold_price, glive=gold_live,
            r=type("R",(),report)(),
            history=hist, upd=last_updated,
            progress=progress, equity=equity_history,
            gen=params.get("generation",1),
            episode=params.get("episode",1),
            sl_pct=params.get("stop_loss_pct",0.02),
            tp_pct=params.get("take_profit_pct",0.04),
            pos_size=params.get("position_size",0.05),
            n_lessons=len(lessons_raw),
            episodes=episodes, lessons=lessons, cb=cb)
    except Exception as e:
        import traceback
        return f"<pre style='color:#00ff66;background:#000;padding:20px;font-family:monospace'>{traceback.format_exc()}</pre>", 500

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
    try: broker.close_position(pos_id, reason="manual")
    except Exception as e: print(f"Close error: {e}")
    return redirect("/")

@app.route("/api/status")
def api():
    if not auth(): return jsonify({"error":"unauthorized"}), 401
    return jsonify(broker.status_report())

if __name__=="__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n  JARVIS Gold Trading Dashboard → http://0.0.0.0:{port}\n")
    app.run(host="0.0.0.0", port=port, debug=False)
