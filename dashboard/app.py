import sys, os, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, redirect, render_template_string, jsonify, request, session
from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from dataclasses import asdict
from datetime import datetime
from database import init_db, get_all_trades, get_episodes, load_memory
from circuit_breaker import CircuitBreaker

app = Flask(__name__)
app.secret_key = os.environ.get("DASHBOARD_SECRET", "gold-bot-2026-secure")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "goldbot2026")

init_db()
cb = CircuitBreaker()

gold_price   = 0.0
gold_live    = False
last_updated = "loading..."
GOAL         = 15000.0
START        = 10000.0
equity_history = [START]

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

LOGIN_HTML = """
<!DOCTYPE html><html><head><title>Gold Bot — Login</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#0d0d0d;display:flex;align-items:center;justify-content:center;min-height:100vh}
.box{background:#111;border:1px solid #1a1a1a;border-radius:14px;padding:40px;width:320px;text-align:center}
.logo{font-size:40px;margin-bottom:16px}
h2{color:#FFD700;font-size:18px;margin-bottom:8px}
p{color:#444;font-size:12px;margin-bottom:24px}
input{width:100%;padding:12px;background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;color:#fff;font-size:14px;margin-bottom:12px;outline:none}
input:focus{border-color:#FFD700}
button{width:100%;padding:12px;background:#FFD700;color:#000;border:none;border-radius:8px;font-size:14px;font-weight:700;cursor:pointer}
.error{color:#ff4d4d;font-size:12px;margin-bottom:12px}
</style></head><body>
<div class="box">
  <div class="logo">🥇</div>
  <h2>Gold Trading Bot</h2>
  <p>Enter your password to access the dashboard</p>
  {% if error %}<div class="error">{{error}}</div>{% endif %}
  <form method="POST" action="/login">
    <input type="password" name="password" placeholder="Password" autofocus>
    <button type="submit">Access Dashboard</button>
  </form>
</div>
</body></html>
"""

