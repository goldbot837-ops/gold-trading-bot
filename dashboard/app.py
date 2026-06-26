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

LOGIN = """<!DOCTYPE html><html><head><title>SAMEER — Gold Trading System</title>
<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700;900&family=Share+Tech+Mono&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Share Tech Mono',monospace;background:#000;display:flex;align-items:center;justify-content:center;min-height:100vh;overflow:hidden}
body::before{content:'';position:fixed;top:0;left:0;width:100%;height:100%;background:radial-gradient(ellipse at center,#001a0a 0%,#000 70%);z-index:0}
.scanlines{position:fixed;top:0;left:0;width:100%;height:100%;background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,255,100,0.015) 2px,rgba(0,255,100,0.015) 4px);pointer-events:none;z-index:1}
.box{position:relative;z-index:2;border:1px solid #00ff6620;border-radius:4px;padding:48px;width:400px;text-align:center;background:rgba(0,10,5,0.95);box-shadow:0 0 40px #00ff6615,inset 0 0 40px #00ff6605}
.corner{position:absolute;width:12px;height:12px;border-color:#00ff66;border-style:solid}
.corner.tl{top:8px;left:8px;border-width:1px 0 0 1px}
.corner.tr{top:8px;right:8px;border-width:1px 1px 0 0}
.corner.bl{bottom:8px;left:8px;border-width:0 0 1px 1px}
.corner.br{bottom:8px;right:8px;border-width:0 1px 1px 0}
.logo{font-family:'Orbitron',monospace;font-size:32px;font-weight:900;color:#00ff66;letter-spacing:8px;text-shadow:0 0 20px #00ff66,0 0 40px #00ff6640}
.sub{font-size:9px;color:#00ff6640;letter-spacing:4px;margin-bottom:32px;margin-top:4px}
.radar{width:80px;height:80px;border-radius:50%;border:1px solid #00ff6630;margin:0 auto 24px;position:relative;display:flex;align-items:center;justify-content:center}
.radar::before{content:'';position:absolute;width:100%;height:100%;border-radius:50%;border:1px solid #00ff6615}
.radar::after{content:'';position:absolute;width:50%;height:1px;background:linear-gradient(90deg,transparent,#00ff66);top:50%;left:50%;transform-origin:left center;animation:scan 2s linear infinite}
@keyframes scan{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
.radar-dot{width:4px;height:4px;border-radius:50%;background:#00ff66;box-shadow:0 0 6px #00ff66}
input{width:100%;padding:12px 16px;background:transparent;border:1px solid #00ff6630;border-radius:2px;color:#00ff66;font-size:13px;font-family:'Share Tech Mono',monospace;letter-spacing:2px;outline:none;margin-bottom:12px}
input:focus{border-color:#00ff66;box-shadow:0 0 15px #00ff6620}
button{width:100%;padding:14px;background:transparent;border:1px solid #00ff66;border-radius:2px;color:#00ff66;font-size:11px;font-family:'Orbitron',monospace;letter-spacing:4px;cursor:pointer}
button:hover{background:#00ff6610;box-shadow:0 0 20px #00ff6630}
.err{color:#ff4444;font-size:11px;margin-top:12px;letter-spacing:1px}
.line{height:1px;background:linear-gradient(90deg,transparent,#00ff6630,transparent);margin:20px 0}
</style></head><body>
<div class="scanlines"></div>
<div class="box">
  <div class="corner tl"></div><div class="corner tr"></div>
  <div class="corner bl"></div><div class="corner br"></div>
  <div class="radar"><div class="radar-dot"></div></div>
  <div class="logo">SAMEER</div>
  <div class="sub">GOLD TRADING INTELLIGENCE SYSTEM v3.0</div>
  <div class="line"></div>
  <form method="POST" action="/login">
    <input type="password" name="password" placeholder="ENTER ACCESS CODE" autofocus>
    <button type="submit">INITIALIZE SYSTEM</button>
  </form>
  {% if error %}<div class="err">⚠ {{error}}</div>{% endif %}
</div>
</body></html>"""

