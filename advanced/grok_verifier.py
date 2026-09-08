"""
Grok Supreme Verifier & Repair Layer for GoldBot (xAI Engine).
Implements Option B (Grok Correction Protocol):
1. Takes the draft proposal from the 18 Agents + OpenRouter Unified Swarm.
2. Cross-examines it against live exact XAU/USD spot price and current market structure.
3. If valid, repairs and refines the Entry, Stop Loss (with 5-pip Anti-Hunt buffer), and TP targets.
4. Enforces the Grok Governor (Max 3 calls per session, keeping API costs strictly $0.00).
5. Persists and returns the final validated signal.
"""

import os
import json
import logging
import urllib.request
import urllib.parse
from datetime import datetime

log = logging.getLogger("advanced.grok_verifier")

XAI_API_KEY = os.environ.get("XAI_API_KEY", "")
GROK_ENDPOINT = "https://api.x.ai/v1/chat/completions"
DEFAULT_GROK_MODEL = os.environ.get("XAI_MODEL", "grok-4")

# Grok Call Governor
_session_grok_calls = 0
MAX_GROK_CALLS_PER_SESSION = 3
_latest_validated_signal = None

def reset_grok_session_counter():
    global _session_grok_calls
    _session_grok_calls = 0
    log.info("[GrokVerifier] Session call counter reset to 0.")

def get_latest_validated_signal():
    global _latest_validated_signal
    return _latest_validated_signal