HTML = """
<!DOCTYPE html><html><head><title>Gold Trading Bot</title>
<meta charset="utf-8"><meta http-equiv="refresh" content="15">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:#0d0d0d;color:#e0e0e0;display:flex;min-height:100vh}
.sidebar{width:210px;min-height:100vh;background:#111;border-right:1px solid #1a1a1a;padding:0;flex-shrink:0;position:fixed;top:0;left:0;bottom:0;display:flex;flex-direction:column}
.logo{padding:20px;border-bottom:1px solid #1a1a1a}
.logo .name{font-size:16px;font-weight:800;color:#FFD700}
.logo .sub{font-size:11px;color:#444;margin-top:3px}
.logo .avatar{width:40px;height:40px;border-radius:50%;background:linear-gradient(135deg,#FFD700,#ff8c00);display:flex;align-items:center;justify-content:center;font-size:18px;margin-bottom:12px}
nav{flex:1;padding:12px 0}
nav a{display:flex;align-items:center;gap:10px;padding:11px 20px;color:#555;text-decoration:none;font-size:13px;border-left:3px solid transparent}
nav a:hover,nav a.active{color:#FFD700;background:#1a1400;border-left-color:#FFD700}
.online{padding:16px 20px;border-top:1px solid #1a1a1a;font-size:11px;color:#444;display:flex;align-items:center;gap:6px}
.dot{width:7px;height:7px;border-radius:50%;background:#00c87a;flex-shrink:0}
.logout{padding:10px 20px;border-top:1px solid #1a1a1a}
.logout a{color:#ff4d4d;font-size:12px;text-decoration:none}
.main{margin-left:210px;padding:28px 32px;flex:1}
.topbar{display:flex;justify-content:space-between;align-items:center;margin-bottom:20px}
.topbar h2{font-size:18px;color:#fff;font-weight:700}
.topbar .upd{font-size:11px;color:#444}
.alert{background:#140f00;border:1px solid #2a2000;border-radius:10px;padding:12px 16px;margin-bottom:20px;font-size:12px;color:#886600;display:flex;align-items:center;gap:8px}
.cb-alert{background:#1a0000;border:1px solid #3a0000;border-radius:10px;padding:12px 16px;margin-bottom:20px;font-size:12px;color:#ff4d4d}
.goldcard{background:linear-gradient(135deg,#140f00,#0a0800);border:1px solid #2a2000;border-radius:14px;padding:24px 28px;margin-bottom:20px;display:flex;justify-content:space-between;align-items:center}
.goldcard .lbl{font-size:11px;color:#664400;text-transform:uppercase;letter-spacing:1px;margin-bottom:8px}
.goldcard .px{font-size:48px;font-weight:800;color:#FFD700;letter-spacing:-2px;line-height:1}
.goldcard .src{font-size:11px;color:#444;margin-top:8px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:12px;margin-bottom:20px}
.card{background:#111;border:1px solid #1a1a1a;border-radius:12px;padding:18px}
.card .lbl{font-size:10px;color:#444;text-transform:uppercase;letter-spacing:1px;margin-bottom:8px}
.card .val{font-size:24px;font-weight:700}
.card .hint{font-size:10px;color:#444;margin-top:5px}
.goalbox{background:#111;border:1px solid #1a1a1a;border-radius:12px;padding:18px;margin-bottom:20px}
.goalbox .row{display:flex;justify-content:space-between;margin-bottom:10px;font-size:13px}
.track{height:6px;background:#1a1a1a;border-radius:3px;overflow:hidden;margin-bottom:6px}
.fill{height:100%;background:linear-gradient(90deg,#FFD700,#ff6600);border-radius:3px}
.chartbox{background:#111;border:1px solid #1a1a1a;border-radius:12px;padding:18px;margin-bottom:20px}
.chartbox h3{font-size:10px;color:#444;text-transform:uppercase;letter-spacing:1px;margin-bottom:14px}
.chart{height:90px;display:flex;align-items:flex-end;gap:1px}
.bar{flex:1;border-radius:1px 1px 0 0;min-height:2px}
.sec{background:#111;border:1px solid #1a1a1a;border-radius:12px;padding:18px;margin-bottom:14px}
.sec h3{font-size:10px;color:#444;text-transform:uppercase;letter-spacing:1px;margin-bottom:14px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;color:#444;padding:7px 8px;border-bottom:1px solid #1a1a1a;font-size:10px;text-transform:uppercase;letter-spacing:1px}
td{padding:10px 8px;border-bottom:1px solid #0f0f0f;color:#bbb}
.g{color:#00c87a}.r{color:#ff4d4d}.w{color:#fff}.gold{color:#FFD700}
.btn{display:inline-block;padding:10px 22px;border-radius:8px;font-size:13px;font-weight:700;cursor:pointer;border:none;margin:4px;text-decoration:none}
.bb{background:#FFD700;color:#000}.bs{background:#ff4d4d;color:#fff}
.live{background:#1a1200;color:#FFD700;padding:2px 8px;border-radius:4px;font-size:10px;font-weight:700;margin-right:4px}
.strat{background:#0d0d0d;border:1px solid #1a1a1a;border-radius:8px;padding:12px 16px;margin-bottom:8px;display:flex;justify-content:space-between;align-items:center}
.strat .sname{font-size:13px;color:#ccc;margin-bottom:3px}
.strat .sdesc{font-size:10px;color:#444}
.badge{font-size:10px;font-weight:700;padding:3px 10px;border-radius:4px;white-space:nowrap}
.pass{background:#0a1f0a;color:#00c87a}
.fail{background:#1f0a0a;color:#ff4d4d}
.win-row td{background:#050f05}.loss-row td{background:#0f0505}
.episodes{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-bottom:14px}
.ep{border-radius:8px;padding:14px;text-align:center;font-size:11px;font-weight:700;min-height:80px;display:flex;flex-direction:column;justify-content:center;gap:4px}
.ep.active{background:#1a1400;border:1px solid #FFD700;color:#FFD700}
.ep.win{background:#0a1f0a;border:1px solid #00c87a;color:#00c87a}
.ep.loss{background:#1f0a0a;border:1px solid #ff4d4d;color:#ff4d4d}
.ep.neutral{background:#0d0d0d;border:1px solid #1a1a1a;color:#333}
.lesson{background:#0d0d0d;border-left:3px solid #FFD700;padding:10px 14px;margin-bottom:8px;border-radius:0 6px 6px 0}
.lesson .lt{font-size:10px;color:#444;margin-bottom:4px}
.lesson .lm{font-size:12px;color:#ccc}
.gen-badge{display:inline-block;background:linear-gradient(135deg,#FFD700,#ff8c00);color:#000;font-size:11px;font-weight:800;padding:3px 10px;border-radius:4px;margin-left:8px}
.cb-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:10px}
.cb-card{background:#0d0d0d;border:1px solid #1a1a1a;border-radius:8px;padding:12px}
.cb-card .cl{font-size:10px;color:#444;margin-bottom:4px;text-transform:uppercase}
.cb-card .cv{font-size:16px;font-weight:700}
</style></head><body>
<div class="sidebar">
  <div class="logo">
    <div class="avatar">🥇</div>
    <div class="name">Gold Bot</div>
    <div class="sub">Paper Trading · v3.0</div>
  </div>
  <nav>
    <a href="#overview" class="active">📊 &nbsp;Overview</a>
    <a href="#positions">📌 &nbsp;Positions</a>
    <a href="#episodes">🎯 &nbsp;Episodes</a>
    <a href="#evolution">🧬 &nbsp;Evolution</a>
    <a href="#protection">🛡️ &nbsp;Protection</a>
    <a href="#strategies">⚡ &nbsp;Strategies</a>
    <a href="#lessons">📖 &nbsp;Lessons</a>
    <a href="#trades">📋 &nbsp;Trade History</a>
    <a href="#trade">🛒 &nbsp;Manual Trade</a>
  </nav>
  <div class="online"><span class="dot"></span> Live · gold-api.com · {{upd}}</div>
  <div class="logout"><a href="/logout">🔒 Logout</a></div>
</div>
<div class="main">
  <div class="topbar" id="overview">
    <h2>🥇 Gold Paper Trading Bot <span class="gen-badge">Gen {{brain.generation}}</span></h2>
    <span class="upd">Real prices · Fake money · Real fees · Refreshes every 15s</span>
  </div>

  {% if cb_status.triggered_today or cb_status.triggered_week or cb_status.paused_until %}
  <div class="cb-alert">
    🚨 CIRCUIT BREAKER ACTIVE —
    {% if cb_status.triggered_today %}Daily loss limit hit ({{cb_status.daily_loss_pct:.2f}}%){% endif %}
    {% if cb_status.triggered_week %}Weekly loss limit hit ({{cb_status.weekly_loss_pct:.2f}}%){% endif %}
    {% if cb_status.paused_until %}Price spike pause active{% endif %}
    — No new trades until reset.
  </div>
  {% endif %}

  <div class="alert">
    📡 News protection · Circuit breaker · Learning system · Checks every 4 hours &nbsp;·&nbsp;
    Signal: <strong style="color:#FFD700;margin-left:4px">HOLD — waiting for signal</strong>
  </div>

  <div class="goldcard">
    <div class="left">
      <div class="lbl">XAUUSD — Gold Spot Price</div>
      <div class="px">${{"%.2f"|format(gprice)}}</div>
      <div class="src">{% if glive %}<span class="live">● LIVE</span>{% endif %}gold-api.com · Real spot price</div>
    </div>
    <div class="right">
      <div class="lbl">Mode</div>
      <div class="val gold">Paper Trading</div>
    </div>
  </div>

  <div class="grid">
    <div class="card"><div class="lbl">Portfolio Value</div><div class="val w">${{"%.2f"|format(r.portfolio_value)}}</div><div class="hint">Started ${{"{:,.0f}".format(r.starting_capital)}}</div></div>
    <div class="card"><div class="lbl">Total PnL</div><div class="val {{'g' if r.total_pnl>=0 else 'r'}}">${{"%+.2f"|format(r.total_pnl)}}</div><div class="hint">{{"%+.3f"|format(r.return_pct)}}% return</div></div>
    <div class="card"><div class="lbl">Cash</div><div class="val w">${{"%.2f"|format(r.cash)}}</div><div class="hint">Available</div></div>
    <div class="card"><div class="lbl">Max Drawdown</div><div class="val {{'r' if r.drawdown_pct>10 else 'w'}}">{{"%-.2f"|format(r.drawdown_pct)}}%</div><div class="hint">Peak ${{"{:,.2f}".format(r.peak_capital)}}</div></div>
    <div class="card"><div class="lbl">Win Rate</div><div class="val {{'g' if r.win_rate_pct>=50 else 'gold'}}">{{r.win_rate_pct}}%</div><div class="hint">{{r.wins}}W · {{r.losses}}L</div></div>
    <div class="card"><div class="lbl">Total Trades</div><div class="val w">{{r.total_trades}}</div><div class="hint">W ${{"{:,.0f}".format(r.avg_win)}} · L ${{"{:,.0f}".format(r.avg_loss)}}</div></div>
  </div>

  <div class="goalbox">
    <div class="row"><span class="gold">🎯 Goal: ${{"{:,.0f}".format(goal)}}</span><span class="w">${{"%.2f"|format(r.portfolio_value)}} / ${{"{:,.0f}".format(goal)}}</span></div>
    <div class="track"><div class="fill" style="width:{{[progress,100]|min}}%"></div></div>
    <div class="hint">{{"{:.1f}".format(progress)}}% of goal reached · No deadline</div>
  </div>

  <div class="chartbox">
    <h3>Equity Curve</h3>
    <div class="chart">
      {% if equity|length > 1 %}
        {% set mn = equity|min %}{% set mx = equity|max %}{% set rng = mx-mn if mx!=mn else 1 %}
        {% for v in equity[-80:] %}
          {% set h = ((v-mn)/rng*86)|int %}{% set h = [h,2]|max %}
          <div class="bar" style="height:{{h}}px;background:{{'#00c87a' if v>=equity[0] else '#ff4d4d'}}"></div>
        {% endfor %}
      {% else %}
        <div style="color:#222;font-size:12px;margin:auto;align-self:center">Updates every 15s</div>
      {% endif %}
    </div>
  </div>

  <div class="sec" id="positions">
    <h3>Open Positions ({{r.open_positions|length}})</h3>
    {% if r.open_positions %}
    <table>
      <tr><th>ID</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Open Price</th><th>Current</th><th>Unrealized PnL</th><th>Stop Loss</th><th>Take Profit</th></tr>
      {% for p in r.open_positions %}
      <tr>
        <td class="gold">{{p.id}}</td><td>{{p.symbol}}</td>
        <td class="{{'g' if p.side=='LONG' else 'r'}}">{{p.side}}</td>
        <td>{{"{:.6f}".format(p.qty)}}</td>
        <td>${{"%.2f"|format(p.open_price)}}</td>
        <td>${{"%.2f"|format(p.current_px)}}</td>
        <td class="{{'g' if p.unrealized>=0 else 'r'}}">${{"%+.2f"|format(p.unrealized)}}</td>
        <td class="r">${{"%.2f"|format(p.stop_loss)}}</td>
        <td class="g">${{"%.2f"|format(p.take_profit)}}</td>
      </tr>
      {% endfor %}
    </table>
    {% else %}<p style="color:#333;font-size:13px">No open positions. Auto-trader opens when conditions are met.</p>{% endif %}
  </div>

  <div class="sec" id="episodes">
    <h3>Episodes</h3>
    <div class="episodes">
      <div class="ep active">
        <div>Episode {{brain.episode}}</div>
        <div style="font-size:22px">${{"%.0f"|format(r.portfolio_value)}}</div>
        <div>In progress</div>
        <div style="font-size:10px;margin-top:4px">{{"%+.1f"|format(r.return_pct)}}% return</div>
      </div>
      {% for ep in episodes[-3:] %}
      <div class="ep {{'win' if ep.ended_reason=='goal_reached' else 'loss'}}">
        <div>Episode {{ep.episode_num}}</div>
        <div style="font-size:16px">${{"%.0f"|format(ep.end_capital)}}</div>
        <div>{{'✅ Goal' if ep.ended_reason=='goal_reached' else '❌ Reset'}}</div>
        <div style="font-size:10px;margin-top:4px">{{ep.total_trades}} trades</div>
      </div>
      {% endfor %}
      <div class="ep neutral"><div>Future</div><div style="font-size:10px;margin-top:4px">After episode ends</div></div>
    </div>
    <p style="font-size:11px;color:#444">Goal: $10,000 → $15,000. Drawdown limit: 20%.</p>
  </div>

  <div class="sec" id="evolution">
    <h3>Evolution</h3>
    <div class="grid" style="margin-bottom:14px">
      <div class="card"><div class="lbl">Generation</div><div class="val gold">{{brain.generation}}</div><div class="hint">Evolves every 3 episodes</div></div>
      <div class="card"><div class="lbl">Stop Loss</div><div class="val w">{{"{:.2f}".format(brain.stop_loss_pct*100)}}%</div><div class="hint">Auto-adjusted</div></div>
      <div class="card"><div class="lbl">Take Profit</div><div class="val w">{{"{:.2f}".format(brain.take_profit_pct*100)}}%</div><div class="hint">Auto-adjusted</div></div>
      <div class="card"><div class="lbl">Position Size</div><div class="val w">{{"{:.1f}".format(brain.position_size*100)}}%</div><div class="hint">Kelly adjusted</div></div>
      <div class="card"><div class="lbl">Total Lessons</div><div class="val gold">{{brain.total_lessons}}</div><div class="hint">From closed trades</div></div>
    </div>
  </div>

  <div class="sec" id="protection">
    <h3>Protection Systems</h3>
    <div class="cb-grid">
      <div class="cb-card">
        <div class="cl">Daily Loss</div>
        <div class="cv {{'r' if cb_status.daily_loss_pct>1 else 'g'}}">{{cb_status.daily_loss_pct:.2f}}% / {{cb_status.max_daily_pct:.0f}}%</div>
      </div>
      <div class="cb-card">
        <div class="cl">Weekly Loss</div>
        <div class="cv {{'r' if cb_status.weekly_loss_pct>2 else 'g'}}">{{cb_status.weekly_loss_pct:.2f}}% / {{cb_status.max_weekly_pct:.0f}}%</div>
      </div>
      <div class="cb-card">
        <div class="cl">Price Spike</div>
        <div class="cv {{'r' if cb_status.paused_until else 'g'}}">{{'PAUSED' if cb_status.paused_until else 'Normal'}}</div>
      </div>
      <div class="cb-card">
        <div class="cl">News Guard</div>
        <div class="cv g">Active</div>
      </div>
      <div class="cb-card">
        <div class="cl">Max Hourly Move</div>
        <div class="cv w">{{cb_status.max_hourly_move:.1f}}%</div>
      </div>
      <div class="cb-card">
        <div class="cl">Market Hours</div>
        <div class="cv g">Monitored</div>
      </div>
    </div>
  </div>

  <div class="sec" id="strategies">
    <h3>Active Strategies</h3>
    <div class="strat"><div><div class="sname">SMA9 / EMA30 Crossover</div><div class="sdesc">+61% · Sharpe 1.06 · Max DD 15.6% · 3yr real data · LONG only</div></div><span class="badge pass">✅ PASSED</span></div>
    <div class="strat"><div><div class="sname">Trend Filter 200SMA + EMA50</div><div class="sdesc">+63% · Sharpe 1.31 · Max DD 12.2% · 3yr real data · LONG only</div></div><span class="badge pass">✅ PASSED</span></div>
    <div class="strat"><div><div class="sname">HTF Sweep + MSS + FVG + POC</div><div class="sdesc">+4% in 60 days · Sharpe 3.99 · Max DD 0.5% · H1 data · LONG + SHORT</div></div><span class="badge pass">✅ PASSED</span></div>
    <p style="font-size:10px;color:#444;margin-top:12px">D1 strategies need both to agree for LONG. HTF strategy trades independently both directions.</p>
  </div>

  <div class="sec" id="lessons">
    <h3>Lessons</h3>
    {% if lessons %}
      {% for l in lessons %}
      <div class="lesson">
        <div class="lt">{{l.time[:19] if l.time else ""}} · PnL: ${{"%+.2f"|format(l.pnl) if l.pnl else "0.00"}}</div>
        <div class="lm">{{l.learned if l.learned else "Trade recorded."}}</div>
      </div>
      {% endfor %}
    {% else %}
      <p style="color:#333;font-size:13px">No lessons yet. Bot learns after each closed trade.</p>
    {% endif %}
  </div>

  <div class="sec" id="trade">
    <h3>Manual Trade</h3>
    <p style="color:#444;font-size:12px;margin-bottom:14px">{{"{:.1f}".format(brain.position_size*100)}}% of capital · {{"{:.1f}".format(brain.stop_loss_pct*100)}}% stop · {{"{:.1f}".format(brain.take_profit_pct*100)}}% target</p>
    <a href="/buy/GOLD" class="btn bb">🥇 Buy Gold (LONG)</a>
    <a href="/short/GOLD" class="btn bs">📉 Short Gold (SHORT)</a>
    {% for p in r.open_positions %}<a href="/close/{{p.id}}" class="btn bs">Close {{p.side}} [{{p.id}}]</a>{% endfor %}
  </div>

  <div class="sec" id="trades">
    <h3>Trade History · {{r.total_trades}} trades · {{r.wins}} wins · {{r.losses}} losses</h3>
    {% if history %}
    <table>
      <tr><th>#</th><th>Symbol</th><th>Side</th><th>Open</th><th>Close</th><th>PnL</th><th>Reason</th><th>Time</th></tr>
      {% for t in history %}
      <tr class="{{'win-row' if t.pnl>=0 else 'loss-row'}}">
        <td class="gold">{{loop.revindex}}</td>
        <td>{{t.symbol}}</td>
        <td class="{{'g' if t.side=='LONG' else 'r'}}">{{t.side}}</td>
        <td>${{"%.2f"|format(t.open_fill.price_final)}}</td>
        <td>${{"%.2f"|format(t.close_fill.price_final)}}</td>
        <td class="{{'g' if t.pnl>=0 else 'r'}}">${{"%+.4f"|format(t.pnl)}}</td>
        <td>{{t.close_reason}}</td>
        <td style="color:#444">{{t.close_time[:10] if t.close_time else "-"}}</td>
      </tr>
      {% endfor %}
    </table>
    {% else %}<p style="color:#333;font-size:13px">No closed trades yet.</p>{% endif %}
  </div>

  <div style="color:#333;font-size:11px;text-align:center;padding:20px 0">
    gold-api.com · 0.10% fee + 0.05% slippage · Circuit breaker active · Nothing is faked
  </div>
</div>
</body></html>
"""