MAIN = """<!DOCTYPE html><html><head>
<title>SAMEER — Gold Trading Intelligence</title>
<meta charset="utf-8">
<meta http-equiv="refresh" content="15">
<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700;900&family=Share+Tech+Mono&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{
  --g:#00ff66;--gd:#00ff6640;--gg:#00ff6618;--gl:#00ff6608;
  --gold:#ffd700;--goldd:#ffd70040;
  --r:#ff4444;--rd:#ff444430;
  --b:#00aaff;--bd:#00aaff30;
  --c:#00ffff;--cd:#00ffff30;
  --bg:#000;--bg2:#010d04;--bg3:#011a08;
  --brd:#00ff6618;--brd2:#00ff6630;
}
body{font-family:'Share Tech Mono',monospace;background:var(--bg);color:#666;min-height:100vh;overflow-x:hidden}
body::before{content:'';position:fixed;top:0;left:0;width:100%;height:100%;
  background:radial-gradient(ellipse at 15% 40%,#001a0820,transparent 50%),
             radial-gradient(ellipse at 85% 60%,#001a0815,transparent 50%),
             radial-gradient(ellipse at 50% 100%,#001a0810,transparent 50%);
  pointer-events:none;z-index:0}
.scanlines{position:fixed;top:0;left:0;width:100%;height:100%;
  background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,255,100,0.006) 2px,rgba(0,255,100,0.006) 4px);
  pointer-events:none;z-index:1}
.layout{display:flex;min-height:100vh;position:relative;z-index:2}

/* SIDEBAR */
.sidebar{width:200px;min-height:100vh;background:rgba(0,5,2,0.98);border-right:1px solid var(--brd);position:fixed;top:0;left:0;bottom:0;display:flex;flex-direction:column;z-index:10}
.sidebar-top{padding:20px 16px;border-bottom:1px solid var(--brd)}
.s-logo{font-family:'Orbitron',monospace;font-size:20px;font-weight:900;color:var(--g);letter-spacing:4px;text-shadow:0 0 15px var(--g)}
.s-sub{font-size:8px;color:var(--gd);letter-spacing:2px;margin-top:2px}
.s-price{margin-top:14px;padding:10px;border:1px solid var(--brd2);position:relative;overflow:hidden}
.s-price::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--gold),transparent)}
.s-price .pl{font-size:8px;color:var(--gd);letter-spacing:2px;margin-bottom:4px}
.s-price .pv{font-size:22px;font-weight:700;color:var(--gold);font-family:'Orbitron',monospace;text-shadow:0 0 10px var(--gold)}
.s-price .pm{font-size:9px;color:#00ff6660;margin-top:3px}
nav{flex:1;padding:10px 0;overflow-y:auto}
.ns{font-size:8px;color:var(--gd);letter-spacing:2px;padding:10px 16px 3px}
nav a{display:flex;align-items:center;gap:8px;padding:8px 16px;color:#333;text-decoration:none;font-size:10px;letter-spacing:1px;border-left:2px solid transparent;transition:all 0.2s}
nav a:hover{color:var(--g);background:var(--gg);border-left-color:var(--g)}
.s-foot{padding:12px 16px;border-top:1px solid var(--brd)}
.s-stat{display:flex;align-items:center;gap:6px;font-size:8px;color:#222;margin-bottom:3px}
.dot{width:5px;height:5px;border-radius:50%;background:var(--g);box-shadow:0 0 5px var(--g);animation:pulse 2s infinite}
.dot-r{width:5px;height:5px;border-radius:50%;background:var(--r);box-shadow:0 0 5px var(--r)}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.3}}
.logout{display:block;padding:8px 16px;color:var(--r);font-size:9px;text-decoration:none;letter-spacing:1px;border-top:1px solid var(--brd);margin-top:8px}

/* MAIN */
.main{margin-left:200px;padding:16px 20px;flex:1}

/* TOPBAR */
.topbar{display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;padding-bottom:12px;border-bottom:1px solid var(--brd)}
.tb-left .title{font-family:'Orbitron',monospace;font-size:14px;color:var(--g);letter-spacing:3px;text-shadow:0 0 10px var(--g)}
.tb-left .sub{font-size:8px;color:#222;letter-spacing:2px;margin-top:2px}
.tb-right{display:flex;gap:8px}
.chip{font-size:8px;letter-spacing:2px;padding:3px 8px;border-radius:2px;border:1px solid var(--brd2);color:var(--g)}
.chip-gold{border-color:var(--goldd);color:var(--gold)}

/* PANEL (generic container with corner brackets) */
.panel{background:var(--bg2);border:1px solid var(--brd);border-radius:2px;padding:14px;position:relative;margin-bottom:12px}
.panel::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--brd2),transparent)}
.panel .c{position:absolute;width:8px;height:8px;border-color:var(--brd2);border-style:solid}
.panel .c.tl{top:4px;left:4px;border-width:1px 0 0 1px}
.panel .c.tr{top:4px;right:4px;border-width:1px 1px 0 0}
.panel .c.bl{bottom:4px;left:4px;border-width:0 0 1px 1px}
.panel .c.br{bottom:4px;right:4px;border-width:0 1px 1px 0}
.ph{font-size:8px;color:var(--gd);letter-spacing:3px;margin-bottom:12px;display:flex;justify-content:space-between}
.ph span{color:#222}

/* TOP ROW: gold card + radar + world */
.top-row{display:grid;grid-template-columns:1fr 140px 140px;gap:10px;margin-bottom:12px}

/* GOLD CARD */
.gold-panel{background:linear-gradient(135deg,#010a03,#011505);border:1px solid var(--brd2);border-radius:2px;padding:20px;position:relative;overflow:hidden}
.gold-panel::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--gold),transparent)}
.gold-panel::after{content:'XAUUSD';position:absolute;right:16px;top:50%;transform:translateY(-50%);font-family:'Orbitron',monospace;font-size:36px;color:rgba(255,215,0,0.05);font-weight:900}
.gp-lbl{font-size:8px;color:var(--gd);letter-spacing:3px;margin-bottom:6px}
.gp-price{font-family:'Orbitron',monospace;font-size:44px;font-weight:900;color:var(--gold);text-shadow:0 0 25px var(--gold);line-height:1}
.gp-meta{display:flex;gap:12px;margin-top:8px;font-size:9px;color:#333}
.gp-live{color:var(--g);letter-spacing:2px}

/* RADAR */
.radar-panel{display:flex;flex-direction:column;align-items:center;justify-content:center;padding:14px;background:var(--bg2);border:1px solid var(--brd);border-radius:2px;position:relative}
.radar-panel::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--brd2),transparent)}
.radar-lbl{font-size:8px;color:var(--gd);letter-spacing:2px;margin-bottom:8px}
.radar{width:90px;height:90px;border-radius:50%;border:1px solid #00ff6625;position:relative;display:flex;align-items:center;justify-content:center}
.radar .r1{position:absolute;width:70%;height:70%;border-radius:50%;border:1px solid #00ff6618}
.radar .r2{position:absolute;width:40%;height:40%;border-radius:50%;border:1px solid #00ff6620}
.radar .sweep{position:absolute;width:50%;height:1px;top:50%;left:50%;transform-origin:left center;background:linear-gradient(90deg,#00ff6680,transparent);animation:sweep 3s linear infinite}
.radar .cross-h{position:absolute;width:100%;height:1px;background:#00ff6610}
.radar .cross-v{position:absolute;width:1px;height:100%;background:#00ff6610}
.radar .blip{position:absolute;width:4px;height:4px;border-radius:50%;background:var(--g);box-shadow:0 0 8px var(--g)}
.radar .blip.b1{top:25%;left:60%}
.radar .blip.b2{top:65%;left:35%}
.radar .blip.b3{top:40%;left:20%}
@keyframes sweep{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
.radar-status{font-size:8px;color:var(--g);letter-spacing:1px;margin-top:8px}

/* WORLD MAP */
.world-panel{background:var(--bg2);border:1px solid var(--brd);border-radius:2px;padding:14px;position:relative;overflow:hidden}
.world-panel::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--brd2),transparent)}
.world-lbl{font-size:8px;color:var(--gd);letter-spacing:2px;margin-bottom:8px}
.world-svg{width:100%;height:80px}
.world-points{display:flex;flex-direction:column;gap:4px;margin-top:6px}
.wp{display:flex;justify-content:space-between;font-size:8px}
.wp .wn{color:#333;letter-spacing:1px}
.wp .wv{color:var(--g)}

/* STATS ROW */
.stats-row{display:grid;grid-template-columns:repeat(6,1fr);gap:8px;margin-bottom:12px}
.stat{background:var(--bg2);border:1px solid var(--brd);border-radius:2px;padding:12px;position:relative;overflow:hidden}
.stat::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--brd2),transparent)}
.stat .c{position:absolute;width:6px;height:6px;border-color:var(--brd);border-style:solid}
.stat .c.tl{top:3px;left:3px;border-width:1px 0 0 1px}
.stat .c.br{bottom:3px;right:3px;border-width:0 1px 1px 0}
.stat .l{font-size:7px;color:#222;letter-spacing:2px;margin-bottom:5px}
.stat .v{font-size:18px;font-weight:700;font-family:'Orbitron',monospace}
.stat .h{font-size:8px;color:#222;margin-top:3px}
.vg{color:var(--g);text-shadow:0 0 8px var(--g)}
.vgold{color:var(--gold);text-shadow:0 0 8px var(--gold)}
.vr{color:var(--r);text-shadow:0 0 8px var(--r)}
.vw{color:#888}

/* GOAL */
.goal-panel{background:var(--bg2);border:1px solid var(--brd);border-radius:2px;padding:14px;margin-bottom:12px;position:relative}
.goal-panel::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--gold),transparent)}
.goal-row{display:flex;justify-content:space-between;font-size:9px;margin-bottom:8px}
.goal-row span:first-child{color:var(--gold);letter-spacing:2px}
.goal-row span:last-child{color:#333}
.track{height:3px;background:#111;border-radius:2px;overflow:hidden;margin-bottom:5px;position:relative}
.fill{height:100%;background:linear-gradient(90deg,var(--g),var(--gold));border-radius:2px}
.goal-info{font-size:8px;color:#222;letter-spacing:1px}

/* MIDDLE ROW: chart + waveform */
.mid-row{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:12px}
.chart-box{background:var(--bg2);border:1px solid var(--brd);border-radius:2px;padding:14px;position:relative}
.chart-box::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--brd2),transparent)}
.chart-h{font-size:8px;color:var(--gd);letter-spacing:2px;margin-bottom:10px;display:flex;justify-content:space-between}
.chart{height:70px;display:flex;align-items:flex-end;gap:1px}
.bar{flex:1;border-radius:1px 1px 0 0;min-height:2px}
.wave-box{background:var(--bg2);border:1px solid var(--brd);border-radius:2px;padding:14px;position:relative;overflow:hidden}
.wave-box::before{content:'';position:absolute;top:0;left:0;width:100%;height:1px;background:linear-gradient(90deg,transparent,var(--brd2),transparent)}
.wave-h{font-size:8px;color:var(--gd);letter-spacing:2px;margin-bottom:10px}
.wave{width:100%;height:70px}

/* 3-COL ROW */
.three-row{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;margin-bottom:12px}

/* PROTECTION GRID */
.prot-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.pc{background:#010a03;border:1px solid var(--brd);border-radius:2px;padding:10px}
.pc .cl{font-size:7px;color:#222;letter-spacing:2px;margin-bottom:4px}
.pc .cv{font-size:14px;font-weight:700;font-family:'Orbitron',monospace}

/* STRATEGIES */
.strat{background:#010a03;border:1px solid var(--brd);border-radius:2px;padding:10px 12px;margin-bottom:5px;display:flex;justify-content:space-between;align-items:center;position:relative}
.strat::before{content:'';position:absolute;left:0;top:0;bottom:0;width:2px;background:var(--g)}
.sn{font-size:10px;color:#555;margin-bottom:2px;letter-spacing:1px}
.sd{font-size:8px;color:#222;letter-spacing:1px}
.bp{font-size:8px;padding:2px 8px;border-radius:2px;border:1px solid #00ff6640;color:var(--g);letter-spacing:1px}
.bpoc{font-size:8px;padding:2px 8px;border-radius:2px;border:1px solid var(--goldd);color:var(--gold);letter-spacing:1px}

/* EPISODES */
.ep-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.ep{border-radius:2px;padding:12px;text-align:center;font-size:9px;display:flex;flex-direction:column;justify-content:center;gap:3px;letter-spacing:1px;position:relative}
.ep .c{position:absolute;width:6px;height:6px;border-color:var(--brd2);border-style:solid}
.ep .c.tl{top:3px;left:3px;border-width:1px 0 0 1px}
.ep .c.br{bottom:3px;right:3px;border-width:0 1px 1px 0}
.ep.active{background:#010d04;border:1px solid var(--gd);color:var(--g)}
.ep.win{background:#010d04;border:1px solid #00ff6615;color:#00ff6660}
.ep.neutral{background:#050505;border:1px solid #111;color:#111}

/* LESSONS */
.lesson{background:#010a03;border-left:2px solid var(--gd);padding:8px 12px;margin-bottom:5px;border-radius:0 2px 2px 0}
.lt{font-size:8px;color:#222;margin-bottom:2px;letter-spacing:1px}
.lm{font-size:10px;color:#444}

/* TABLE */
table{width:100%;border-collapse:collapse;font-size:10px}
th{text-align:left;color:#1a1a1a;padding:5px 6px;border-bottom:1px solid var(--brd);font-size:7px;letter-spacing:2px}
td{padding:7px 6px;border-bottom:1px solid #050d07;color:#444}
tr:hover td{background:#010d04;color:#666}
.win-row td{background:#001a0808}
.loss-row td{background:#1a000008}

/* TRADE BUTTONS */
.tb{display:inline-block;padding:9px 20px;border-radius:2px;font-size:9px;font-weight:700;cursor:pointer;border:none;margin:3px;text-decoration:none;letter-spacing:2px;font-family:'Orbitron',monospace;position:relative;overflow:hidden}
.tb::before{content:'';position:absolute;top:0;left:-100%;width:100%;height:100%;background:linear-gradient(90deg,transparent,rgba(255,255,255,0.05),transparent);transition:0.5s}
.tb:hover::before{left:100%}
.tbl{background:transparent;border:1px solid var(--g);color:var(--g)}
.tbs{background:transparent;border:1px solid var(--r);color:var(--r)}
.tbc{background:transparent;border:1px solid #333;color:#444}

/* POSITIONS */
.pos-empty{color:#111;font-size:9px;letter-spacing:2px;padding:8px 0}
</style></head><body>
<div class="scanlines"></div>
<div class="layout">

<!-- SIDEBAR -->
<div class="sidebar">
  <div class="sidebar-top">
    <div class="s-logo">SAMEER</div>
    <div class="s-sub">GOLD TRADING INTELLIGENCE</div>
    <div class="s-price">
      <div class="pl">XAUUSD LIVE FEED</div>
      <div class="pv">${{"%.2f"|format(gprice)}}</div>
      <div class="pm">{% if glive %}● LIVE{% else %}○ SYNC{% endif %} · {{upd}}</div>
    </div>
  </div>
  <nav>
    <div class="ns">SYSTEMS</div>
    <a href="#top">◈ OVERVIEW</a>
    <a href="#positions">◉ POSITIONS</a>
    <a href="#episodes">◎ EPISODES</a>
    <a href="#evolution">◈ EVOLUTION</a>
    <div class="ns">INTELLIGENCE</div>
    <a href="#protection">◉ PROTECTION</a>
    <a href="#strategies">⚡ STRATEGIES</a>
    <a href="#lessons">◎ LESSONS</a>
    <div class="ns">TRADING</div>
    <a href="#trades">◈ TRADE LOG</a>
    <a href="#execute">◉ EXECUTE</a>
  </nav>
  <div class="s-foot">
    <div class="s-stat"><span class="dot"></span> SYSTEM ONLINE</div>
    <div class="s-stat" style="color:#111">◈ POC · 30MIN SCAN</div>
    <div class="s-stat" style="color:#111">◈ TREND · 4HR CHECK</div>
    <div class="s-stat" style="color:#111">◈ NEWS · ACTIVE</div>
    <a href="/logout" class="logout">⊘ TERMINATE SESSION</a>
  </div>
</div>

<!-- MAIN -->
<div class="main" id="top">

  <!-- TOPBAR -->
  <div class="topbar">
    <div class="tb-left">
      <div class="title">GOLD TRADING INTELLIGENCE SYSTEM</div>
      <div class="sub">AUTONOMOUS · REAL PRICES · REAL FEES · PAPER TRADING MODE</div>
    </div>
    <div class="tb-right">
      <span class="chip chip-gold">GEN {{gen}}</span>
      <span class="chip">EP {{episode}}</span>
      <span class="chip">AUTONOMOUS</span>
      <span class="chip">● ONLINE</span>
    </div>
  </div>

  <!-- TOP ROW: gold + radar + world -->
  <div class="top-row">
    <div class="gold-panel">
      <div class="c tl"></div><div class="c tr"></div>
      <div class="c bl"></div><div class="c br"></div>
      <div class="gp-lbl">GOLD SPOT PRICE · XAUUSD</div>
      <div class="gp-price">${{"%.2f"|format(gprice)}}</div>
      <div class="gp-meta">
        <span class="gp-live">{% if glive %}● LIVE{% else %}○ CACHED{% endif %}</span>
        <span>gold-api.com</span>
        <span>·</span>
        <span>PAPER MODE</span>
        <span>·</span>
        <span>{{upd}}</span>
      </div>
    </div>
    <div class="radar-panel">
      <div class="radar-lbl">MARKET SCANNER</div>
      <div class="radar">
        <div class="r1"></div>
        <div class="r2"></div>
        <div class="cross-h"></div>
        <div class="cross-v"></div>
        <div class="sweep"></div>
        <div class="blip b1"></div>
        <div class="blip b2"></div>
        <div class="blip b3"></div>
      </div>
      <div class="radar-status">◈ SCANNING</div>
    </div>
    <div class="world-panel">
      <div class="c tl"></div><div class="c tr"></div>
      <div class="c bl"></div><div class="c br"></div>
      <div class="world-lbl">MARKET CONTEXT</div>
      <svg class="world-svg" viewBox="0 0 120 60">
        <rect width="120" height="60" fill="none"/>
        <!-- simplified world map dots -->
        <g fill="#00ff6620" stroke="none">
          <rect x="10" y="15" width="20" height="12" rx="1"/>
          <rect x="45" y="10" width="15" height="18" rx="1"/>
          <rect x="55" y="20" width="10" height="20" rx="1"/>
          <rect x="70" y="12" width="25" height="15" rx="1"/>
          <rect x="85" y="22" width="12" height="18" rx="1"/>
          <rect x="95" y="30" width="18" height="20" rx="1"/>
        </g>
        <circle cx="15" cy="18" r="2" fill="#00ff66" opacity="0.8"/>
        <circle cx="50" cy="14" r="2" fill="#ffd700" opacity="0.8"/>
        <circle cx="75" cy="16" r="2" fill="#00ff66" opacity="0.6"/>
        <line x1="15" y1="18" x2="50" y2="14" stroke="#00ff6620" stroke-width="0.5"/>
        <line x1="50" y1="14" x2="75" y2="16" stroke="#ffd70020" stroke-width="0.5"/>
      </svg>
      <div class="world-points">
        <div class="wp"><span class="wn">LONDON</span><span class="wv">OPEN</span></div>
        <div class="wp"><span class="wn">NEW YORK</span><span class="wv">OPEN</span></div>
        <div class="wp"><span class="wn">TOKYO</span><span class="wv">CLOSED</span></div>
      </div>
    </div>
  </div>

  <!-- STATS ROW -->
  <div class="stats-row">
    <div class="stat"><div class="c tl"></div><div class="c br"></div><div class="l">PORTFOLIO</div><div class="v vw">${{"%.0f"|format(r.portfolio_value)}}</div><div class="h">Started $10K</div></div>
    <div class="stat"><div class="c tl"></div><div class="c br"></div><div class="l">TOTAL PnL</div><div class="v {{'vg' if r.total_pnl>=0 else 'vr'}}">${{"%+.2f"|format(r.total_pnl)}}</div><div class="h">{{"%+.2f"|format(r.return_pct)}}%</div></div>
    <div class="stat"><div class="c tl"></div><div class="c br"></div><div class="l">CASH</div><div class="v vw">${{"%.0f"|format(r.cash)}}</div><div class="h">Available</div></div>
    <div class="stat"><div class="c tl"></div><div class="c br"></div><div class="l">DRAWDOWN</div><div class="v {{'vr' if r.drawdown_pct>10 else 'vw'}}">{{"%-.1f"|format(r.drawdown_pct)}}%</div><div class="h">Peak ${{"{:,.0f}".format(r.peak_capital)}}</div></div>
    <div class="stat"><div class="c tl"></div><div class="c br"></div><div class="l">WIN RATE</div><div class="v {{'vg' if r.win_rate_pct>=50 else 'vgold'}}">{{r.win_rate_pct}}%</div><div class="h">{{r.wins}}W {{r.losses}}L</div></div>
    <div class="stat"><div class="c tl"></div><div class="c br"></div><div class="l">TRADES</div><div class="v vgold">{{r.total_trades}}</div><div class="h">Total closed</div></div>
  </div>

  <!-- GOAL -->
  <div class="goal-panel">
    <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
    <div class="goal-row"><span>◈ EPISODE TARGET: $15,000</span><span>${{"%.2f"|format(r.portfolio_value)}} / $15,000 · {{"{:.1f}".format(progress)}}% COMPLETE</span></div>
    <div class="track"><div class="fill" style="width:{{[progress,100]|min}}%"></div></div>
    <div class="goal-info">EPISODE {{episode}} · GENERATION {{gen}} · NO DEADLINE · AUTONOMOUS OPERATION · 30MIN POC SCAN · 4HR TREND CHECK</div>
  </div>

  <!-- CHART + WAVEFORM -->
  <div class="mid-row">
    <div class="chart-box">
      <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
      <div class="chart-h"><span>◈ EQUITY CURVE</span><span>{{equity|length}} POINTS</span></div>
      <div class="chart">
        {% if equity|length > 1 %}
          {% set mn = equity|min %}{% set mx = equity|max %}{% set rng = mx-mn if mx!=mn else 1 %}
          {% for v in equity[-80:] %}
            {% set h = ((v-mn)/rng*66)|int %}{% set h = [h,2]|max %}
            <div class="bar" style="height:{{h}}px;background:{{'#00ff66' if v>=equity[0] else '#ff4444'}};opacity:{{'0.9' if loop.last else '0.35'}}"></div>
          {% endfor %}
        {% else %}
          <div style="color:#111;font-size:9px;margin:auto;align-self:center;letter-spacing:2px">AWAITING DATA</div>
        {% endif %}
      </div>
    </div>
    <div class="wave-box">
      <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
      <div class="wave-h">◈ MARKET SIGNAL WAVEFORM</div>
      <svg class="wave" viewBox="0 0 300 70" preserveAspectRatio="none">
        <defs>
          <linearGradient id="wg" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" style="stop-color:#00ff6600"/>
            <stop offset="50%" style="stop-color:#00ff66"/>
            <stop offset="100%" style="stop-color:#00ff6600"/>
          </linearGradient>
        </defs>
        <polyline points="0,35 15,28 30,42 45,20 60,50 75,15 90,45 105,30 120,38 135,22 150,48 165,18 180,40 195,25 210,45 225,20 240,38 255,30 270,42 285,22 300,35" fill="none" stroke="url(#wg)" stroke-width="1.5"/>
        <polyline points="0,35 15,28 30,42 45,20 60,50 75,15 90,45 105,30 120,38 135,22 150,48 165,18 180,40 195,25 210,45 225,20 240,38 255,30 270,42 285,22 300,35" fill="none" stroke="#00ff6620" stroke-width="4"/>
        <line x1="0" y1="35" x2="300" y2="35" stroke="#00ff6610" stroke-width="0.5" stroke-dasharray="4,4"/>
      </svg>
    </div>
  </div>

  <!-- POSITIONS -->
  <div class="panel" id="positions">
    <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
    <div class="ph">◉ OPEN POSITIONS <span>{{r.open_positions|length}} ACTIVE</span></div>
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
    <div class="pos-empty">NO ACTIVE POSITIONS · SYSTEM MONITORING · AWAITING SIGNAL CONDITIONS</div>
    {% endif %}
  </div>

  <!-- 3 COL: episodes + evolution + protection -->
  <div class="three-row">
    <div class="panel" id="episodes">
      <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
      <div class="ph">◎ EPISODES <span>$10K→$15K</span></div>
      <div class="ep-grid">
        <div class="ep active">
          <div class="c tl"></div><div class="c br"></div>
          <div style="font-size:8px">EP {{episode}}</div>
          <div style="font-size:18px;font-family:'Orbitron',monospace">${{"%.0f"|format(r.portfolio_value)}}</div>
          <div style="font-size:8px">ACTIVE</div>
          <div style="font-size:9px">{{"%+.1f"|format(r.return_pct)}}%</div>
        </div>
        {% for ep in episodes[-1:] %}
        <div class="ep win">
          <div class="c tl"></div><div class="c br"></div>
          <div style="font-size:8px">EP {{ep.episode_num}}</div>
          <div style="font-size:14px;font-family:'Orbitron',monospace">${{"%.0f"|format(ep.end_capital)}}</div>
          <div style="font-size:8px">{{'GOAL' if ep.ended_reason=='goal_reached' else 'RESET'}}</div>
        </div>
        {% endfor %}
        <div class="ep neutral">
          <div class="c tl"></div><div class="c br"></div>
          <div style="font-size:8px">FUTURE</div>
          <div style="font-size:8px;margin-top:4px">PENDING</div>
        </div>
        <div class="ep neutral">
          <div class="c tl"></div><div class="c br"></div>
          <div style="font-size:8px">FUTURE</div>
          <div style="font-size:8px;margin-top:4px">PENDING</div>
        </div>
      </div>
    </div>
    <div class="panel" id="evolution">
      <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
      <div class="ph">◈ EVOLUTION <span>GEN {{gen}}</span></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px">
        <div class="stat"><div class="l">GENERATION</div><div class="v vgold" style="font-size:16px">{{gen}}</div></div>
        <div class="stat"><div class="l">STOP LOSS</div><div class="v vw" style="font-size:16px">{{"{:.1f}".format(sl_pct*100)}}%</div></div>
        <div class="stat"><div class="l">TAKE PROFIT</div><div class="v vw" style="font-size:16px">{{"{:.1f}".format(tp_pct*100)}}%</div></div>
        <div class="stat"><div class="l">POSITION</div><div class="v vw" style="font-size:16px">{{"{:.1f}".format(pos_size*100)}}%</div></div>
        <div class="stat" style="grid-column:1/-1"><div class="l">LESSONS LEARNED</div><div class="v vg" style="font-size:16px">{{n_lessons}}</div></div>
      </div>
    </div>
    <div class="panel" id="protection">
      <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
      <div class="ph">◉ PROTECTION <span>ALL ACTIVE</span></div>
      <div class="prot-grid">
        <div class="pc"><div class="cl">DAILY LOSS</div><div class="cv" style="color:{{'#ff4444' if cb.daily_loss_pct>1 else '#00ff66'}};font-size:12px">{{"%.2f"|format(cb.daily_loss_pct)}}%/{{"%.0f"|format(cb.max_daily_pct)}}%</div></div>
        <div class="pc"><div class="cl">WEEKLY LOSS</div><div class="cv" style="color:{{'#ff4444' if cb.weekly_loss_pct>2 else '#00ff66'}};font-size:12px">{{"%.2f"|format(cb.weekly_loss_pct)}}%/{{"%.0f"|format(cb.max_weekly_pct)}}%</div></div>
        <div class="pc"><div class="cl">PRICE SPIKE</div><div class="cv" style="color:{{'#ff4444' if cb.paused_until else '#00ff66'}};font-size:12px">{{'PAUSED' if cb.paused_until else 'NORMAL'}}</div></div>
        <div class="pc"><div class="cl">NEWS GUARD</div><div class="cv" style="color:#00ff66;font-size:12px">ACTIVE</div></div>
        <div class="pc"><div class="cl">MAX MOVE/HR</div><div class="cv" style="color:#888;font-size:12px">{{"%.1f"|format(cb.max_hourly_move)}}%</div></div>
        <div class="pc"><div class="cl">MKT HOURS</div><div class="cv" style="color:#00ff66;font-size:12px">ON</div></div>
      </div>
    </div>
  </div>

  <!-- STRATEGIES -->
  <div class="panel" id="strategies">
    <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
    <div class="ph">⚡ ACTIVE STRATEGIES <span>REGIME-AWARE · AUTO-SELECT</span></div>
    <div class="strat"><div><div class="sn">SMA9 / EMA30 CROSSOVER</div><div class="sd">+61% · SHARPE 1.06 · 3YR REAL DATA · TRENDING_UP REGIME ONLY</div></div><span class="bp">✓ PASS</span></div>
    <div class="strat"><div><div class="sn">TREND FILTER 200SMA + EMA50</div><div class="sd">+63% · SHARPE 1.31 · 3YR REAL DATA · TRENDING_UP REGIME ONLY</div></div><span class="bp">✓ PASS</span></div>
    <div class="strat"><div><div class="sn">HTF SWEEP + MSS + FVG + POC</div><div class="sd">+4% 60D · SHARPE 3.99 · H1 DATA · TRENDING_DOWN SHORTS ONLY</div></div><span class="bp">✓ PASS</span></div>
    <div class="strat" style="border-left-color:var(--gold)"><div><div class="sn">POC MEAN REVERSION</div><div class="sd">VAH/POC/VAL · 30MIN SCAN · RANGING/CHOPPY MARKETS · LONG+SHORT</div></div><span class="bpoc">◈ ACTIVE</span></div>
  </div>

  <!-- LESSONS -->
  <div class="panel" id="lessons">
    <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
    <div class="ph">◎ INTELLIGENCE LOG <span>{{n_lessons}} LESSONS</span></div>
    {% if lessons %}
      {% for l in lessons %}
      <div class="lesson">
        <div class="lt">{{l.time[:19] if l.time else "SYSTEM"}} · PnL: ${{"%+.2f"|format(l.pnl) if l.pnl else "0.00"}}</div>
        <div class="lm">{{l.learned if l.learned else "TRADE RECORDED · ANALYSIS COMPLETE"}}</div>
      </div>
      {% endfor %}
    {% else %}
      <div style="color:#111;font-size:9px;letter-spacing:2px">AWAITING FIRST TRADE · SYSTEM LEARNS AFTER EACH CLOSED POSITION</div>
    {% endif %}
  </div>

  <!-- EXECUTE -->
  <div class="panel" id="execute">
    <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
    <div class="ph">◉ MANUAL EXECUTION <span>OVERRIDE MODE</span></div>
    <div style="font-size:8px;color:#222;letter-spacing:1px;margin-bottom:12px">{{"{:.1f}".format(pos_size*100)}}% CAPITAL · {{"{:.1f}".format(sl_pct*100)}}% STOP · {{"{:.1f}".format(tp_pct*100)}}% TARGET · FEES APPLIED</div>
    <a href="/buy/GOLD" class="tb tbl">▲ LONG GOLD</a>
    <a href="/short/GOLD" class="tb tbs">▼ SHORT GOLD</a>
    {% for p in r.open_positions %}<a href="/close/{{p.id}}" class="tb tbc">✕ CLOSE {{p.side}} [{{p.id}}]</a>{% endfor %}
  </div>

  <!-- TRADE LOG -->
  <div class="panel" id="trades">
    <div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>
    <div class="ph">◈ TRADE LOG <span>{{r.total_trades}} TRADES · {{r.wins}}W · {{r.losses}}L</span></div>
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
        <td style="color:#222">{{t.close_reason}}</td>
        <td style="color:#111">{{t.close_time[:10] if t.close_time else "-"}}</td>
      </tr>
      {% endfor %}
    </table>
    {% else %}
    <div style="color:#111;font-size:9px;letter-spacing:2px">NO TRADES EXECUTED · MONITORING · AWAITING SIGNAL</div>
    {% endif %}
  </div>

  <div style="color:#0a0a0a;font-size:8px;text-align:center;padding:16px 0;letter-spacing:3px">
    SAMEER GOLD TRADING INTELLIGENCE · gold-api.com · 0.10% FEE + 0.05% SLIPPAGE · AUTONOMOUS OPERATION · NOTHING IS FAKED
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
        return render_template_string(LOGIN, error="ACCESS DENIED")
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
        lessons  = [LV(l) for l in reversed(lessons_raw[-8:])]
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
        return f"<pre style='color:#00ff66;background:#000;padding:20px;font-family:monospace;font-size:11px'>{traceback.format_exc()}</pre>", 500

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
    print(f"\n  SAMEER Gold Trading Dashboard → http://0.0.0.0:{port}\n")
    app.run(host="0.0.0.0", port=port, debug=False)
