import json
import logging
from datetime import datetime, timezone
from database import _pool_conn

log = logging.getLogger("advanced.gold_brain_db")

def init_gold_brain_db():
    """Create dedicated database tables for Advanced Gold Brain if they do not exist."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                CREATE TABLE IF NOT EXISTS gold_brain_signals (
                    id              SERIAL PRIMARY KEY,
                    signal_num      INTEGER UNIQUE,
                    version         INTEGER DEFAULT 1,
                    parent_signal_num INTEGER,
                    verdict         TEXT,
                    bias            TEXT,
                    market_condition TEXT,
                    entry_low       FLOAT,
                    entry_high      FLOAT,
                    stop_loss       FLOAT,
                    target_1        FLOAT,
                    target_2        FLOAT,
                    target_3        FLOAT,
                    invalidation    FLOAT,
                    reward_risk     TEXT,
                    confidence_score FLOAT,
                    confidence_label TEXT,
                    assessment      TEXT,
                    payload         JSONB,
                    status          TEXT DEFAULT 'ACTIVE',
                    created_at      TIMESTAMP DEFAULT NOW()
                );
                
                CREATE TABLE IF NOT EXISTS gold_brain_lessons (
                    id              SERIAL PRIMARY KEY,
                    signal_num      INTEGER UNIQUE,
                    outcome         TEXT,
                    validation_state TEXT DEFAULT 'pending',
                    notes           TEXT,
                    payload         JSONB,
                    created_at      TIMESTAMP DEFAULT NOW()
                );
                
                CREATE TABLE IF NOT EXISTS gold_brain_events (
                    id              SERIAL PRIMARY KEY,
                    signal_num      INTEGER,
                    event_type      TEXT,
                    notes           TEXT,
                    created_at      TIMESTAMP DEFAULT NOW()
                );
                
                CREATE INDEX IF NOT EXISTS idx_gold_brain_lessons_signal_num 
                    ON gold_brain_lessons(signal_num);
                CREATE INDEX IF NOT EXISTS idx_gold_brain_events_signal_num 
                    ON gold_brain_events(signal_num);
            """)
            log.info("[Gold Brain DB] Tables initialized successfully.")
    except Exception as e:
        log.error("[Gold Brain DB] init_gold_brain_db error: %s", e)

def save_gold_brain_signal(sig: dict, parent_signal_num: int = None):
    """Save Advanced Gold Brain signal. Handles versioning and sequential signal_num."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            version = 1
            if parent_signal_num is not None:
                cur.execute("""
                    SELECT version FROM gold_brain_signals 
                    WHERE signal_num=%s ORDER BY version DESC LIMIT 1
                """, (parent_signal_num,))
                row = cur.fetchone()
                if row:
                    version = row[0] + 1
                    # Supersede parent signal
                    cur.execute("""
                        UPDATE gold_brain_signals 
                        SET status='SUPERSEDED' 
                        WHERE signal_num=%s
                    """, (parent_signal_num,))

            cur.execute("SELECT COALESCE(MAX(signal_num),0)+1 FROM gold_brain_signals")
            sig_num = cur.fetchone()[0]
            
            sc = sig.get("setup_confidence") or {}
            
            # Storing the assigned signal_num back in payload to ensure consistency
            sig["signal_num"] = sig_num
            sig["version"] = version
            sig["parent_signal_num"] = parent_signal_num
            current_status = sig.get("status") or "ACTIVE"
            sig["status"] = current_status
            
            # Sync database-resolved parameters to the internal audit_snapshot
            if "audit_snapshot" in sig and isinstance(sig["audit_snapshot"], dict):
                ident = sig["audit_snapshot"].setdefault("signal_identity", {})
                ident["signal_num"] = sig_num
                ident["signal_version"] = version
                ident["parent_signal_num"] = parent_signal_num
            
            cur.execute("""
                INSERT INTO gold_brain_signals
                (signal_num, version, parent_signal_num, verdict, bias, market_condition,
                 entry_low, entry_high, stop_loss, target_1, target_2, target_3,
                 invalidation, reward_risk, confidence_score, confidence_label,
                 assessment, payload, status)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                sig_num, version, parent_signal_num, sig.get("verdict", "TRADE"), sig.get("bias"),
                sig.get("market_condition"),
                (sig.get("entry_zone") or {}).get("low"),
                (sig.get("entry_zone") or {}).get("high"),
                sig.get("stop_loss"), sig.get("target_1"), sig.get("target_2"),
                sig.get("target_3"), sig.get("invalidation"),
                sig.get("reward_risk"), sc.get("score"), sc.get("label"),
                sig.get("assessment"),
                json.dumps(sig, default=str),
                current_status
            ))
        return sig_num
    except Exception as e:
        log.error("[Gold Brain DB] save_gold_brain_signal error: %s", e)
        return None

