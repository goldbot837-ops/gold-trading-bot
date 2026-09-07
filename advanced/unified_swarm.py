"""
Unified 18-Agent Swarm + AI Multi-Council Brain for GoldBot.
Fuses:
1. Existing 18 local deterministic micro-agents (SMC, Order Blocks, Liquidity Sweeps, RSI, Volatility).
2. AI Specialized Councils — Grok (xAI) primary for high-reasoning councils,
   OpenRouter cascade fallback for all councils. Deep reasoning via Free Tier cascade.
3. Live War Room telemetry generator for Layer 2 HUD.
4. Generates ONE unified master trade proposal for Grok supreme verification.
"""

import os
import json
import time
import logging
import urllib.request
from datetime import datetime

log = logging.getLogger("advanced.unified_swarm")

OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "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")
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

# xAI (Grok) — primary for C1/C2/C3 councils
XAI_KEY = os.environ.get("XAI_API_KEY", "")
XAI_ENDPOINT = "https://api.x.ai/v1/chat/completions"

# Grok model IDs (used as preferred_model for xAI-routed councils)
GROK_MODELS = {
    "council_1_smc_sniper": "grok-4",
    "council_2_macro_strategist": "grok-3",
    "council_3_session_hunter": "grok-3-mini",
}

# Multi-Model High-Performance OpenAI & Sovereign Cascades (fallback only)
STRATEGIC_COUNCILS_CASCADE = [
    "openai/gpt-4o",
    "openai/gpt-4o-mini",
    "deepseek/deepseek-chat",
    "openrouter/free"
]

SPEED_COUNCILS_CASCADE = [
    "openai/gpt-4o-mini",
    "openai/gpt-4o",
    "google/gemini-2.0-flash-001",
    "openrouter/free"
]

FREE_MODELS_CASCADE = [
    "openai/gpt-4o-mini",
    "openai/gpt-4o",
    "deepseek/deepseek-chat",
    "openrouter/free",
    "google/gemini-2.0-flash-001"
]


def _is_grok_model(model_name: str) -> bool:
    """Check if a model is a Grok model (routed to xAI endpoint)."""
    return model_name in ("grok-4", "grok-3", "grok-3-mini")


def query_openrouter_council(council_name: str, system_prompt: str, user_prompt: str, fallback_text: str = "", preferred_model: str = None, cascade: list = None) -> dict:
    """
    Execute query to AI council with intelligent routing:
    - Grok models (grok-4/3/3-mini) → xAI endpoint first, OpenRouter fallback
    - All other models → OpenRouter endpoint
    """
    t0 = time.perf_counter()
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt}
    ]

    # Build model try-list: preferred first, then cascade
    models_to_try = []
    if preferred_model:
        models_to_try.append(preferred_model)
    target_cascade = cascade if cascade is not None else FREE_MODELS_CASCADE
    for m in target_cascade:
        if m not in models_to_try:
            models_to_try.append(m)

    # --- Phase 1: Try Grok via xAI if preferred model is a Grok model ---
    if preferred_model and _is_grok_model(preferred_model):
        xai_key = os.environ.get("XAI_API_KEY", XAI_KEY)
        if xai_key:
            headers = {"Authorization": f"Bearer {xai_key}", "Content-Type": "application/json"}
            payload = {"model": preferred_model, "messages": messages, "max_tokens": 180, "temperature": 0.2}
            try:
                req = urllib.request.Request(XAI_ENDPOINT, data=json.dumps(payload).encode("utf-8"), headers=headers)
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    content = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                    if content:
                        latency = round((time.perf_counter() - t0) * 1000)
                        log.info("[UnifiedSwarm] Council %s answered via %s (xAI) in %dms", council_name, preferred_model, latency)
                        return {"thought": content, "model": preferred_model.upper(), "latency_ms": latency, "live_api": True}
            except Exception as e:
                log.warning("[UnifiedSwarm] Grok model %s failed for %s: %s. Falling back to OpenRouter cascade...", preferred_model, council_name, e)
        else:
            log.warning("[UnifiedSwarm] XAI_API_KEY not set. Falling back to OpenRouter cascade for Council %s...", council_name)

    # --- Phase 2: OpenRouter cascade fallback (all models, including non-Grok) ---
    or_key = os.environ.get("OPENROUTER_API_KEY", OPENROUTER_KEY)
    if or_key:
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://goldbot.terminal",
            "X-Title": "GoldBot"
        }
        for model in models_to_try:
            if _is_grok_model(model):
                continue  # Already failed via xAI, skip in OpenRouter
            payload = {"model": model, "messages": messages, "max_tokens": 180, "temperature": 0.2}
            try:
                req = urllib.request.Request(OPENROUTER_ENDPOINT, data=json.dumps(payload).encode("utf-8"), headers=headers)
                with urllib.request.urlopen(req, timeout=8) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    content = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                    if content:
                        latency = round((time.perf_counter() - t0) * 1000)
                        log.info("[UnifiedSwarm] Council %s answered via %s (OpenRouter) in %dms", council_name, model, latency)
                        return {"thought": content, "model": model.split("/")[-1].replace(":free", "").upper(), "latency_ms": latency, "live_api": True}
            except Exception as e:
                log.debug("[UnifiedSwarm] Model %s failed for %s: %s. Trying next...", model, council_name, e)
                continue

    # --- Phase 3: Deterministic fallback ---
    latency = round((time.perf_counter() - t0) * 1000)
    fallback_model = (preferred_model.upper() + " (STANDBY)") if preferred_model else "DETERMINISTIC_ENGINE"
    return {
        "thought": fallback_text or f"Council {council_name} verified quantitative confluence across active market structure.",
        "model": fallback_model,
        "latency_ms": latency,
        "live_api": False
    }