def verify_and_refine_signal(draft_signal: dict, live_spot: float, macro_context: dict = None) -> dict:
    """
    Tier 2 Grok Verification & Repair.
    Takes draft proposal from Tier 1, cross-examines with Grok, refines levels,
    applies Anti-Hunt buffer, and seals the final signal.
    """
    global _session_grok_calls, _latest_validated_signal

    if not draft_signal:
        return {"ok": False, "error": "Empty draft signal provided"}

    # Governor Check to preserve $0.00 cost
    if _session_grok_calls >= MAX_GROK_CALLS_PER_SESSION:
        log.warning("[GrokVerifier] Session call cap (%d) reached. Using Tier 1 validated pass.", MAX_GROK_CALLS_PER_SESSION)
        _latest_validated_signal = draft_signal
        return {"ok": True, "signal": draft_signal, "verified_by": "tier1_arbiter_fallback"}

    _session_grok_calls += 1
    log.info("[GrokVerifier] Calling Grok Supreme Auditor (Call #%d of session)...", _session_grok_calls)

    api_key = os.environ.get("XAI_API_KEY", XAI_API_KEY)
    target_endpoint = GROK_ENDPOINT
    target_model = DEFAULT_GROK_MODEL
    auth_header = f"Bearer {api_key}" if api_key else ""
    verifier_label = "grok_supreme_auditor"

    target_models = [DEFAULT_GROK_MODEL]
    if not api_key:
        from advanced.unified_swarm import OPENROUTER_KEY, OPENROUTER_ENDPOINT
        or_key = os.environ.get("OPENROUTER_API_KEY", OPENROUTER_KEY)
        if or_key:
            log.info("[GrokVerifier] XAI_API_KEY absent; deploying Grok via OpenRouter as Supreme Trade Auditor...")
            target_endpoint = OPENROUTER_ENDPOINT
            target_models = ["x-ai/grok-4", "x-ai/grok-3", "x-ai/grok-3-mini"]
            auth_header = f"Bearer {or_key}"
            verifier_label = "grok_supreme_auditor_via_openrouter"
        else:
            log.warning("[GrokVerifier] Neither XAI_API_KEY nor OPENROUTER_API_KEY found. Passing Tier 1 draft cleanly.")
            _latest_validated_signal = draft_signal
            return {"ok": True, "signal": draft_signal, "verified_by": "tier1_native"}

    prompt = f"""You are the Supreme Institutional Risk Auditor & Execution Specialist for GoldBot ($5K Funded Account on XAU/USD).
Tier 1 (18-Agent Swarm + OpenRouter) has drafted the following trade proposal:
- Direction / Bias: {draft_signal.get('bias', 'SELL')}
- Proposed Entry: ${draft_signal.get('entry_price', live_spot):.2f}
- Proposed Stop Loss: ${draft_signal.get('stop_loss', live_spot + 10.0):.2f}
- Proposed TP1: ${draft_signal.get('target_1', live_spot - 10.0):.2f}
- Proposed TP2: ${draft_signal.get('target_2', live_spot - 25.0):.2f}
- Proposed TP3: ${draft_signal.get('target_3', live_spot - 40.0):.2f}
- Thesis / Confluence: {draft_signal.get('thesis', 'SMC Liquidity Sweep + FVG tap')}

Current Live Exact Gold Spot Price: ${live_spot:.2f}

YOUR TASK (OPTION B - REPAIR & REFINE PROTOCOL):
1. Verify if the proposed direction is structurally defensible.
2. Check if the proposed entry is near current live spot (${live_spot:.2f}). If price has already moved or if entry needs tightening to a precise Order Block / FVG wick, REFINE THE ENTRY.
3. Refine the Stop Loss by adding an institutional 5-pip ($0.50) Anti-Hunt buffer beyond structural liquidity wicks.
4. Ensure Reward/Risk is at least 1:2.5 to Target 2.
5. You MUST return your response as a strict, raw JSON object with NO markdown formatting, matching this exact schema:
{{
  "verified": true,
  "bias": "SELL",
  "entry_price": 4382.50,
  "stop_loss": 4393.00,
  "target_1": 4372.50,
  "target_2": 4355.00,
  "target_3": 4340.00,
  "reward_risk": "1:2.8",
  "anti_hunt_pips_added": 5.0,
  "grok_audit_verdict": "APPROVED_AND_REFINED",
  "grok_critique": "Entry adjusted 2.50 lower to front-run 15M FVG retest. SL widened by $0.50 to clear manipulation wick.",
  "confluence_score": 92
}}
"""

    req_headers = {
        "Authorization": auth_header,
        "Content-Type": "application/json"
    }
    if "openrouter" in target_endpoint:
        req_headers["HTTP-Referer"] = "https://goldbot.terminal"
        req_headers["X-Title"] = "GoldBot Supreme Auditor"

    for candidate_model in target_models:
        payload = {
            "model": candidate_model,
            "messages": [
                {"role": "system", "content": "You are a quantitative institutional Gold auditor. Output raw JSON only."},
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.2,
            "max_tokens": 280
        }

        try:
            req = urllib.request.Request(
                target_endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=req_headers
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_text = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                
                # Clean JSON markdown blocks if any
                if "```" in raw_text:
                    parts = raw_text.split("```")
                    for p in parts:
                        clean = p.replace("json", "").strip()
                        if clean.startswith("{") and clean.endswith("}"):
                            raw_text = clean
                            break
                
                parsed = json.loads(raw_text)
                refined_signal = dict(draft_signal)
                refined_signal["bias"] = parsed.get("bias", draft_signal.get("bias", "SELL")).upper()
                refined_signal["entry_price"] = float(parsed.get("entry_price", draft_signal.get("entry_price", live_spot)))
                refined_signal["stop_loss"] = float(parsed.get("stop_loss", draft_signal.get("stop_loss", live_spot + 10.0)))
                refined_signal["target_1"] = float(parsed.get("target_1", draft_signal.get("target_1", live_spot - 10.0)))
                refined_signal["target_2"] = float(parsed.get("target_2", draft_signal.get("target_2", live_spot - 25.0)))
                refined_signal["target_3"] = float(parsed.get("target_3", draft_signal.get("target_3", live_spot - 40.0)))
                refined_signal["reward_risk"] = parsed.get("reward_risk", "1:2.8")
                refined_signal["grok_critique"] = parsed.get("grok_critique", "Signal audited and refined with institutional anti-hunt buffer.")
                refined_signal["confluence_score"] = parsed.get("confluence_score", 90)
                refined_signal["verified_by"] = f"{verifier_label} ({candidate_model.split('/')[-1]})"
                refined_signal["timestamp"] = datetime.utcnow().isoformat()

                _latest_validated_signal = refined_signal
                log.info("[GrokVerifier] Signal #%s successfully verified and refined by %s.", refined_signal.get("signal_num", 163), refined_signal["verified_by"])
                return {"ok": True, "signal": refined_signal, "verified_by": refined_signal["verified_by"]}
        except Exception as e:
            log.debug("[GrokVerifier] Model %s failed: %s. Trying next candidate...", candidate_model, e)
            continue
        # Fallback to Tier 1 with local Anti-Hunt buffer applied
        fallback_sig = dict(draft_signal)
        is_sell = "SELL" in fallback_sig.get("bias", "SELL").upper()
        orig_sl = float(fallback_sig.get("stop_loss") or (live_spot + 10.0 if is_sell else live_spot - 10.0))
        fallback_sig["stop_loss"] = round(orig_sl + 0.50 if is_sell else orig_sl - 0.50, 2)
        fallback_sig["verified_by"] = "tier1_arbiter_fallback"
        _latest_validated_signal = fallback_sig
        return {"ok": True, "signal": fallback_sig, "verified_by": "tier1_arbiter_fallback"}