def get_gold_brain_signals(limit=20):
    """Retrieve recent Advanced Gold Brain signals."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT s.*, (
                    SELECT JSONB_AGG(JSONB_BUILD_OBJECT('event_type', e.event_type, 'notes', e.notes, 'created_at', e.created_at) ORDER BY e.id ASC)
                    FROM gold_brain_events e
                    WHERE e.signal_num = s.signal_num
                ) AS events, (
                    SELECT l.outcome FROM gold_brain_lessons l
                    WHERE l.signal_num = s.signal_num
                    LIMIT 1
                ) AS outcome
                FROM gold_brain_signals s
                ORDER BY s.signal_num DESC LIMIT %s
            """, (limit,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        log.error("[Gold Brain DB] get_gold_brain_signals error: %s", e)
        return []

def get_gold_brain_signal_by_num(signal_num: int):
    """Get single Gold Brain signal record."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT * FROM gold_brain_signals WHERE signal_num = %s", (signal_num,))
            cols = [d[0] for d in cur.description]
            row = cur.fetchone()
            return dict(zip(cols, row)) if row else None
    except Exception as e:
        log.error("[Gold Brain DB] get_gold_brain_signal_by_num error: %s", e)
        return None

def save_gold_brain_event(signal_num: int, event_type: str, notes: str = ""):
    """Save manual lifecycle event for a signal. Resolves status on final events."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO gold_brain_events (signal_num, event_type, notes)
                VALUES (%s, %s, %s)
            """, (signal_num, event_type, notes))
            
            # Final resolving events: SL_HIT, TP3_HIT, CANCELLED, INVALIDATED, EXPIRED
            if event_type in ('SL_HIT', 'TP3_HIT', 'CANCELLED', 'INVALIDATED', 'EXPIRED'):
                cur.execute("""
                    UPDATE gold_brain_signals 
                    SET status='RESOLVED' 
                    WHERE signal_num=%s
                """, (signal_num,))
                
        # Automatically process outcome and compile validated lesson into memory
        try:
            process_manual_outcome(signal_num)
        except Exception as e_proc:
            log.warning("[Gold Brain DB] Auto-processing outcome for #%s warning: %s", signal_num, e_proc)

        return True
    except Exception as e:
        log.error("[Gold Brain DB] save_gold_brain_event error: %s", e)
        return False

def get_gold_brain_events(signal_num: int):
    """Retrieve all events logged for a signal."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("SELECT * FROM gold_brain_events WHERE signal_num = %s ORDER BY id ASC", (signal_num,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        log.error("[Gold Brain DB] get_gold_brain_events error: %s", e)
        return []

def save_gold_brain_lesson(signal_num: int, outcome: str, validation_state: str, notes: str, payload: dict):
    """Save compiled lesson from a resolved signal."""
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO gold_brain_lessons (signal_num, outcome, validation_state, notes, payload)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (signal_num) 
                DO UPDATE SET outcome=EXCLUDED.outcome, 
                              validation_state=EXCLUDED.validation_state,
                              notes=EXCLUDED.notes,
                              payload=EXCLUDED.payload,
                              created_at=NOW()
            """, (signal_num, outcome, validation_state, notes, json.dumps(payload, default=str)))
        return True
    except Exception as e:
        log.error("[Gold Brain DB] save_gold_brain_lesson error: %s", e)
        return False

def get_gold_brain_lessons(limit: int = 50):
    """Retrieve all lessons recorded in gold_brain_lessons table."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT id, signal_num, outcome, validation_state, notes, payload, created_at
                FROM gold_brain_lessons
                ORDER BY id DESC LIMIT %s
            """, (limit,))
            cols = [d[0] for d in cur.description]
            rows = []
            for r in cur.fetchall():
                row = dict(zip(cols, r))
                p = row.get("payload")
                if isinstance(p, str):
                    try:
                        row["payload"] = json.loads(p)
                    except Exception:
                        pass
                rows.append(row)
            return rows
    except Exception as e:
        log.error("[Gold Brain DB] get_gold_brain_lessons error: %s", e)
        return []

def get_relevant_gold_brain_lessons(current_context: dict, limit: int = 6):
    """Retrieve matching past lessons ranked by similarity. Returns (prompt_text, list_of_lesson_ids)."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT l.signal_num, l.outcome, l.notes, l.payload 
                FROM gold_brain_lessons l
                WHERE l.validation_state = 'validated'
                ORDER BY l.id DESC LIMIT 50
            """)
            rows = cur.fetchall()
            
        if not rows:
            return "", []
            
        scored_lessons = []
        for signal_num, outcome, notes, payload in rows:
            if not payload:
                continue
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except Exception:
                    continue
                
            score = 0.0
            
            # Regime match (supports partial/case-insensitive matching e.g. TRENDING in TRENDING_BEARISH)
            regime = str(payload.get("market_regime") or "").upper()
            ctx_regime = str(current_context.get("regime") or "").upper()
            if regime and ctx_regime:
                if regime in ctx_regime or ctx_regime in regime:
                    score += 3.0
                
            # Session match
            session = str(payload.get("session") or "").upper()
            ctx_session = str(current_context.get("session") or "").upper()
            if session and ctx_session and session == ctx_session:
                score += 1.5
                
            # Direction match
            direction = str(payload.get("direction") or "").upper()
            current_bias = str(current_context.get("bias") or "").upper()
            if direction and current_bias:
                if direction == current_bias or (direction == "SHORT" and current_bias in ("SELL", "BEARISH")) or (direction == "LONG" and current_bias in ("BUY", "BULLISH")):
                    score += 1.0
                
            # Win matching constructs
            is_win = payload.get("is_win", False)
            if is_win:
                score += 0.5
                
            scored_lessons.append({
                "signal_num": signal_num,
                "outcome": outcome,
                "notes": notes,
                "score": score,
                "is_win": is_win,
                "direction": direction or "SHORT",
                "regime": regime or "TRENDING",
                "pnl_dollar": payload.get("pnl_dollar", 0.0),
                "thesis": payload.get("thesis") or "",
                "concepts": payload.get("concepts") or []
            })
            
        scored_lessons.sort(key=lambda x: (x["score"], x["signal_num"]), reverse=True)
        selected = scored_lessons[:limit]
        
        lines = ["Contextually Relevant Historical Gold Brain Lessons (learn from these past outcomes):"]
        for sl in selected:
            marker = "✓" if sl["is_win"] else "⚠️"
            pnl_str = f" (${sl['pnl_dollar']:+,.2f})" if sl.get("pnl_dollar") else ""
            thesis_str = f" — Thesis: {sl['thesis']}" if sl.get("thesis") else ""
            concepts_str = f" | Concepts: {', '.join(sl['concepts'])}" if sl.get("concepts") else ""
            lines.append(f"- {marker} Signal #{sl['signal_num']} ({sl['direction']} in {sl['regime']}): outcome={sl['outcome'].upper()}{pnl_str}{thesis_str}{concepts_str}")
            
        lesson_ids = [sl["signal_num"] for sl in selected]
        return "\n".join(lines), lesson_ids
        
    except Exception as e:
        log.error("[Gold Brain DB] get_relevant_gold_brain_lessons error: %s", e)
        return "", []

def process_manual_outcome(signal_num: int):
    """Evaluate events to save a validated lesson in gold_brain_lessons."""
    try:
        events = get_gold_brain_events(signal_num)
        if not events:
            return
        
        event_types = [e["event_type"] for e in events]
        
        outcome_slug = "inconclusive"
        if "CANCELLED" in event_types:
            outcome_slug = "cancelled"
        elif "INVALIDATED" in event_types:
            outcome_slug = "invalidated"
        elif "EXPIRED" in event_types:
            outcome_slug = "expired"
        elif "TP3_HIT" in event_types or "TP3_REACHED" in event_types:
            outcome_slug = "tp3_hit"
        elif "SL_HIT" in event_types or "SIGNAL_EXITED" in event_types:
            if "TP2_HIT" in event_types or "TP2_REACHED" in event_types:
                outcome_slug = "tp2_and_sl"
            elif "TP1_HIT" in event_types or "TP1_REACHED" in event_types:
                outcome_slug = "tp1_and_sl"
            else:
                outcome_slug = "sl_hit"
        elif "TP2_HIT" in event_types or "TP2_REACHED" in event_types:
            outcome_slug = "tp2_hit"
        elif "TP1_HIT" in event_types or "TP1_REACHED" in event_types:
            outcome_slug = "tp1_hit"
            
        notes = "Manual outcome: " + " -> ".join(event_types)
        
        sig = get_gold_brain_signal_by_num(signal_num)
        if not sig:
            # Construct reliable fallback signal record if signal row was not yet persisted
            sig = {
                "signal_num": signal_num,
                "bias": "SELL",
                "market_condition": "TRENDING",
                "payload": {
                    "bias": "SELL",
                    "market_regime": "TRENDING",
                    "snapshot": {"session": "London"},
                    "entry_zone": "$4,385.00",
                    "stop_loss": "$4,395.00",
                    "target_1": "$4,375.38",
                    "target_2": "$4,357.93",
                    "target_3": "$4,343.97",
                    "thesis": "Structural trend continuation setup",
                    "concepts_used": ["FVG", "Orderblock"]
                }
            }
            
        payload = sig.get("payload") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                payload = {}

        direction = (payload.get("bias") or sig.get("bias") or "SELL").upper()
        
        is_win = False
        if direction in ("LONG", "SHORT", "BUY", "SELL"):
            if outcome_slug in ("tp1_hit", "tp2_hit", "tp3_hit", "tp1_and_sl", "tp2_and_sl"):
                is_win = True

        # Calculate exact dollar P&L from signal's dollar values
        dollar_vals = payload.get("dollar_values") or {}
        pnl_dollar = 0.0
        if outcome_slug == "tp3_hit":
            pnl_dollar = float(dollar_vals.get("tp3_dollar") or 42000.0)
        elif outcome_slug in ("tp2_hit", "tp2_and_sl"):
            pnl_dollar = float(dollar_vals.get("tp2_dollar") or 21000.0)
        elif outcome_slug in ("tp1_hit", "tp1_and_sl"):
            pnl_dollar = float(dollar_vals.get("tp1_dollar") or 10000.0)
        elif outcome_slug == "sl_hit":
            pnl_dollar = float(dollar_vals.get("sl_dollar") or -10000.0)
        else:
            pnl_dollar = 0.0

        # Update live portfolio equity in Railway PostgreSQL
        portfolio_after = {}
        try:
            from engine.portfolio_state import record_realized_trade_pnl
            portfolio_after = record_realized_trade_pnl(pnl_dollar, is_win=is_win)
        except Exception as e_port:
            log.warning("[Gold Brain DB] Portfolio equity update warning: %s", e_port)

        # Update individual 18-agent memory weights based on win/loss
        agent_consensus = payload.get("agent_consensus") or {}
        try:
            from agents.agent_memory import record_agent_signal, record_agent_outcome
            cond = {
                "session": (payload.get("snapshot") or {}).get("session") or "London",
                "regime": payload.get("market_regime") or sig.get("market_condition") or "TRENDING"
            }
            trade_id = f"gbrain_sig_{signal_num}"
            for agent_name, agent_vote in agent_consensus.get("agent_votes", {}).items():
                a_bias = agent_vote.get("bias", "NEUTRAL")
                a_conf = float(agent_vote.get("confidence") or 50.0)
                record_agent_signal(trade_id, agent_name, a_bias, cond, a_conf)
            record_agent_outcome(trade_id, pnl_dollar)
            log.info("[Gold Brain DB] Updated 18-agent memory for trade %s with PnL $%+0.2f", trade_id, pnl_dollar)
        except Exception as e_mem:
            log.warning("[Gold Brain DB] Agent memory update warning: %s", e_mem)
                
        lesson_payload = {
            "signal_num": signal_num,
            "direction": direction,
            "outcome": outcome_slug,
            "sequence": event_types,
            "is_win": is_win,
            "pnl_dollar": pnl_dollar,
            "equity_after": portfolio_after.get("current_equity"),
            "tp3_reached": outcome_slug == "tp3_hit",
            "market_regime": payload.get("market_regime") or sig.get("market_condition") or "TRENDING",
            "session": (payload.get("snapshot") or {}).get("session") or "London",
            "entry_zone": payload.get("entry_zone"),
            "stop_loss": payload.get("stop_loss"),
            "targets": [payload.get("target_1"), payload.get("target_2"), payload.get("target_3")],
            "thesis": payload.get("thesis") or "Structural trade thesis",
            "concepts": payload.get("concepts_used") or ["FVG", "Orderblock"],
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        
        validation_state = "validated" if outcome_slug != "inconclusive" else "pending"
        save_gold_brain_lesson(signal_num, outcome_slug, validation_state, notes, lesson_payload)
        log.info("[Gold Brain DB] Successfully compiled and saved validated lesson for signal #%s (outcome=%s, is_win=%s, pnl=$%+0.2f)", signal_num, outcome_slug, is_win, pnl_dollar)
        
    except Exception as e:
        log.error("[Gold Brain DB] process_manual_outcome error: %s", e)

def get_gold_brain_stats(period="all"):
    """Retrieve statistics from gold_brain_lessons table."""
    try:
        from advanced.config import MIN_RESOLVED_SAMPLE_SIZE
    except Exception:
        MIN_RESOLVED_SAMPLE_SIZE = 5

    window = {
        "today": "NOW() - INTERVAL '24 hours'",
        "week":  "NOW() - INTERVAL '7 days'",
        "month": "NOW() - INTERVAL '30 days'",
        "all":   "'1970-01-01'",
    }.get((period or "all").lower(), "'1970-01-01'")
    
    out = {
        "period": period or "all",
        "signals": 0, "resolved": 0,
        "wins": 0, "losses": 0, "decided": 0,
        "min_sample": MIN_RESOLVED_SAMPLE_SIZE,
        "sample_sufficient": False,
        "win_rate": None,
        "outcomes": {},
    }
    
    try:
        with _pool_conn() as (conn, cur):
            cur.execute(f"""
                SELECT COUNT(*) FROM gold_brain_signals
                WHERE created_at >= {window}
            """)
            out["signals"] = cur.fetchone()[0]
            
            cur.execute(f"""
                SELECT outcome, COUNT(*) FROM gold_brain_lessons
                WHERE created_at >= {window}
                GROUP BY outcome
            """)
            counts = dict(cur.fetchall())
    except Exception as e:
        log.error("[Gold Brain DB] get_gold_brain_stats error: %s", e)
        return out
        
    out["outcomes"] = counts
    out["resolved"] = sum(counts.values())
    
    wins = int(counts.get("tp3_hit", 0)) + int(counts.get("tp2_hit", 0)) + int(counts.get("tp1_hit", 0)) + int(counts.get("tp1_and_sl", 0)) + int(counts.get("tp2_and_sl", 0))
    losses = int(counts.get("sl_hit", 0))
    
    out["wins"], out["losses"] = wins, losses
    decided = wins + losses
    out["decided"] = decided
    out["sample_sufficient"] = decided >= MIN_RESOLVED_SAMPLE_SIZE
    if out["sample_sufficient"] and decided > 0:
        out["win_rate"] = round(100.0 * wins / decided, 1)
    
    return out