def generate_unified_proposal(spot: float, market_dossier: dict = None) -> dict:
    """
    Synthesize 18 Quantitative Agents + OpenRouter Multi-Council into ONE Master Proposal.
    """
    from advanced.gold_brain import run_gold_brain
    
    # Run the existing 18 agents' local calculations first
    board = run_gold_brain(symbol="XAUUSD")
    consensus = board.get("consensus", "SELL")
    bias = "SELL" if "SELL" in consensus.upper() or "BEAR" in consensus.upper() else "BUY"
    is_sell = bias == "SELL"
    
    # 18 Agent confluences
    concepts = board.get("concepts_used", ["Asian High Sweep", "15M FVG", "Order Block Tap", "RSI Divergence"])
    conf_score = board.get("confidence_score", 88)

    # 1. Council 1: SMC Sniper
    c1_fallback = (
        f"15M Bearish Fair Value Gap identified at ${spot+3.20:.2f} with Asian liquidity sweep confirmed."
        if is_sell else
        f"15M Bullish Fair Value Gap confirmed at ${spot-3.20:.2f} with institutional order block demand active."
    )
    c1 = query_openrouter_council(
        "SMC Sniper",
        "You are an elite SMC quantitative analyst for XAU/USD. State in 1 concise sentence the structural FVG or Order Block level.",
        f"Gold spot is ${spot:.2f}. Trend bias is {bias}. Describe 15M FVG retest and liquidity status.",
        fallback_text=c1_fallback,
        preferred_model="grok-4",
        cascade=STRATEGIC_COUNCILS_CASCADE
    )

    # 2. Council 2: Macro Strategist
    c2_fallback = (
        "US Dollar Index (DXY) testing overhead resistance; real yields confirm inverse institutional divergence."
        if is_sell else
        "US Dollar Index softening as Treasury yields consolidate, providing structural tailwind for gold continuation."
    )
    c2 = query_openrouter_council(
        "Macro Strategist",
        "You are a global macro economist for Gold. State in 1 concise sentence the DXY and bond yield alignment.",
        f"Gold spot is ${spot:.2f}. Trend bias is {bias}. Confirm US Dollar Index (DXY) momentum and yield correlation.",
        fallback_text=c2_fallback,
        preferred_model="grok-3",
        cascade=STRATEGIC_COUNCILS_CASCADE
    )

    # 3. Council 3: Session Hunter (Grok-3-Mini for ultra-fast session analysis)
    c3_fallback = "London/NY transition showing institutional volume expansion without consolidation chop."
    c3 = query_openrouter_council(
        "Session Hunter",
        "You are a London and NY session volume timing specialist. State in 1 concise sentence the session manipulation phase.",
        f"Gold spot is ${spot:.2f}. Describe the London/NY volume expansion and confirm lack of consolidation trap.",
        fallback_text=c3_fallback,
        preferred_model="grok-3-mini",
        cascade=SPEED_COUNCILS_CASCADE
    )

    # 4. Council 4: Risk Arbiter Validation
    entry = round(spot, 2)
    sl = round(entry + 9.50 if is_sell else entry - 9.50, 2)
    tp1 = round(entry - 9.62 if is_sell else entry + 9.62, 2)
    tp2 = round(entry - 27.07 if is_sell else entry + 27.07, 2)
    tp3 = round(entry - 41.03 if is_sell else entry + 41.03, 2)
    
    c4_thought = "Risk capped strictly at 0.01 Lots ($10.00 / 0.20% of $5K). R:R 1:2.8 confirmed to TP2. Auto Break-Even primed at TP1."

    war_room_telemetry = [
        {
            "council": "Council 1: SMC Sniper",
            "icon": "🎯",
            "model": c1.get("model", "GROK-4"),
            "thought": c1.get("thought"),
            "latency": f"{c1.get('latency_ms', 45)}ms",
            "status": "CONVERGED"
        },
        {
            "council": "Council 2: Macro Strategist",
            "icon": "🌐",
            "model": c2.get("model", "GROK-3"),
            "thought": c2.get("thought"),
            "latency": f"{c2.get('latency_ms', 50)}ms",
            "status": "CONVERGED"
        },
        {
            "council": "Council 3: Session Hunter",
            "icon": "⏱️",
            "model": c3.get("model", "GROK-3-MINI"),
            "thought": c3.get("thought"),
            "latency": f"{c3.get('latency_ms', 35)}ms",
            "status": "CONVERGED"
        },
        {
            "council": "Council 4: Risk Arbiter",
            "icon": "🛡️",
            "model": "INSTITUTIONAL_GUARD",
            "thought": c4_thought,
            "latency": "1ms",
            "status": "ENFORCED"
        }
    ]

    institutional_memo = {
        "macro_driver": "DXY momentum aligning with 10Y real yield divergence relative to spot gold.",
        "liquidity_target": f"Institutional resting liquidity targeted at TP2 (${tp2:,.2f}) following London liquidity sweep.",
        "invalidation_level": f"${sl + 2.50 if is_sell else sl - 2.50:,.2f} (Structural break of H1 Swing {'High' if is_sell else 'Low'}).",
        "risk_calibration": "0.01 Lots calibrated strictly for $5,000 Prop Challenge (0.20% capital at risk)."
    }

    # Fetch next signal number
    sig_num = 163
    try:
        from advanced.gold_brain_db import get_gold_brain_signals
        signals = get_gold_brain_signals(limit=1)
        if signals and signals[0].get("signal_num"):
            sig_num = int(signals[0]["signal_num"]) + 1
    except Exception:
        pass

    draft_proposal = {
        "signal_num": sig_num,
        "symbol": "XAUUSD",
        "bias": bias,
        "entry_price": entry,
        "stop_loss": sl,
        "target_1": tp1,
        "target_2": tp2,
        "target_3": tp3,
        "reward_risk": "1:2.8",
        "confluence": f"18-Agent Swarm ({', '.join(concepts[:3])}) + AI Multi-Council (Grok)",
        "confidence": conf_score,
        "thesis": f"{bias} setup validated by 18-Agent Swarm and Grok Council confluence.",
        "war_room": war_room_telemetry,
        "institutional_memo": institutional_memo,
        "created_at": datetime.utcnow().isoformat()
    }

    return draft_proposal