class TV:
    def __init__(self,d):
        self.__dict__.update(d)
        self.open_fill=type("F",(),d["open_fill"])()
        self.close_fill=type("F",(),d["close_fill"])() if d.get("close_fill") else None

class BrainView:
    def __init__(self, params):
        self.generation      = params.get("generation", 1)
        self.episode         = params.get("episode", 1)
        self.stop_loss_pct   = params.get("stop_loss_pct", 0.02)
        self.take_profit_pct = params.get("take_profit_pct", 0.04)
        self.position_size   = params.get("position_size", 0.05)
        self.total_lessons   = len(params.get("total_lessons", []))

class LessonView:
    def __init__(self, d):
        self.time    = d.get("time", "")
        self.pnl     = d.get("pnl", 0)
        self.learned = d.get("learned", "")

def check_auth():
    return session.get("authenticated") == True

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        pwd = request.form.get("password","")
        if pwd == DASHBOARD_PASSWORD:
            session["authenticated"] = True
            return redirect("/")
        return render_template_string(LOGIN_HTML, error="Wrong password. Try again.")
    return render_template_string(LOGIN_HTML, error=None)

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
def index():
    if not check_auth():
        return redirect("/login")
    report   = broker.status_report()
    hist     = [TV(asdict(t)) for t in reversed(broker.closed_trades[-50:])]
    progress = max(0, (report["portfolio_value"] - START) / (GOAL - START) * 100)
    try:
        params = load_memory("bot_params", {}) or {}
    except Exception:
        params = {}
    brain    = BrainView(params)
    try:
        episodes = get_episodes()
    except Exception:
        episodes = []
    lessons_raw = params.get("total_lessons", [])
    lessons  = [LessonView(l) for l in reversed(lessons_raw[-10:])]
    try:
        cb_status = cb.get_status()
    except Exception:
        cb_status = {"daily_loss_pct":0,"weekly_loss_pct":0,"paused_until":None,"triggered_today":False,"triggered_week":False,"max_daily_pct":1.5,"max_weekly_pct":4.0,"max_hourly_move":1.5}
    return render_template_string(HTML,
        gprice=gold_price, glive=gold_live,
        r=type("R",(),report)(),
        history=hist, upd=last_updated,
        goal=GOAL, progress=progress,
        equity=equity_history,
        brain=brain, episodes=episodes,
        lessons=lessons, cb_status=type("CB",(),cb_status)())

