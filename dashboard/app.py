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

MAIN = """<!DOCTYPE html><html><head><title>Gold Trading Bot</title>
<meta charset="utf-8">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#0d0d0d;color:#e0e0e0;display:flex;min-height:100vh}
.sidebar{width:200px;min-height:100vh;background:#111;border-right:1px solid #1a1a1a;position:fixed;top:0;left:0;bottom:0;display:flex;flex-direction:column}
.logo{padding:20px;border-bottom:1px solid #1a1a1a}
.logo .name{font-size:15px;font-weight:800;color:#FFD700}
.logo .sub{font-size:10px;color:#444;margin-top:3px}
.logo .av{width:36px;height:36px;border-radius:50%;background:linear-gradient(135deg,#FFD700,#ff8c00);display:flex;align-items:center;justify-content:center;font-size:16px;margin-bottom:10px}
nav{flex:1;padding:10px 0}
nav a{display:block;padding:10px 20px;color:#555;text-decoration:none;font-size:13px;border-left:3px solid transparent}
nav a:hover{color:#FFD700;background:#1a1400;border-left-color:#FFD700}
.foot{padding:14px 20px;border-top:1px solid #1a1a1a;font-size:11px;color:#444}
.foot a{color:#ff4d4d;text-decoration:none}
.main{margin-left:200px;padding:24px 28px;flex:1}
.row{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px}
.row h2{font-size:17px;color:#fff;font-weight:700}
.row .upd{font-size:11px;color:#444}
.gold-card{background:linear-gradient(135deg,#140f00,#0a0800);border:1px solid #2a2000;border-radius:12px;padding:22px 26px;margin-bottom:18px;display:flex;justify-content:space-between;align-items:center}
.gold-card .lbl{font-size:10px;color:#664400;text-transform:uppercase;letter-spacing:1px;margin-bottom:6px}
.gold-card .px{font-size:44px;font-weight:800;color:#FFD700;line-height:1}
.gold-card .src{font-size:10px;color:#444;margin-top:6px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:18px}
.card{background:#111;border:1px solid #1a1a1a;border-radius:10px;padding:16px}
.card .l{font-size:10px;color:#444;text-transform:uppercase;letter-spacing:1px;margin-bottom:6px}
.card .v{font-size:22px;font-weight:700}
.card .h{font-size:10px;color:#444;margin-top:4px}
.goal{background:#111;border:1px solid #1a1a1a;border-radius:10px;padding:16px;margin-bottom:18px}
.goal .r{display:flex;justify-content:space-between;margin-bottom:8px;font-size:12px}
.track{height:5px;background:#1a1a1a;border-radius:3px;overflow:hidden;margin-bottom:5px}
.fill{height:100%;background:linear-gradient(90deg,#FFD700,#ff6600);border-radius:3px}
.chartbox{background:#111;border:1px solid #1a1a1a;border-radius:10px;padding:16px;margin-bottom:18px}
.chartbox h3{font-size:10px;color:#444;text-transform:uppercase;letter-spacing:1px;margin-bottom:12px}
.chart{height:80px;display:flex;align-items:flex-end;gap:1px}
.bar{flex:1;border-radius:1px 1px 0 0;min-height:2px}
.sec{background:#111;border:1px solid #1a1a1a;border-radius:10px;padding:16px;margin-bottom:12px}
.sec h3{font-size:10px;color:#444;text-transform:uppercase;letter-spacing:1px;margin-bottom:12px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;color:#444;padding:6px 8px;border-bottom:1px solid #1a1a1a;font-size:10px;text-transform:uppercase}
td{padding:9px 8px;border-bottom:1px solid #0f0f0f;color:#bbb}
.g{color:#00c87a}.r{color:#ff4d4d}.w{color:#fff}.gold{color:#FFD700}
.btn{display:inline-block;padding:9px 20px;border-radius:7px;font-size:13px;font-weight:700;cursor:pointer;border:none;margin:3px;text-decoration:none}
.bb{background:#FFD700;color:#000}.bs{background:#ff4d4d;color:#fff}
.live{background:#1a1200;color:#FFD700;padding:2px 7px;border-radius:4px;font-size:10px;font-weight:700;margin-right:4px}
.strat{background:#0d0d0d;border:1px solid #1a1a1a;border-radius:7px;padding:11px 14px;margin-bottom:7px;display:flex;justify-content:space-between;align-items:center}
.sn{font-size:12px;color:#ccc;margin-bottom:2px}
.sd{font-size:10px;color:#444}
.badge{font-size:10px;font-weight:700;padding:3px 9px;border-radius:4px}
.pass{background:#0a1f0a;color:#00c87a}
.fail{background:#1f0a0a;color:#ff4d4d}
.win-row td{background:#050f05}.loss-row td{background:#0f0505}
.ep-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-bottom:10px}
.ep{border-radius:8px;padding:12px;text-align:center;font-size:11px;font-weight:700;min-height:70px;display:flex;flex-direction:column;justify-content:center;gap:3px}
.ep.active{background:#1a1400;border:1px solid #FFD700;color:#FFD700}
.ep.win{background:#0a1f0a;border:1px solid #00c87a;color:#00c87a}
.ep.loss{background:#1f0a0a;border:1px solid #ff4d4d;color:#ff4d4d}
.ep.neutral{background:#0d0d0d;border:1px solid #1a1a1a;color:#333}
.lesson{background:#0d0d0d;border-left:3px solid #FFD700;padding:9px 12px;margin-bottom:7px;border-radius:0 5px 5px 0}
.lesson .lt{font-size:10px;color:#444;margin-bottom:3px}
.lesson .lm{font-size:12px;color:#ccc}
.cb-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px}
.cb-card{background:#0d0d0d;border:1px solid #1a1a1a;border-radius:7px;padding:11px}
.cb-card .cl{font-size:10px;color:#444;margin-bottom:4px;text-transform:uppercase}
.cb-card .cv{font-size:15px;font-weight:700}
.gen-badge{display:inline-block;background:linear-gradient(135deg,#FFD700,#ff8c00);color:#000;font-size:10px;font-weight:800;padding:2px 8px;border-radius:4px;margin-left:8px}
</style></head><body>
<div class="sidebar">
  <div class="logo">
    <div class="av">🥇</div>
    <div class="name">Gold Bot v3.0</div>
    <div class="sub">Paper Trading</div>
  </div>
  <nav>
    <a href="#overview">📊 Overview</a>
    <a href="#positions">📌 Positions</a>
    <a href="#episodes">🎯 Episodes</a>
    <a href="#evolution">🧬 Evolution</a>
    <a href="#protection">🛡️ Protection</a>
    <a href="#strategies">⚡ Strategies</a>
    <a href="#lessons">📖 Lessons</a>
    <a href="#trades">📋 Trade History</a>
    <a href="#trade">🛒 Manual Trade</a>
  </nav>
  <div class="foot">
    <div style="margin-bottom:8px">● Live · {{upd}}</div>
    <a href="/logout">🔒 Logout</a>
  </div>
</div>
<div class="main">
  <div class="row" id="overview">
    <h2>🥇 Gold Paper Trading Bot <span class="gen-badge">Gen {{gen}}</span></h2>
    <span class="upd">Refreshes every 15s · Real prices · Fake money</span>
  </div>
  <div class="gold-card">
    <div>
      <div class="lbl">XAUUSD — Gold Spot Price</div>
      <div class="px">${{"%.2f"|format(gprice)}}</div>
      <div class="src">{% if glive %}<span class="live">● LIVE</span>{% endif %}gold-api.com · Real spot price</div>
    </div>
    <div style="text-align:right">
      <div class="lbl">Mode</div>
      <div style="color:#FFD700;font-weight:700;font-size:15px">Paper Trading</div>
    </div>
  </div>
  <div class="grid">
    <div class="card"><div class="l">Portfolio</div><div class="v w">${{"%.2f"|format(r.portfolio_value)}}</div><div class="h">Started $10,000</div></div>
    <div class="card"><div class="l">Total PnL</div><div class="v {{'g' if r.total_pnl>=0 else 'r'}}">${{"%+.2f"|format(r.total_pnl)}}</div><div class="h">{{"%+.3f"|format(r.return_pct)}}%</div></div>
    <div class="card"><div class="l">Cash</div><div class="v w">${{"%.2f"|format(r.cash)}}</div><div class="h">Available</div></div>
    <div class="card"><div class="l">Drawdown</div><div class="v {{'r' if r.drawdown_pct>10 else 'w'}}">{{"%-.2f"|format(r.drawdown_pct)}}%</div><div class="h">Peak ${{"{:,.2f}".format(r.peak_capital)}}</div></div>
    <div class="card"><div class="l">Win Rate</div><div class="v {{'g' if r.win_rate_pct>=50 else 'gold'}}">{{r.win_rate_pct}}%</div><div class="h">{{r.wins}}W · {{r.losses}}L</div></div>
    <div class="card"><div class="l">Trades</div><div class="v w">{{r.total_trades}}</div><div class="h">Total closed</div></div>
  </div>
  <div class="goal">
    <div class="r"><span class="gold">🎯 Goal: $15,000</span><span class="w">${{"%.2f"|format(r.portfolio_value)}} / $15,000</span></div>
    <div class="track"><div class="fill" style="width:{{[progress,100]|min}}%"></div></div>
    <div style="font-size:10px;color:#444">{{"{:.1f}".format(progress)}}% of goal · No deadline · Episode {{episode}}</div>
  </div>
  <div class="chartbox">
    <h3>Equity Curve</h3>
    <div class="chart">
      {% if equity|length > 1 %}
        {% set mn = equity|min %}{% set mx = equity|max %}{% set rng = mx-mn if mx!=mn else 1 %}
        {% for v in equity[-80:] %}
          {% set h = ((v-mn)/rng*76)|int %}{% set h = [h,2]|max %}
          <div class="bar" style="height:{{h}}px;background:{{'#00c87a' if v>=equity[0] else '#ff4d4d'}}"></div>
        {% endfor %}
      {% else %}
        <div style="color:#222;font-size:12px;margin:auto;align-self:center">Updates every 15s</div>
      {% endif %}
    </div>
  </div>
  <!-- TRADINGVIEW CHART - loads once, never reloads -->
  <div class="sec" id="chart-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:12px">📈 GOLD (XAU/USD) Live Chart</h3>
    <iframe
      src="https://s.tradingview.com/widgetembed/?frameElementId=tradingview_chart&symbol=OANDA%3AXAUUSD&interval=5&hidesidetoolbar=0&symboledit=1&saveimage=0&toolbarbg=0d0d0d&studies=%5B%5D&theme=dark&style=1&timezone=Asia%2FKolkata&studies_overrides=%7B%7D&overrides=%7B%22paneProperties.background%22%3A%22%230d0d0d%22%7D&enabled_features=%5B%5D&disabled_features=%5B%5D&locale=en"
      id="tradingview_chart"
      style="width:100%;height:450px;border:none;border-radius:8px"
      allowtransparency="true"
      scrolling="no"
      allowfullscreen="">
    </iframe>
  </div>

    <!-- LIVE TRADE TERMINAL -->
    <!-- KILL SWITCH -->
  <div id="kill-switch-banner" style="border-radius:12px;padding:16px 20px;margin-bottom:16px;display:flex;justify-content:space-between;align-items:center;background:#0a0a0a;border:1px solid #1a1a1a"></div>
  <script>
  var killSwitchActive = false;
  function loadKillSwitch() {
    fetch('/kill-switch').then(r=>r.json()).then(data=>{
      killSwitchActive=data.kill_switch_active;
      updateKillSwitchUI();
    }).catch(function(){});
  }
  function updateKillSwitchUI() {
    var b=document.getElementById('kill-switch-banner');
    if(killSwitchActive){
      b.style.background='#1a0000';b.style.border='2px solid #ff1744';
      b.innerHTML='<div><div style="color:#ff1744;font-weight:700;font-size:16px">KILL SWITCH ACTIVE - All trading halted</div><div style="color:#888;font-size:11px;margin-top:4px">Bot will not open any new trades until you resume</div></div><button onclick="toggleKillSwitch()" style="background:#00e676;color:#000;border:none;padding:10px 24px;border-radius:6px;font-size:13px;font-weight:700;cursor:pointer">RESUME TRADING</button>';
    }else{
      b.style.background='#0a0a0a';b.style.border='1px solid #1a1a1a';
      b.innerHTML='<div><div style="color:#888;font-weight:600;font-size:13px">Bot is trading normally</div><div style="color:#555;font-size:11px;margin-top:2px">Press the kill switch to instantly halt all trading</div></div><button onclick="toggleKillSwitch()" style="background:#ff1744;color:#fff;border:none;padding:10px 24px;border-radius:6px;font-size:13px;font-weight:700;cursor:pointer">KILL SWITCH - HALT ALL TRADING</button>';
    }
  }
  function toggleKillSwitch(){
    fetch('/kill-switch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({activate:!killSwitchActive})})
    .then(r=>r.json()).then(data=>{killSwitchActive=data.kill_switch_active;updateKillSwitchUI();}).catch(function(){});
  }
  loadKillSwitch();
  setInterval(loadKillSwitch,10000);
  </script>

  <div class="sec" id="live-pnl-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">⚡ Open Trade <span id="live-price" style="font-size:12px;color:#555;font-weight:normal;margin-left:8px"></span></h3>
    <div id="live-pnl-container"><div style="color:#333;font-size:12px">No open position</div></div>
  </div>

  <script>
  function updateLivePnl() {
    fetch('/live-pnl')
    .then(r => r.json())
    .then(data => {
      var priceEl = document.getElementById('live-price');
      priceEl.textContent = data.gold_price ? 'XAU/USD $' + data.gold_price.toFixed(2) : '';

      checkPositionChangeFromData(data);

      var container = document.getElementById('live-pnl-container');
      if (!data.positions || data.positions.length === 0) {
        container.innerHTML = '<div style="color:#333;font-size:12px">No open position — bot is scanning for signals</div>';
        return;
      }

      var html = '';
      data.positions.forEach(function(p) {
        var profit  = p.pnl_dollar >= 0;
        var color   = profit ? '#00e676' : '#ff1744';
        var sign    = profit ? '+' : '';
        var arrow   = profit ? '▲' : '▼';
        var pct     = Math.min(100, Math.max(0, ((p.current - p.sl) / (p.tp - p.sl)) * 100));

        var duration = '';
        if (p.open_time) {
          var diff = Math.floor((Date.now() - new Date(p.open_time).getTime()) / 1000);
          var h = Math.floor(diff / 3600);
          var m = Math.floor((diff % 3600) / 60);
          var s = diff % 60;
          duration = (h > 0 ? h + 'h ' : '') + m + 'm ' + s + 's';
        }

        html += '<div style="background:#111;border-radius:10px;padding:16px;margin-bottom:12px;border-left:4px solid ' + color + '">';

        // Header
        html += '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">';
        html += '<div>';
        html += '<span style="color:#f5c518;font-size:15px;font-weight:700">GOLD (XAU/USD)</span>';
        html += '<span style="margin-left:10px;background:' + (p.side==="LONG"?"#00e676":"#ff1744") + ';color:#000;font-size:10px;font-weight:700;padding:2px 8px;border-radius:4px">' + p.side + '</span>';
        html += '</div>';
        html += '<div style="text-align:right">';
        html += '<div style="color:' + color + ';font-size:32px;font-weight:700;font-family:monospace">' + sign + '$' + Math.abs(p.pnl_dollar).toFixed(2) + '</div>';
        html += '<div style="color:' + color + ';font-size:12px">' + sign + p.points + ' pts &nbsp;|&nbsp; ' + sign + p.pnl_pct.toFixed(3) + '%</div>';
        html += '</div>';
        html += '</div>';

        // Spread banner
        html += '<div style="background:#1a1100;border:1px solid #332200;border-radius:6px;padding:8px 12px;margin-bottom:12px;display:flex;justify-content:space-between;font-size:11px">';
        html += '<span style="color:#888">Spread: <span style="color:#f5c518">' + p.spread_pts + ' pts</span></span>';
        html += '<span style="color:#888">Spread cost: <span style="color:#ff9800">-$' + p.spread_dollar.toFixed(2) + '</span></span>';
        html += '<span style="color:#888">Point value: <span style="color:#fff">$' + p.point_value.toFixed(4) + '/pt</span></span>';
        html += '</div>';

        // Grid
        html += '<div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;margin-bottom:12px">';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">LOT SIZE</div>';
        html += '<div style="color:#fff;font-size:14px;font-weight:600">' + p.qty.toFixed(4) + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">OPEN TIME</div>';
        html += '<div style="color:#fff;font-size:11px;font-weight:600">' + (p.open_time ? new Date(p.open_time).toLocaleTimeString() : '—') + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">DURATION</div>';
        html += '<div style="color:#fff;font-size:12px;font-weight:600">' + (duration || '—') + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">ENTRY (ASK)</div>';
        html += '<div style="color:#888;font-size:14px;font-weight:600">$' + p.entry.toFixed(2) + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">CURRENT (BID)</div>';
        html += '<div style="color:#fff;font-size:14px;font-weight:600">$' + p.current.toFixed(2) + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">POINTS</div>';
        html += '<div style="color:' + color + ';font-size:14px;font-weight:600">' + sign + p.points + ' pts</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">STOP LOSS</div>';
        html += '<div style="color:#ff1744;font-size:13px;font-weight:600">$' + p.sl.toFixed(2) + '</div>';
        html += '<div style="color:#555;font-size:10px">-' + p.sl_points + ' pts &nbsp;/&nbsp; -$' + p.risk_dollar.toFixed(2) + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">TAKE PROFIT</div>';
        html += '<div style="color:#00e676;font-size:13px;font-weight:600">$' + p.tp.toFixed(2) + '</div>';
        html += '<div style="color:#555;font-size:10px">+' + p.tp_points + ' pts &nbsp;/&nbsp; +$' + p.reward_dollar.toFixed(2) + '</div>';
        html += '</div>';

        html += '<div style="background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:3px">R:R RATIO</div>';
        html += '<div style="color:#f5c518;font-size:14px;font-weight:600">1 : ' + p.rr.toFixed(2) + '</div>';
        html += '</div>';

        html += '</div>';

        // Progress bar
        html += '<div style="margin-top:4px">';
        html += '<div style="display:flex;justify-content:space-between;font-size:10px;color:#444;margin-bottom:4px">';
        html += '<span>SL $' + p.sl.toFixed(2) + ' (-' + p.sl_points + ' pts)</span>';
        html += '<span style="color:' + color + '">' + arrow + ' $' + p.current.toFixed(2) + ' (' + sign + p.points + ' pts)</span>';
        html += '<span>TP $' + p.tp.toFixed(2) + ' (+' + p.tp_points + ' pts)</span>';
        html += '</div>';
        html += '<div style="background:#1a1a1a;border-radius:4px;height:6px;position:relative">';
        html += '<div style="position:absolute;left:0;top:0;height:100%;border-radius:4px;background:' + color + ';width:' + pct.toFixed(1) + '%;transition:width 0.5s"></div>';
        html += '</div>';
        html += '</div>';

        html += '<div style="margin-top:12px;display:flex;gap:8px;align-items:center;background:#0d0d0d;border-radius:6px;padding:10px">';
        html += '<span style="color:#555;font-size:11px">Adjust:</span>';
        html += '<input id="new-sl-' + p.id + '" type="number" step="0.01" placeholder="New SL" value="' + p.sl.toFixed(2) + '" style="background:#1a1a1a;border:1px solid #333;color:#ff1744;padding:5px 8px;border-radius:4px;font-size:11px;width:90px">';
        html += '<input id="new-tp-' + p.id + '" type="number" step="0.01" placeholder="New TP" value="' + p.tp.toFixed(2) + '" style="background:#1a1a1a;border:1px solid #333;color:#00e676;padding:5px 8px;border-radius:4px;font-size:11px;width:90px">';
        html += '<button class="adjust-btn" data-posid="' + p.id + '" style="background:#f5c518;color:#000;border:none;padding:6px 14px;border-radius:4px;font-size:11px;font-weight:700;cursor:pointer">UPDATE</button>';
        html += '<span id="adjust-status-' + p.id + '" style="font-size:11px;color:#555"></span>';
        html += '</div>';

        html += '</div>';
      });

      container.innerHTML = html;

      document.querySelectorAll('.adjust-btn').forEach(function(btn) {
        btn.addEventListener('click', function() {
          adjustSLTP(btn.getAttribute('data-posid'));
        });
      });
    })
    .catch(function() {});
  }
  var lastPositionCount = null;
  var soundEnabled = true;

  function playSound(type) {
    if (!soundEnabled) return;
    try {
      var ctx = new (window.AudioContext || window.webkitAudioContext)();
      var osc = ctx.createOscillator();
      var gain = ctx.createGain();
      osc.connect(gain); gain.connect(ctx.destination);
      if (type === 'open') {
        osc.frequency.value = 700; gain.gain.value = 0.15;
        osc.start(); osc.stop(ctx.currentTime + 0.15);
      } else if (type === 'close_profit') {
        osc.frequency.value = 900; gain.gain.value = 0.15;
        osc.start();
        setTimeout(function(){ osc.frequency.value = 1200; }, 100);
        osc.stop(ctx.currentTime + 0.3);
      } else if (type === 'close_loss') {
        osc.frequency.value = 300; gain.gain.value = 0.15;
        osc.start(); osc.stop(ctx.currentTime + 0.4);
      }
    } catch(e) {}
  }

  var lastKnownPositionCount = null;
  function checkPositionChangeFromData(data) {
    var count = data.positions ? data.positions.length : 0;
    if (lastKnownPositionCount !== null) {
      if (count > lastKnownPositionCount) playSound('open');
      else if (count < lastKnownPositionCount) playSound('close_profit');
    }
    lastKnownPositionCount = count;
  }

  function adjustSLTP(posId) {
    var newSL = parseFloat(document.getElementById('new-sl-' + posId).value);
    var newTP = parseFloat(document.getElementById('new-tp-' + posId).value);
    var statusEl = document.getElementById('adjust-status-' + posId);
    statusEl.textContent = 'Saving...';
    statusEl.style.color = '#888';
    fetch('/adjust-sl-tp', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pos_id: posId, sl: newSL, tp: newTP})
    })
    .then(r => r.json())
    .then(data => {
      if (data.status === 'updated') {
        statusEl.textContent = '✅ Updated!';
        statusEl.style.color = '#00e676';
      } else {
        statusEl.textContent = '❌ ' + (data.error || 'Error');
        statusEl.style.color = '#ff1744';
      }
    }).catch(function() {
      statusEl.textContent = '❌ Connection error';
      statusEl.style.color = '#ff1744';
    });
  }

  updateLivePnl();
  setInterval(updateLivePnl, 3000);
  </script>

  <div class="sec" id="positions">
    <h3>Open Positions (<span id="pos-count">...</span>)</h3>
    <div id="positions-container">Loading...</div>
    <script>
    function loadPositions() {
        fetch('/positions-data')
        .then(r => r.json())
        .then(data => {
            document.getElementById('pos-count').textContent = data.count;
            if (data.count === 0) {
                document.getElementById('positions-container').innerHTML = '<p style="color:#333;font-size:12px">No open positions. Auto-trader opens when conditions are met.</p>';
            } else {
                let html = '<table><tr><th>ID</th><th>Side</th><th>Open Price</th><th>Current</th><th>Unrealized</th><th>Stop</th><th>Target</th></tr>';
                data.positions.forEach(p => {
                    const cls = p.side === 'LONG' ? 'g' : 'r';
                    const unrCls = p.unrealized >= 0 ? 'g' : 'r';
                    html += `<tr><td class="gold">${p.id}</td><td class="${cls}">${p.side}</td><td>$${p.open_price.toFixed(2)}</td><td>$${p.current_px.toFixed(2)}</td><td class="${unrCls}">$${p.unrealized >= 0 ? '+' : ''}${p.unrealized.toFixed(2)}</td><td class="r">$${p.stop_loss.toFixed(2)}</td><td class="g">$${p.take_profit.toFixed(2)}</td></tr>`;
                });
                html += '</table>';
                document.getElementById('positions-container').innerHTML = html;
            }
        })
        .catch(e => {
            document.getElementById('positions-container').innerHTML = '<p style="color:#555">Error loading positions</p>';
        });
    }
    loadPositions();
    setInterval(loadPositions, 15000);
    </script>
    {% if False %}
    </table>
    {% else %}<p style="color:#333;font-size:12px">No open positions. Auto-trader opens when conditions are met.</p>{% endif %}
  </div>
  <div class="sec" id="episodes">
    <h3>Episodes — Goal $10,000 → $15,000 per episode</h3>
    <div class="ep-grid">
      <div class="ep active">
        <div>Episode {{episode}}</div>
        <div style="font-size:20px">${{"%.0f"|format(r.portfolio_value)}}</div>
        <div>In progress</div>
        <div style="font-size:10px">{{"%+.1f"|format(r.return_pct)}}%</div>
      </div>
      {% for ep in episodes[-3:] %}
      <div class="ep {{'win' if ep.ended_reason=='goal_reached' else 'loss'}}">
        <div>Episode {{ep.episode_num}}</div>
        <div style="font-size:15px">${{"%.0f"|format(ep.end_capital)}}</div>
        <div>{{'✅ Goal' if ep.ended_reason=='goal_reached' else '❌ Reset'}}</div>
        <div style="font-size:10px">{{ep.total_trades}} trades</div>
      </div>
      {% endfor %}
      <div class="ep neutral"><div>Future</div><div style="font-size:10px;margin-top:4px">After episode ends</div></div>
    </div>
  </div>
  <div class="sec" id="evolution">
    <h3>Evolution — Generation {{gen}}</h3>
    <div class="grid">
      <div class="card"><div class="l">Generation</div><div class="v gold">{{gen}}</div><div class="h">Evolves every 3 ep</div></div>
      <div class="card"><div class="l">Stop Loss</div><div class="v w">{{"{:.2f}".format(sl_pct*100)}}%</div><div class="h">Auto-adjusted</div></div>
      <div class="card"><div class="l">Take Profit</div><div class="v w">{{"{:.2f}".format(tp_pct*100)}}%</div><div class="h">Auto-adjusted</div></div>
      <div class="card"><div class="l">Position Size</div><div class="v w">{{"{:.1f}".format(pos_size*100)}}%</div><div class="h">Kelly adjusted</div></div>
      <div class="card"><div class="l">Lessons</div><div class="v gold">{{n_lessons}}</div><div class="h">From trades</div></div>
    </div>
  </div>
  <div class="sec" id="protection">
    <h3>Protection Systems</h3>
    <div class="cb-grid">
      <div class="cb-card"><div class="cl">Daily Loss</div><div class="cv {{'r' if cb.daily_loss_pct>1 else 'g'}}">{{"%.2f"|format(cb.daily_loss_pct)}}% / {{"%.0f"|format(cb.max_daily_pct)}}%</div></div>
      <div class="cb-card"><div class="cl">Weekly Loss</div><div class="cv {{'r' if cb.weekly_loss_pct>2 else 'g'}}">{{"%.2f"|format(cb.weekly_loss_pct)}}% / {{"%.0f"|format(cb.max_weekly_pct)}}%</div></div>
      <div class="cb-card"><div class="cl">Price Spike</div><div class="cv {{'r' if cb.paused_until else 'g'}}">{{'PAUSED' if cb.paused_until else 'Normal'}}</div></div>
      <div class="cb-card"><div class="cl">News Guard</div><div class="cv g">Active</div></div>
      <div class="cb-card"><div class="cl">Max Hourly Move</div><div class="cv w">{{"%.1f"|format(cb.max_hourly_move)}}%</div></div>
      <div class="cb-card"><div class="cl">Market Hours</div><div class="cv g">Monitored</div></div>
    </div>
  </div>
  <!-- LOT SIZE SETTINGS PANEL -->
  <div class="sec" id="settings" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">⚙️ Trade Settings</h3>
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
      <div>
        <div style="color:#555;font-size:11px;margin-bottom:6px">LOT SIZE (all strategies)</div>
        <div style="display:flex;align-items:center;gap:8px">
          <input id="lot-input" type="number" step="0.01" min="0.01" max="1.0"
            style="background:#111;border:1px solid #333;color:#fff;padding:8px 12px;border-radius:6px;font-size:16px;width:100px;font-family:monospace"
            placeholder="0.02" />
          <button onclick="saveLotSize()"
            style="background:#f5c518;color:#000;border:none;padding:9px 20px;border-radius:6px;font-size:13px;font-weight:700;cursor:pointer">
            SAVE
          </button>
          <span id="lot-status" style="font-size:12px;color:#555"></span>
        </div>
      </div>
      <div style="background:#111;border-radius:8px;padding:12px 16px;font-size:11px;color:#555;max-width:300px">
        <div style="color:#888;margin-bottom:4px">Quick select:</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button onclick="setLot(0.01)" style="background:#1a1a1a;color:#888;border:1px solid #333;padding:4px 10px;border-radius:4px;cursor:pointer;font-size:11px">0.01</button>
          <button onclick="setLot(0.02)" style="background:#1a1a1a;color:#888;border:1px solid #333;padding:4px 10px;border-radius:4px;cursor:pointer;font-size:11px">0.02</button>
          <button onclick="setLot(0.05)" style="background:#1a1a1a;color:#888;border:1px solid #333;padding:4px 10px;border-radius:4px;cursor:pointer;font-size:11px">0.05</button>
          <button onclick="setLot(0.10)" style="background:#1a1a1a;color:#888;border:1px solid #333;padding:4px 10px;border-radius:4px;cursor:pointer;font-size:11px">0.10</button>
          <button onclick="setLot(0.20)" style="background:#1a1a1a;color:#888;border:1px solid #333;padding:4px 10px;border-radius:4px;cursor:pointer;font-size:11px">0.20</button>
          <button onclick="setLot(0.50)" style="background:#1a1a1a;color:#888;border:1px solid #333;padding:4px 10px;border-radius:4px;cursor:pointer;font-size:11px">0.50</button>
        </div>
        <div style="margin-top:8px;color:#444">Min: 0.01 &nbsp;|&nbsp; Max: 1.00 &nbsp;|&nbsp; Current: <span id="current-lot" style="color:#f5c518">loading...</span></div>
      </div>
    </div>
  </div>

  <script>
  function loadCurrentLot() {
    fetch('/settings/lot-size')
    .then(r => r.json())
    .then(data => {
      document.getElementById('lot-input').value = data.lot_size;
      document.getElementById('current-lot').textContent = data.lot_size;
    }).catch(() => {});
  }

  function setLot(val) {
    document.getElementById('lot-input').value = val;
  }

  function saveLotSize() {
    var lot = parseFloat(document.getElementById('lot-input').value);
    if (isNaN(lot) || lot < 0.01 || lot > 1.0) {
      document.getElementById('lot-status').textContent = '❌ Must be 0.01 - 1.0';
      document.getElementById('lot-status').style.color = '#ff1744';
      return;
    }
    document.getElementById('lot-status').textContent = 'Saving...';
    fetch('/settings/lot-size', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({lot_size: lot})
    })
    .then(r => r.json())
    .then(data => {
      if (data.status === 'saved') {
        document.getElementById('lot-status').textContent = '✅ Saved! Next trade uses ' + data.lot_size + ' lots';
        document.getElementById('lot-status').style.color = '#00e676';
        document.getElementById('current-lot').textContent = data.lot_size;
      } else {
        document.getElementById('lot-status').textContent = '❌ ' + (data.error || 'Error');
        document.getElementById('lot-status').style.color = '#ff1744';
      }
    }).catch(() => {
      document.getElementById('lot-status').textContent = '❌ Connection error';
      document.getElementById('lot-status').style.color = '#ff1744';
    });
  }

  loadCurrentLot();
  </script>

  <div class="sec" id="strategies">
    <h3>Active Strategies</h3>
    <div class="strat"><div><div class="sn">SMA9 / EMA30 Crossover</div><div class="sd">+61% · Sharpe 1.06 · Max DD 15.6% · 3yr real XAUUSD · LONG only</div></div><span class="badge pass">✅ PASSED</span></div>
    <div class="strat"><div><div class="sn">Trend Filter 200SMA + EMA50</div><div class="sd">+63% · Sharpe 1.31 · Max DD 12.2% · 3yr real XAUUSD · LONG only</div></div><span class="badge pass">✅ PASSED</span></div>
    <div class="strat"><div><div class="sn">HTF Sweep + MSS + FVG + POC</div><div class="sd">+4% 60 days · Sharpe 3.99 · Max DD 0.5% · H1 real data · LONG + SHORT</div></div><span class="badge pass">✅ PASSED</span></div>
    <div class="strat"><div><div class="sn">POC Mean Reversion</div><div class="sd">VAH/POC/VAL
<div class="strat"><div><div class="sn">POC 5min Candle Crossover</div><div class="sd">Close above/below POC · 5min scan · ALL markets · LONG + SHORT</div></div><span class="badge pass">✅ ACTIVE</span></div> levels · 30min scan · RANGING/CHOPPY markets · LONG + SHORT</div></div><span class="badge pass">✅ ACTIVE</span></div>
    <p style="font-size:10px;color:#444;margin-top:10px">D1 strategies need both to agree for LONG. HTF trades independently. POC checks every 30 minutes.</p>
  </div>

  <!-- MONITOR AGENT -->
  <div class="sec" id="monitor-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🔧 Monitor Agent — Self-Healing System</h3>
    <div id="monitor-report-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadMonitorReport() {
    fetch('/monitor-report')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('monitor-report-list');
      var latest = data.latest;
      if (!latest) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No monitor reports yet — runs every 5 minutes</div>';
        return;
      }
      var healthy = latest.healthy;
      var html = '<div style="display:flex;align-items:center;gap:10px;margin-bottom:12px">';
      html += '<div style="background:' + (healthy ? '#0a1a0a' : '#1a0a0a') + ';border:1px solid ' + (healthy ? '#00e676' : '#ff1744') + ';border-radius:6px;padding:8px 16px;font-weight:700;color:' + (healthy ? '#00e676' : '#ff1744') + '">' + (healthy ? 'ALL SYSTEMS HEALTHY' : 'ISSUES DETECTED') + '</div>';
      html += '<div style="color:#555;font-size:11px">' + new Date(latest.time).toLocaleString() + ' | ' + data.total_reports + ' reports total</div>';
      html += '</div>';

      if (latest.issues && latest.issues.length > 0) {
        html += '<div style="margin-bottom:8px"><div style="color:#ff9800;font-size:11px;font-weight:700;margin-bottom:4px">ISSUES FOUND:</div>';
        latest.issues.forEach(function(i) {
          html += '<div style="color:#ff9800;font-size:11px;padding:2px 0">⚠️ ' + i + '</div>';
        });
        html += '</div>';
      }

      if (latest.fixed && latest.fixed.length > 0) {
        html += '<div style="margin-bottom:8px"><div style="color:#00e676;font-size:11px;font-weight:700;margin-bottom:4px">AUTO-FIXED:</div>';
        latest.fixed.forEach(function(f) {
          html += '<div style="color:#00e676;font-size:11px;padding:2px 0">✅ ' + f + '</div>';
        });
        html += '</div>';
      }

      if (latest.warnings && latest.warnings.length > 0) {
        html += '<div><div style="color:#888;font-size:11px;font-weight:700;margin-bottom:4px">WARNINGS:</div>';
        latest.warnings.forEach(function(w) {
          html += '<div style="color:#555;font-size:11px;padding:2px 0">ℹ️ ' + w + '</div>';
        });
        html += '</div>';
      }

      el.innerHTML = html;
    }).catch(function(){});
  }
  loadMonitorReport();
  setInterval(loadMonitorReport, 30000);
  </script>

  <!-- AGENT PERFORMANCE -->
  <div class="sec" id="agent-perf-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🤖 Agent Performance — Self-Learning AI Agents</h3>
    <div id="agent-perf-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadAgentPerf() {
    fetch('/agent-performance')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('agent-perf-list');
      var agents = data.agents || [];
      if (agents.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No agent data yet — agents learn after SMC_AGENT completes its first trades</div>';
        return;
      }
      var html = '<table style="width:100%;border-collapse:collapse">';
      html += '<tr style="color:#555;font-size:11px;text-align:left"><th style="padding:6px 0">AGENT</th><th>ROLE</th><th>TRADES</th><th>WIN RATE</th><th>AVG PNL</th><th>STATUS</th></tr>';
      agents.forEach(function(a) {
        var wr_color = a.win_rate >= 50 ? '#00e676' : a.win_rate >= 30 ? '#ff9800' : '#ff1744';
        var status = a.trades < 10 ? 'Learning...' : a.win_rate >= 50 ? 'Performing' : 'Needs data';
        html += '<tr style="border-top:1px solid #1a1a1a">';
        html += '<td style="padding:10px 0;color:#f5c518;font-weight:600">' + a.name + '</td>';
        html += '<td>' + a.trades + '</td>';
        html += '<td style="color:' + wr_color + '">' + a.win_rate + '%</td>';
        html += '<td style="color:' + (a.avg_pnl >= 0 ? "#00e676" : "#ff1744") + '">$' + a.avg_pnl.toFixed(3) + '</td>';
        html += '<td style="color:#888;font-size:11px">' + status + '</td>';
        html += '</tr>';
      });
      html += '</table>';
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadAgentPerf();
  setInterval(loadAgentPerf, 30000);
  </script>

  <!-- STRATEGY PERFORMANCE -->
  <div class="sec" id="strategy-perf" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">📊 Strategy Performance</h3>
    <div id="strategy-perf-table"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <!-- DIAGNOSTIC LESSONS -->
  <div class="sec" id="diagnostic-lessons-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🧠 What The Bot Actually Learned</h3>
    <div id="diagnostic-lessons-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadDiagnosticLessons() {
    fetch('/diagnostic-lessons')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('diagnostic-lessons-list');
      var lessons = data.lessons || [];
      if (lessons.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No diagnostic lessons yet — appears after the next trade closes</div>';
        return;
      }
      var html = '';
      lessons.forEach(function(l) {
        var profit = l.pnl >= 0;
        var color = profit ? '#00e676' : '#ff1744';
        html += '<div style="background:#111;border-left:3px solid ' + color + ';border-radius:6px;padding:10px 14px;margin-bottom:8px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:4px">' + new Date(l.time).toLocaleString() + '</div>';
        html += '<div style="color:#ccc;font-size:12px;line-height:1.5">' + l.diagnosis + '</div>';
        html += '</div>';
      });
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadDiagnosticLessons();
  setInterval(loadDiagnosticLessons, 30000);
  </script>

  <!-- STRATEGY STATUS OVERVIEW -->
  <div class="sec" id="strategy-status-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🎯 Why Are Strategies Trading (or Not)? — Live Status</h3>
    <div id="strategy-status-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadStrategyStatus() {
    fetch('/strategy-status')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('strategy-status-list');
      var statuses = data.statuses || [];
      if (statuses.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">Loading strategy status...</div>';
        return;
      }
      var colorMap = {
        "green": "#00e676",
        "orange": "#ff9800",
        "red": "#ff1744",
        "yellow": "#f5c518",
      };
      var html = '<table style="width:100%;border-collapse:collapse">';
      html += '<tr style="color:#555;font-size:11px;text-align:left"><th style="padding:6px 0">STRATEGY</th><th>STATUS</th><th>REASON</th></tr>';
      statuses.forEach(function(s) {
        var c = colorMap[s.color] || '#888';
        html += '<tr style="border-top:1px solid #1a1a1a">';
        html += '<td style="padding:8px 0;color:#f5c518;font-weight:600">' + s.strategy + '</td>';
        html += '<td style="color:' + c + ';font-weight:700">' + s.status + '</td>';
        html += '<td style="color:#888;font-size:11px">' + s.reason + '</td>';
        html += '</tr>';
      });
      html += '</table>';
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadStrategyStatus();
  setInterval(loadStrategyStatus, 15000);
  </script>

  <!-- SELF-TUNING MODE TOGGLE -->
  <div class="sec" id="self-tuning-mode-section" style="border:1px solid #ff9800;border-radius:12px;padding:20px;margin-bottom:16px;background:#1a1100">
    <h3 style="margin-bottom:12px">⚡ Self-Tuning Mode — Apply Verified Improvements Automatically?</h3>
    <div style="color:#888;font-size:11px;margin-bottom:12px">
      DRY-RUN (default, safe): bot only recommends parameter changes, never applies them.<br>
      LIVE: bot auto-applies changes that pass a high bar — 20+ trades, 20%+ win rate gap, walk-forward validated.
    </div>
    <div style="display:flex;align-items:center;gap:12px">
      <span id="tuning-mode-label" style="font-weight:700;font-size:14px;color:#00e676">DRY-RUN (safe)</span>
      <button id="tuning-mode-toggle" onclick="toggleSelfTuningMode()" style="background:#333;color:#fff;border:none;padding:8px 18px;border-radius:6px;font-size:12px;font-weight:700;cursor:pointer">Switch to LIVE</button>
      <span id="tuning-mode-status" style="font-size:11px;color:#555"></span>
    </div>
  </div>

  <script>
  var currentTuningDryRun = true;

  function loadSelfTuningMode() {
    fetch('/self-tuning-mode')
    .then(r => r.json())
    .then(data => {
      currentTuningDryRun = data.dry_run;
      updateTuningModeUI();
    }).catch(function(){});
  }

  function updateTuningModeUI() {
    var label = document.getElementById('tuning-mode-label');
    var btn = document.getElementById('tuning-mode-toggle');
    if (currentTuningDryRun) {
      label.textContent = 'DRY-RUN (safe)';
      label.style.color = '#00e676';
      btn.textContent = 'Switch to LIVE';
    } else {
      label.textContent = 'LIVE (auto-applying)';
      label.style.color = '#ff1744';
      btn.textContent = 'Switch to DRY-RUN';
    }
  }

  function toggleSelfTuningMode() {
    var newMode = !currentTuningDryRun;
    var statusEl = document.getElementById('tuning-mode-status');
    statusEl.textContent = 'Saving...';
    fetch('/self-tuning-mode', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({dry_run: newMode})
    })
    .then(r => r.json())
    .then(data => {
      if (data.status === 'saved') {
        currentTuningDryRun = data.dry_run;
        updateTuningModeUI();
        statusEl.textContent = '✅ Saved';
        statusEl.style.color = '#00e676';
      } else {
        statusEl.textContent = '❌ Error';
        statusEl.style.color = '#ff1744';
      }
    }).catch(function() {
      statusEl.textContent = '❌ Connection error';
      statusEl.style.color = '#ff1744';
    });
  }

  loadSelfTuningMode();
  </script>

  <!-- RULE RE-TESTING STATUS -->
  <div class="sec" id="rule-probe-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🔄 Rule Re-Testing — Bot Re-Checks Its Own Old Decisions Every 14 Days</h3>
    <div id="rule-probe-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadRuleProbeStatus() {
    fetch('/rule-probe-status')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('rule-probe-list');
      var state = data.probe_state || {};
      var results = data.probe_results || {};
      var keys = Object.keys(state);
      if (keys.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No rules being tracked for re-testing yet</div>';
        return;
      }
      var html = '';
      keys.forEach(function(key) {
        var s = state[key];
        var probesCompleted = results[key] ? results[key].length : 0;
        html += '<div style="background:#111;border-radius:8px;padding:12px;margin-bottom:10px">';
        html += '<div style="color:#f5c518;font-weight:700;font-size:13px;margin-bottom:4px">' + key + '</div>';
        html += '<div style="color:#888;font-size:11px">Cycle started: ' + new Date(s.last_probe_cycle_start).toLocaleDateString() + '</div>';
        html += '<div style="color:#888;font-size:11px">Probes this cycle: ' + s.probes_done_this_cycle + ' / 3</div>';
        html += '<div style="color:#555;font-size:10px">Total probe trades recorded: ' + probesCompleted + '</div>';
        html += '</div>';
      });
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadRuleProbeStatus();
  setInterval(loadRuleProbeStatus, 30000);
  </script>

  <!-- PHASE 1 SELF-TUNING RECOMMENDATIONS (DRY-RUN, NOT YET APPLIED) -->
  <div class="sec" id="tuning-recs-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🧪 Continuous Self-Tuning — Dry Run (Phase 1, not yet live)</h3>
    <div style="color:#888;font-size:11px;margin-bottom:12px">The bot is testing alternate SL/TP multipliers and logging what it would change. Nothing here affects live trades yet.</div>
    <div id="tuning-recs-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadTuningRecs() {
    fetch('/tuning-recommendations')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('tuning-recs-list');
      var recs = data.recommendations || [];
      if (recs.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No recommendations yet — needs 10+ trades per variant to draw conclusions</div>';
        return;
      }
      var html = '';
      recs.forEach(function(r) {
        html += '<div style="background:#0d1a14;border-left:3px solid #00e676;border-radius:6px;padding:10px 14px;margin-bottom:8px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:4px">' + new Date(r.time).toLocaleString() + ' · ' + r.strategy + '.' + r.param + '</div>';
        html += '<div style="color:#ccc;font-size:12px;line-height:1.5">' + r.recommendation + '</div>';
        html += '</div>';
      });
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadTuningRecs();
  setInterval(loadTuningRecs, 30000);
  </script>

  <!-- SELF-IMPOSED RULES -->
  <div class="sec" id="self-rules-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">⚖️ Bot's Own Rules — Self-Adjusted, Not Hardcoded</h3>
    <div id="self-rules-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadSelfRules() {
    fetch('/self-imposed-rules')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('self-rules-list');
      var rules = data.rules || {};
      var strats = Object.keys(rules);
      if (strats.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No self-imposed rules yet — created automatically when strong patterns emerge</div>';
        return;
      }
      var html = '';
      strats.forEach(function(strat) {
        var r = rules[strat];
        var hasRules = (r.avoid_regimes && r.avoid_regimes.length) || (r.avoid_sessions && r.avoid_sessions.length) || r.min_poc_distance_pct > 0;
        if (!hasRules) return;
        html += '<div style="background:#111;border-radius:8px;padding:12px;margin-bottom:10px">';
        html += '<div style="color:#f5c518;font-weight:700;font-size:13px;margin-bottom:6px">' + strat + '</div>';
        if (r.avoid_regimes && r.avoid_regimes.length) {
          html += '<div style="color:#ff9800;font-size:12px;padding:3px 0">⛔ Avoids regimes: ' + r.avoid_regimes.join(', ') + '</div>';
        }
        if (r.avoid_sessions && r.avoid_sessions.length) {
          html += '<div style="color:#ff9800;font-size:12px;padding:3px 0">⛔ Avoids sessions: ' + r.avoid_sessions.join(', ') + '</div>';
        }
        if (r.min_poc_distance_pct > 0) {
          html += '<div style="color:#ff9800;font-size:12px;padding:3px 0">⛔ Requires POC distance >= ' + r.min_poc_distance_pct + '%</div>';
        }
        html += '</div>';
      });
      if (html === '') html = '<div style="color:#333;font-size:12px">No active restrictions yet</div>';
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadSelfRules();
  setInterval(loadSelfRules, 30000);
  </script>

  <!-- SL REVIEW RESULTS -->
  <div class="sec" id="sl-review-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">⏱️ Stop Loss Review — Was It Too Tight or Was the Signal Wrong?</h3>
    <div id="sl-review-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadSlReviews() {
    fetch('/sl-review-results')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('sl-review-list');
      var results = data.results || [];
      if (results.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No SL reviews yet — checked 30 minutes after each stop-loss</div>';
        return;
      }
      var html = '';
      results.forEach(function(r) {
        var tooTight = r.diagnosis.indexOf('SL-TOO-TIGHT') === 0;
        var color = tooTight ? '#ff9800' : '#888';
        html += '<div style="background:#111;border-left:3px solid ' + color + ';border-radius:6px;padding:10px 14px;margin-bottom:8px">';
        html += '<div style="color:#555;font-size:10px;margin-bottom:4px">' + new Date(r.time).toLocaleString() + '</div>';
        html += '<div style="color:#ccc;font-size:12px;line-height:1.5">' + r.diagnosis + '</div>';
        html += '</div>';
      });
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadSlReviews();
  setInterval(loadSlReviews, 30000);
  </script>

  <!-- PATTERN FINDINGS -->
  <div class="sec" id="pattern-findings-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🔍 Pattern Detection — Self-Reflection (5+ trades per pattern, 15%+ gap)</h3>
    <div id="pattern-findings-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadStrategyFindings() {
    fetch('/strategy-findings')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('pattern-findings-list');
      var findings = data.findings || {};
      var strats = Object.keys(findings);
      if (strats.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No statistically meaningful patterns found yet — needs more trades per strategy</div>';
        return;
      }
      var html = '';
      strats.forEach(function(strat) {
        var info = findings[strat];
        html += '<div style="background:#111;border-radius:8px;padding:12px;margin-bottom:10px">';
        html += '<div style="color:#f5c518;font-weight:700;font-size:13px;margin-bottom:6px">' + strat + '</div>';
        info.findings.forEach(function(f) {
          var bad = f.indexOf('worse') !== -1;
          html += '<div style="color:' + (bad ? '#ff9800' : '#00e676') + ';font-size:12px;padding:4px 0">• ' + f + '</div>';
        });
        html += '<div style="color:#444;font-size:10px;margin-top:6px">Updated: ' + new Date(info.updated_at).toLocaleString() + '</div>';
        html += '</div>';
      });
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadStrategyFindings();
  setInterval(loadStrategyFindings, 30000);
  </script>

  <!-- PAUSED STRATEGIES -->
  <div class="sec" id="paused-strategies-section" style="border:1px solid #1a1a1a;border-radius:12px;padding:20px;margin-bottom:16px;background:#0a0a0a">
    <h3 style="margin-bottom:16px">🤖 Auto-Pause — Bot's Own Decisions</h3>
    <div id="paused-strategies-list"><div style="color:#333;font-size:12px">Loading...</div></div>
  </div>

  <script>
  function loadPausedStrategies() {
    fetch('/paused-strategies')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('paused-strategies-list');
      var keys = Object.keys(data.paused || {});
      if (keys.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No strategies auto-paused — all running normally</div>';
        return;
      }
      var html = '';
      keys.forEach(function(strat) {
        var info = data.paused[strat];
        html += '<div style="background:#1a0d0d;border:1px solid #441111;border-radius:8px;padding:12px;margin-bottom:8px;display:flex;justify-content:space-between;align-items:center">';
        html += '<div>';
        html += '<div style="color:#ff1744;font-weight:700;font-size:13px">⛔ ' + strat + ' — AUTO-PAUSED</div>';
        html += '<div style="color:#888;font-size:11px;margin-top:4px">' + info.reason + '</div>';
        html += '<div style="color:#555;font-size:10px;margin-top:2px">Paused at: ' + new Date(info.paused_at).toLocaleString() + '</div>';
        html += '</div>';
        html += '<button class="resume-btn" data-strat="' + strat + '" style="background:#00e676;color:#000;border:none;padding:8px 16px;border-radius:6px;font-size:11px;font-weight:700;cursor:pointer">RESUME</button>';
        html += '</div>';
      });
      el.innerHTML = html;
      document.querySelectorAll('.resume-btn').forEach(function(btn) {
        btn.addEventListener('click', function() {
          var strat = btn.getAttribute('data-strat');
          fetch('/resume-strategy', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({strategy: strat})
          }).then(function() { loadPausedStrategies(); });
        });
      });
    }).catch(function(){});
  }
  loadPausedStrategies();
  setInterval(loadPausedStrategies, 30000);

  function loadStrategyPerf() {
    fetch('/strategy-performance')
    .then(r => r.json())
    .then(data => {
      var el = document.getElementById('strategy-perf-table');
      if (!data.strategies || data.strategies.length === 0) {
        el.innerHTML = '<div style="color:#333;font-size:12px">No closed trades yet — strategy stats appear after trades close</div>';
        return;
      }
      var html = '<table style="width:100%;border-collapse:collapse"><tr style="color:#555;font-size:11px;text-align:left">' +
        '<th style="padding:8px 0">STRATEGY</th><th>TRADES</th><th>WIN RATE</th><th>WINS</th><th>LOSSES</th><th style="text-align:right">TOTAL P&L</th></tr>';
      data.strategies.forEach(function(s) {
        var color = s.total_pnl >= 0 ? '#00e676' : '#ff1744';
        var sign  = s.total_pnl >= 0 ? '+' : '';
        html += '<tr style="border-top:1px solid #1a1a1a">' +
          '<td style="padding:10px 0;color:#f5c518;font-weight:600">' + s.strategy + '</td>' +
          '<td>' + s.trades + '</td>' +
          '<td style="color:' + (s.win_rate >= 50 ? '#00e676' : '#ff9800') + '">' + s.win_rate + '%</td>' +
          '<td style="color:#00e676">' + s.wins + '</td>' +
          '<td style="color:#ff1744">' + s.losses + '</td>' +
          '<td style="text-align:right;color:' + color + ';font-weight:700">' + sign + '$' + Math.abs(s.total_pnl).toFixed(2) + '</td>' +
          '</tr>';
      });
      html += '</table>';
      el.innerHTML = html;
    }).catch(function(){});
  }
  loadStrategyPerf();
  setInterval(loadStrategyPerf, 30000);
  </script>
  </div>
  <div class="sec" id="lessons">
    <h3>Lessons — What the bot learned</h3>
    {% if lessons %}
      {% for l in lessons %}
      <div class="lesson">
        <div class="lt">{{l.time[:19] if l.time else ""}} · PnL: ${{"%+.2f"|format(l.pnl) if l.pnl else "0.00"}}</div>
        <div class="lm">{{l.learned if l.learned else "Trade recorded."}}</div>
      </div>
      {% endfor %}
    {% else %}
      <p style="color:#333;font-size:12px">No lessons yet. Bot learns after each closed trade.</p>
    {% endif %}
  </div>
  <div class="sec" id="trade">
    <h3>Manual Trade</h3>
    <p style="color:#444;font-size:12px;margin-bottom:12px">{{"{:.1f}".format(pos_size*100)}}% capital · {{"{:.1f}".format(sl_pct*100)}}% stop · {{"{:.1f}".format(tp_pct*100)}}% target · fees + slippage applied</p>
    <a href="/buy/GOLD" class="btn bb">🥇 Buy Gold (LONG)</a>
    <button onclick="fetch('/clear-positions',{method:'POST'}).then(()=>location.reload())" style="background:#ff4444;color:#fff;border:none;padding:10px 20px;border-radius:8px;cursor:pointer;font-size:14px">🗑️ Clear Stuck Positions</button>
    <a href="/short/GOLD" class="btn bs">📉 Short Gold (SHORT)</a>
    {% for p in r.open_positions %}<a href="/close/{{p.id}}" class="btn bs">Close {{p.side}} [{{p.id}}]</a>{% endfor %}
  </div>
  <div class="sec" id="trades">
    <!-- DAILY PERFORMANCE SUMMARY -->
    <div id="daily-summary" style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:20px"></div>
    <script>
    function loadDailySummary() {
      fetch('/daily-summary')
      .then(r => r.json())
      .then(d => {
        var el = document.getElementById('daily-summary');
        function card(label, value, color) {
          return '<div style="background:#0d0d0d;border-radius:8px;padding:12px;border:1px solid #1a1a1a">' +
            '<div style="color:#555;font-size:10px;margin-bottom:4px">' + label + '</div>' +
            '<div style="color:' + (color||'#fff') + ';font-size:18px;font-weight:700">' + value + '</div></div>';
        }
        var todayColor = d.today_pnl >= 0 ? '#00e676' : '#ff1744';
        var weekColor  = d.week_pnl  >= 0 ? '#00e676' : '#ff1744';
        el.innerHTML =
          card("TODAY'S P&L", (d.today_pnl>=0?'+':'') + '$' + d.today_pnl.toFixed(2), todayColor) +
          card("THIS WEEK", (d.week_pnl>=0?'+':'') + '$' + d.week_pnl.toFixed(2), weekColor) +
          card("BEST TRADE", '+$' + d.best_trade.toFixed(2), '#00e676') +
          card("WORST TRADE", '-$' + Math.abs(d.worst_trade).toFixed(2), '#ff1744');
      }).catch(function(){});
    }
    loadDailySummary();
    setInterval(loadDailySummary, 30000);
    </script>

    <h3>Trade History · {{r.total_trades}} trades · {{r.wins}} wins · {{r.losses}} losses</h3>
    {% if history %}
    <table>
      <tr><th>#</th><th>Side</th><th>Entry</th><th>Exit</th><th>P&L (USD)</th><th>Strategy</th><th>Date</th></tr>
      {% for t in history %}
      <tr class="{{'win-row' if t.pnl>=0 else 'loss-row'}}">
        <td class="gold">{{loop.revindex}}</td>
        <td class="{{'g' if t.side=='LONG' else 'r'}}">{{t.side}}</td>
        <td>${{"%.2f"|format(t.open_price)}}</td>
        <td>${{"%.2f"|format(t.close_price)}}</td>
        <td class="{{'g' if t.pnl>=0 else 'r'}}">${{"%+.2f"|format(t.pnl)}}</td>
        <td style="color:#888;font-size:11px">{{t.strategy}}</td>
        <td style="color:#444">{{t.open_time[:10] if t.open_time else "-"}}</td>
      </tr>
      {% endfor %}
    </table>
    {% else %}<p style="color:#333;font-size:12px">No closed trades yet.</p>{% endif %}
  </div>
  <div style="color:#333;font-size:11px;text-align:center;padding:16px 0">
    gold-api.com · 0.10% fee + 0.05% slippage · Circuit breaker active · Nothing is faked
  </div>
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
        return render_template_string(MAIN,
            tdkey=tdkey, gprice=gold_price, glive=gold_live,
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