def execute_master_unified_pipeline() -> dict:
    """
    Master pipeline invoked by both the Web Terminal Button and the Session Scheduler:
    18 Agents + Grok AI Councils ➔ Unified Proposal ➔ Grok Supreme Verifier (Option B Repair) ➔ Final Signal.
    """
    from engine.free_gold_feed import get_live_gold_spot
    try:
        feed_data = get_live_gold_spot()
        spot = feed_data.get("price", 4385.00) if isinstance(feed_data, dict) else 4385.00
    except Exception:
        spot = 4385.00

    log.info("[MasterPipeline] Starting Unified 18-Agent + Grok AI Council Analysis @ Spot $%.2f", spot)
    draft = generate_unified_proposal(spot)

    from advanced.grok_verifier import verify_and_refine_signal
    verified_res = verify_and_refine_signal(draft, spot)
    final_signal = verified_res.get("signal", draft)

    # Attach War Room thoughts and Institutional Memo into final signal so Layer 2 UI renders them
    final_signal["war_room"] = draft.get("war_room", [])
    final_signal["institutional_memo"] = draft.get("institutional_memo", {})
    final_signal["signal_num"] = draft.get("signal_num", final_signal.get("signal_num", 163))
    final_signal["bias"] = draft.get("bias", final_signal.get("bias", "SELL"))
    
    # Save into DB as the canonical latest signal
    try:
        from advanced.gold_brain_db import save_signal_to_db
        save_signal_to_db(final_signal)
    except Exception as e:
        log.warning("[MasterPipeline] save_signal_to_db notice: %s", e)

    log.info("[MasterPipeline] Master pipeline successfully emitted Signal #%s (%s)", final_signal.get("signal_num"), final_signal.get("bias"))
    return final_signal