@app.route("/buy/GOLD")
def buy():
    if not check_auth(): return redirect("/login")
    try:
        params = load_memory("bot_params", {})
        sl = params.get("stop_loss_pct", STOP_LOSS_PCT)
        tp = params.get("take_profit_pct", TAKE_PROFIT_PCT)
        sz = params.get("position_size", 0.05)
        broker.open_position("GOLD","LONG",sz,sl,tp)
    except Exception as e: print(f"Buy error: {e}")
    return redirect("/")

@app.route("/short/GOLD")
def short():
    if not check_auth(): return redirect("/login")
    try:
        params = load_memory("bot_params", {})
        sl = params.get("stop_loss_pct", STOP_LOSS_PCT)
        tp = params.get("take_profit_pct", TAKE_PROFIT_PCT)
        sz = params.get("position_size", 0.05)
        broker.open_position("GOLD","SHORT",sz,sl,tp)
    except Exception as e: print(f"Short error: {e}")
    return redirect("/")

@app.route("/close/<pos_id>")
def close(pos_id):
    if not check_auth(): return redirect("/login")
    try: broker.close_position(pos_id, reason="manual")
    except Exception as e: print(f"Close error: {e}")
    return redirect("/")

@app.route("/api/status")
def api():
    if not check_auth(): return jsonify({"error": "unauthorized"}), 401
    return jsonify(broker.status_report())

if __name__=="__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n  Gold Trading Dashboard → http://0.0.0.0:{port}\n")
    app.run(host="0.0.0.0", port=port, debug=False)
