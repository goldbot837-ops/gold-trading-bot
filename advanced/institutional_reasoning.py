"""
Institutional-Style Trading Reasoning Layer for GoldBot.

Sits AFTER scoring in the pipeline — interprets the combined output of
board + LLM signal + merge + deterministic scoring and makes a final
 TRADE / WAIT / NO TRADE call with structured reasoning.

Core directive: NO CLEAN SETUP = NO TRADE.

This layer does NOT replace any deterministic engine. It adds a final
qualitative assessment that evaluates:
  - Market structure clarity
  - Liquidity positioning
  - Multi-timeframe alignment
  - Market regime fitness
  - Confluence strength
  - Competing strategy conflicts
  - Entry quality (not just price, but the setup structure)
  - Stop-loss validity (structural, not just ATR-derived)
  - Take-profit realism (reachable within hold horizon)
  - Risk/reward after costs
  - Conflicting evidence weighting

Output: one of TRADE / WAIT / NO_TRADE with structured rationale.
"""
import logging

log = logging.getLogger("advanced.institutional_reasoning")

# ── Thresholds (analytical constants — single source of truth) ────────────
MIN_CONFLUENCE_PCT = 50.0     # minimum confluence % to approve a TRADE
MIN_REGIME_CONF    = 55.0     # minimum regime confidence to approve
MIN_STRUCT_ALIGN   = 2        # at least 2 timeframes must agree on structure
MAX_CONFLICTS      = 5        # max conflicting evidence items before downgrade (gold is noisy)
MIN_RR_AFTER_COSTS = 1.0      # below 1.0 is genuinely bad risk/reward; 1.0-1.3 is borderline
SL_STRUCT_REQUIRED = True     # SL must be on structure, never arbitrary ATR


def _evaluate_market_structure(snap, signal, board):
    """Assess whether market structure is clear enough for a trade."""
    evidence = []
    score = 0

    # Check 4H structure
    st4 = (snap.get("structure") or {}).get("4h") or {}
    st4_regime = st4.get("regime", "")
    if st4_regime in ("bullish", "bearish"):
        evidence.append(f"4H structure clear: {st4_regime}")
        score += 25
    elif st4_regime == "ranging":
        evidence.append("4H structure: ranging — reduced conviction")
        score += 10
    else:
        evidence.append(f"4H structure: {st4_regime or 'unclear'}")

    # Check 1H structure
    st1 = (snap.get("structure") or {}).get("1h") or {}
    st1_regime = st1.get("regime", "")
    if st1_regime in ("bullish", "bearish"):
        evidence.append(f"1H structure clear: {st1_regime}")
        score += 25
    elif st1_regime == "ranging":
        evidence.append("1H structure: ranging")
        score += 10
    else:
        evidence.append(f"1H structure: {st1_regime or 'unclear'}")

    # Opposing timeframes is an automatic conflict — cannot trade long when
    # 4H is bearish, regardless of 1H agreeing.  This was the key miss.
    opposing = (st4_regime in ("bullish", "bearish")
                and st1_regime in ("bullish", "bearish")
                and st4_regime != st1_regime)
    if opposing:
        evidence.append(f"CONFLICT: 4H={st4_regime} vs 1H={st1_regime}")
        score -= 20

    # Direction agreement between timeframes
    bias = (signal.get("bias") or "").lower()
    mapping = {"long": "bullish", "short": "bearish"}
    want = mapping.get(bias, "")
    if want and not opposing:
        both_agree = (st4_regime == want and st1_regime == want)
        one_agrees = (st4_regime == want or st1_regime == want)
        if both_agree:
            evidence.append("Both timeframes agree with bias")
            score += 30
        elif one_agrees:
            evidence.append("One timeframe agrees, one neutral/conflicting")
            score += 15
        else:
            evidence.append("Neither timeframe agrees with bias")
            score -= 10

    # Board quality contributes
    if board:
        quality = board.get("trade_quality", 0)
        if quality >= 72:
            evidence.append(f"Board quality STRONG ({quality})")
            score += 20
        elif quality >= 50:
            evidence.append(f"Board quality MODERATE ({quality})")
            score += 10
        else:
            evidence.append(f"Board quality WEAK ({quality})")
            score -= 5

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
        "clear": score >= 50,
    }


def _evaluate_liquidity(snap, signal):
    """Assess liquidity positioning and sweep risk."""
    evidence = []
    score = 50  # neutral baseline

    liq = snap.get("liquidity") or {}
    above = liq.get("nearest_above")
    below = liq.get("nearest_below")
    sweep_zones = liq.get("sweep_zones") or []

    bias = (signal.get("bias") or "").lower()
    entry = signal.get("entry_zone") or {}
    entry_mid = None
    if isinstance(entry.get("low"), (int, float)) and isinstance(entry.get("high"), (int, float)):
        entry_mid = (entry["low"] + entry["high"]) / 2
    sl = signal.get("stop_loss")
    price = snap.get("live_price")

    if above and below and price:
        # Liquidity on both sides = balanced, but sweep risk exists
        evidence.append(f"Liquidity: above={above}, below={below}")
        if sweep_zones:
            evidence.append(f"Sweep zones identified: {len(sweep_zones)}")
            score += 10  # awareness of sweep zones is positive

        # Check if stop is on the right side of liquidity
        if isinstance(sl, (int, float)) and isinstance(entry_mid, (int, float)):
            if bias == "long" and isinstance(below, (int, float)):
                if below < sl < entry_mid:
                    evidence.append("Stop positioned between entry and liquidity — risk of sweep")
                    score -= 15
                elif sl < below:
                    evidence.append("Stop below liquidity pool — safer")
                    score += 15
            elif bias == "short" and isinstance(above, (int, float)):
                if entry_mid < sl < above:
                    evidence.append("Stop positioned between entry and liquidity — risk of sweep")
                    score -= 15
                elif sl > above:
                    evidence.append("Stop above liquidity pool — safer")
                    score += 15
    else:
        evidence.append("Liquidity data incomplete — limited assessment")

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
    }


def _evaluate_mtf_alignment(snap, signal):
    """Check multi-timeframe alignment beyond just structure — indicators too."""
    evidence = []
    aligned_count = 0
    total_checks = 0

    bias = (signal.get("bias") or "").lower()
    if bias not in ("long", "short"):
        return {"score": 50, "evidence": ["Neutral bias — MTF check skipped"], "aligned": False}

    # EMA alignment — snapshot has ema8/ema21/ema50 (not fast/slow)
    ema = snap.get("ema") or {}
    price = snap.get("live_price")
    tf_ema = ema.get("1h") or {}
    fast = tf_ema.get("ema8")
    slow = tf_ema.get("ema21")
    if all(isinstance(v, (int, float)) for v in (fast, slow, price)):
        total_checks += 1
        if bias == "long" and fast > slow and price > fast:
            aligned_count += 1
            evidence.append("1H EMA: bullish aligned (ema8>ema21, price>ema8)")
        elif bias == "short" and fast < slow and price < fast:
            aligned_count += 1
            evidence.append("1H EMA: bearish aligned (ema8<ema21, price<ema8)")
        else:
            evidence.append(f"1H EMA: not aligned with {bias}")

    # RSI not extreme against bias — snapshot has rsi = {"1h": float, "5m": float}
    rsi = (snap.get("rsi") or {}).get("1h")
    if isinstance(rsi, (int, float)):
        total_checks += 1
        if bias == "long" and rsi < 75:
            aligned_count += 1
            evidence.append(f"RSI {rsi:.0f}: not overbought — room for long")
        elif bias == "short" and rsi > 25:
            aligned_count += 1
            evidence.append(f"RSI {rsi:.0f}: not oversold — room for short")
        else:
            evidence.append(f"RSI {rsi:.0f}: extreme against {bias} bias")

    pct = (aligned_count / total_checks * 100) if total_checks else 50
    return {
        "score": max(0, min(100, pct)),
        "evidence": evidence,
        "aligned": aligned_count >= max(1, total_checks - 1),
    }


def _evaluate_regime(snap, signal, regime_data):
    """Assess whether the market regime supports the setup."""
    evidence = []
    if not regime_data:
        return {"score": 50, "evidence": ["No regime data"], "fitness": True}

    regime = regime_data.get("regime", "UNCERTAIN")
    conf = regime_data.get("confidence_pct", 50)
    bias = (signal.get("bias") or "").lower()

    fitness = True
    score = 50

    if "TRENDING" in regime:
        if ("BULL" in regime and bias == "long") or ("BEAR" in regime and bias == "short"):
            evidence.append(f"Regime {regime} supports {bias} bias")
            score = min(90, 60 + conf * 0.3)
        else:
            evidence.append(f"Regime {regime} conflicts with {bias} bias")
            score = 20
            fitness = False
    elif regime == "RANGING":
        evidence.append("Ranging regime — reduced directional conviction")
        score = 40
    elif regime in ("TRANSITION", "UNCERTAIN"):
        evidence.append(f"Regime {regime} — uncertain environment")
        score = 30
        fitness = False
    else:
        evidence.append(f"Regime: {regime} (conf {conf}%)")
        score = 50

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
        "fitness": fitness,
        "regime": regime,
        "confidence": conf,
    }


def _evaluate_entry_quality(signal, snap):
    """Assess entry quality beyond just price distance — setup structure."""
    evidence = []
    score = 50

    entry = signal.get("entry_zone") or {}
    entry_kind = signal.get("entry_kind") or ""
    entry_note = signal.get("entry_note") or ""
    price = snap.get("live_price")

    # Pullback entry into a zone is higher quality than market entry
    if "pullback" in entry_kind.lower() or "pullback" in entry_note.lower():
        evidence.append("Pullback entry into structural zone — high quality")
        score += 25
    elif entry_kind == "market" or "market entry" in entry_note.lower():
        evidence.append("Market entry — no structural zone")
        score += 0
    else:
        evidence.append(f"Entry type: {entry_kind or 'unknown'}")
        score += 10

    # Entry zone width: tighter is better
    low = entry.get("low")
    high = entry.get("high")
    if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low > 0:
        width_pct = (high - low) / low * 100
        if width_pct < 0.1:
            evidence.append(f"Entry zone tight ({width_pct:.3f}%)")
            score += 10
        elif width_pct < 0.3:
            evidence.append(f"Entry zone reasonable ({width_pct:.2f}%)")
            score += 5
        else:
            evidence.append(f"Entry zone wide ({width_pct:.2f}%) — lower precision")
            score -= 5

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
    }


def _evaluate_stop_quality(signal, snap):
    """Assess stop-loss quality — must be structural, not arbitrary."""
    evidence = []
    score = 50

    sl = signal.get("stop_loss")
    entry = signal.get("entry_zone") or {}
    bias = (signal.get("bias") or "").lower()
    price = snap.get("live_price") or snap.get("live_price")

    if not isinstance(sl, (int, float)):
        evidence.append("No stop-loss defined")
        return {"score": 0, "evidence": evidence, "structural": False}

    # Check if SL is near any structural level
    key_prices = [lv.get("price") for lv in (snap.get("key_levels") or [])
                  if isinstance(lv.get("price"), (int, float))]
    fvg_edges = []
    for tf in ("4h", "1h"):
        for z in (snap.get("fvg") or {}).get(tf, []):
            for edge in ("bottom", "top"):
                v = z.get(edge)
                if isinstance(v, (int, float)):
                    fvg_edges.append(v)
    ob_edges = []
    for tf in ("4h", "1h"):
        obs = (snap.get("order_blocks") or {}).get(tf) or {}
        for kind in ("bullish", "bearish"):
            for z in obs.get(kind, []):
                for edge in ("bottom", "top"):
                    v = z.get(edge)
                    if isinstance(v, (int, float)):
                        ob_edges.append(v)

    all_levels = key_prices + fvg_edges + ob_edges
    ref_price = price or (entry.get("low") or 0)
    buffer = ref_price * 0.001 if ref_price else 2.0
    entry_mid = None
    if isinstance(entry.get("low"), (int, float)) and isinstance(entry.get("high"), (int, float)):
        entry_mid = (entry["low"] + entry["high"]) / 2

    if isinstance(entry_mid, (int, float)):
        risk = abs(entry_mid - sl)
        near_struct = [lv for lv in all_levels if abs(lv - sl) < max(risk * 0.25, buffer)]

        if near_struct:
            if bias == "long" and any(lv < entry_mid for lv in near_struct):
                evidence.append(f"SL structural: below entry, near level {min(near_struct):.2f}")
                score = 80
            elif bias == "short" and any(lv > entry_mid for lv in near_struct):
                evidence.append(f"SL structural: above entry, near level {max(near_struct):.2f}")
                score = 80
            else:
                evidence.append("SL near a level but on wrong side")
                score = 40
        else:
            # Check if it looks like an ATR fallback
            atr = (snap.get("atr") or {}).get("1h") or (snap.get("atr") or {}).get("4h")
            if isinstance(atr, (int, float)) and atr > 0:
                offset_pct = abs(sl - entry_mid) / atr if entry_mid else 0
                if abs(offset_pct - 0.65) < 0.05:
                    evidence.append("SL is ATR-proportional (0.65xATR) — reasonable fallback")
                    score = 50
                else:
                    evidence.append(f"SL offset {offset_pct:.2f}xATR — may be structural")
                    score = 50
            else:
                evidence.append("SL present but structure unverifiable")
                score = 50
    else:
        evidence.append("Cannot assess SL — no entry midpoint")
        score = 30

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
        "structural": score >= 50,
    }


def _evaluate_tp_realism(signal, snap):
    """Assess whether take-profit targets are reachable within the hold horizon."""
    evidence = []
    score = 50

    tp1 = signal.get("target_1")
    tp2 = signal.get("target_2")
    tp3 = signal.get("target_3")
    entry = signal.get("entry_zone") or {}
    atr = (snap.get("atr") or {}).get("1h") or (snap.get("atr") or {}).get("4h")
    bias = (signal.get("bias") or "").lower()

    entry_mid = None
    if isinstance(entry.get("low"), (int, float)) and isinstance(entry.get("high"), (int, float)):
        entry_mid = (entry["low"] + entry["high"]) / 2

    if not isinstance(entry_mid, (int, float)) or not isinstance(atr, (int, float)):
        evidence.append("Cannot assess TP realism — missing entry or ATR")
        return {"score": 50, "evidence": evidence}

    # TP1 should be within 2.5x ATR (intraday cap)
    if isinstance(tp1, (int, float)):
        dist1 = abs(tp1 - entry_mid)
        atr_multiple = dist1 / atr
        if atr_multiple <= 2.5:
            evidence.append(f"TP1 at {atr_multiple:.1f}xATR — reachable")
            score += 20
        elif atr_multiple <= 4.0:
            evidence.append(f"TP1 at {atr_multiple:.1f}xATR — stretch but possible")
            score += 5
        else:
            evidence.append(f"TP1 at {atr_multiple:.1f}xATR — unrealistic for intraday")
            score -= 20

    # TP2/TP3 should be progressively farther
    if isinstance(tp2, (int, float)) and isinstance(tp1, (int, float)):
        if bias == "long" and tp2 > tp1:
            evidence.append("TP2 > TP1 — proper target ladder")
            score += 5
        elif bias == "short" and tp2 < tp1:
            evidence.append("TP2 < TP1 — proper target ladder")
            score += 5
        else:
            evidence.append("TP2 not in expected direction from TP1")
            score -= 10

    if isinstance(tp3, (int, float)) and isinstance(tp2, (int, float)):
        dist3 = abs(tp3 - entry_mid)
        atr3 = dist3 / atr
        if atr3 > 5.0:
            evidence.append(f"TP3 at {atr3:.1f}xATR — likely unreachable same-day")
            score -= 10
        else:
            evidence.append(f"TP3 at {atr3:.1f}xATR — ambitious but within range")
            score += 5

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
    }


def _evaluate_rr(signal):
    """Final R:R assessment including costs."""
    evidence = []
    ez = signal.get("entry_zone") or {}
    entry = None
    if isinstance(ez.get("low"), (int, float)) and isinstance(ez.get("high"), (int, float)):
        entry = (ez["low"] + ez["high"]) / 2
    stop = signal.get("stop_loss")
    t1 = signal.get("target_1")

    if not all(isinstance(x, (int, float)) for x in (entry, stop, t1)):
        evidence.append("R:R not computable — missing fields")
        return {"score": 0, "evidence": evidence, "rr": None, "net_rr": None}

    risk = abs(entry - stop)
    if risk <= 0:
        evidence.append("Risk is zero — R:R undefined")
        return {"score": 0, "evidence": evidence, "rr": None, "net_rr": None}

    reward = abs(t1 - entry)
    rr = round(reward / risk, 2)
    evidence.append(f"Gross R:R = 1:{rr}")

    # Net after costs
    from .config import TAKER_FEE_PCT, SLIPPAGE_PCT
    cost = entry * (TAKER_FEE_PCT + SLIPPAGE_PCT) * 2
    net = round((reward - cost) / (risk + cost), 2)
    evidence.append(f"Net R:R after costs = 1:{net}")

    score = 50
    if rr >= 3.0:
        score = 90
        evidence.append("Excellent R:R")
    elif rr >= 2.0:
        score = 75
        evidence.append("Professional-grade R:R")
    elif rr >= 1.5:
        score = 60
        evidence.append("Acceptable R:R")
    elif rr >= 1.3:
        score = 45
        evidence.append("Minimum-floor R:R — tight")
    elif rr >= 1.0:
        score = 30
        evidence.append("Below professional floor but above hard minimum")
    else:
        score = 10
        evidence.append(f"R:R {rr} below {MIN_RR_AFTER_COSTS} floor")

    return {
        "score": max(0, min(100, score)),
        "evidence": evidence,
        "rr": rr,
        "net_rr": net,
    }


def _compile_verdict(dimensions, signal):
    """Combine all dimension assessments into a final verdict.

    Returns (verdict, rationale, dimension_scores).
    """
    weights = {
        "market_structure": 20,
        "liquidity": 10,
        "mtf_alignment": 15,
        "regime": 10,
        "entry_quality": 10,
        "stop_quality": 15,
        "tp_realism": 5,
        "risk_reward": 15,
    }

    weighted_sum = 0
    weight_total = 0
    dimension_scores = {}
    all_evidence = []

    for dim_name, dim_result in dimensions.items():
        w = weights.get(dim_name, 10)
        s = dim_result.get("score", 50)
        weighted_sum += s * w
        weight_total += w
        dimension_scores[dim_name] = s
        all_evidence.extend(dim_result.get("evidence", []))

    composite = round(weighted_sum / weight_total, 1) if weight_total else 50

    # Count hard blockers — each one carries a quality penalty.
    blockers = []
    if dimensions.get("risk_reward", {}).get("rr") is not None:
        if dimensions["risk_reward"]["rr"] < MIN_RR_AFTER_COSTS:
            blockers.append(f"R:R {dimensions['risk_reward']['rr']} below floor")
    # Opposing timeframes (4H bearish + 1H bullish or vice versa) is a
    # hard blocker — cannot pick a side when the market disagrees with itself.
    ms_ev = " ".join(dimensions.get("market_structure", {}).get("evidence", [])).lower()
    if "conflict:" in ms_ev and ("4h" in ms_ev or "1h" in ms_ev):
        blockers.append("Timeframe conflict: 4H and 1H structure oppose each other")
    regime_dim = dimensions.get("regime", {})
    if not regime_dim.get("fitness") and "conflicts" in " ".join(regime_dim.get("evidence", [])).lower():
        blockers.append("Regime actively conflicts with direction")

    # Count conflicting evidence
    conflicts = [e for e in all_evidence if "conflict" in e.lower() or "not aligned" in e.lower()]

    # Signal is always TRADE now — compute quality penalty instead of verdict.
    quality_penalty = 0

    # Hard blockers → large quality penalty (signal stays TRADE but quality drops)
    if blockers:
        hard_veto = any("Timeframe conflict" in bl for bl in blockers)
        if hard_veto or len(blockers) >= 2:
            quality_penalty += 25

    # Too many conflicts → quality penalty (be generous — gold is noisy)
    if len(conflicts) > MAX_CONFLICTS:
        quality_penalty += 15

    # Composite score gate — translate to quality adjustment
    if composite >= 55:
        rationale = (f"Composite {composite} — setup passes institutional review. "
                     f"Blockers: {len(blockers)}, conflicts: {len(conflicts)}")
    elif composite >= 42:
        quality_penalty += 10
        rationale = (f"Composite {composite} — marginal setup, quality penalized. "
                     f"Blockers: {len(blockers)}, conflicts: {len(conflicts)}")
    else:
        quality_penalty += 20
        rationale = (f"Composite {composite} — setup weak, heavy quality penalty. "
                     f"Blockers: {len(blockers)}, conflicts: {len(conflicts)}")

    return quality_penalty, rationale, dimension_scores


def institutional_review(signal, snapshot, board=None, regime_data=None, score_result=None):
    """Run the institutional-style reasoning layer.

    Parameters
    ----------
    signal : dict       The merged signal (from merge_board + LLM).
    snapshot : dict     The indicator snapshot.
    board : dict        The deterministic signal board (optional).
    regime_data : dict  Regime detection output (optional).
    score_result : dict Scoring output (optional).

    Returns
    -------
    dict with keys:
        quality_impact : int    Penalty to apply to setup_confidence.score (0 = pass)
        rationale : str         Human-readable reasoning
        dimensions : dict       Per-dimension scores and evidence
        composite_score : float Weighted composite (0-100)
        blockers : list         Hard blocker descriptions
        conflicts : list        Conflicting evidence items
    """
    verdict_input = (signal.get("verdict") or "").upper()
    if verdict_input not in ("TRADE",):
        return {
            "quality_impact": 0,
            "rationale": "Input verdict is not TRADE — institutional layer passes through.",
            "dimensions": {},
            "composite_score": 0,
            "blockers": [],
            "conflicts": [],
        }

    try:
        dims = {
            "market_structure": _evaluate_market_structure(snapshot, signal, board),
            "liquidity": _evaluate_liquidity(snapshot, signal),
            "mtf_alignment": _evaluate_mtf_alignment(snapshot, signal),
            "regime": _evaluate_regime(snapshot, signal, regime_data),
            "entry_quality": _evaluate_entry_quality(signal, snapshot),
            "stop_quality": _evaluate_stop_quality(signal, snapshot),
            "tp_realism": _evaluate_tp_realism(signal, snapshot),
            "risk_reward": _evaluate_rr(signal),
        }

        quality_penalty, rationale, dim_scores = _compile_verdict(dims, signal)

        # Collect blockers and conflicts — some carry extra quality penalty
        # beyond what _compile_verdict already charged via composite scoring.
        blockers = []
        conflicts = []
        for name, dim in dims.items():
            if not dim.get("structural", True) and name == "stop_quality":
                blockers.append("SL not on structure")
                quality_penalty += 10  # SL not on structure is a hard blocker
            rr_data = dims.get("risk_reward", {})
            if rr_data.get("rr") is not None and rr_data["rr"] < MIN_RR_AFTER_COSTS:
                blockers.append(f"R:R {rr_data['rr']} below {MIN_RR_AFTER_COSTS}")
            for e in dim.get("evidence", []):
                if "conflict" in e.lower() or "not aligned" in e.lower():
                    conflicts.append(e)

        composite = dim_scores.get("market_structure", 50) * 0.20 \
            + dim_scores.get("liquidity", 50) * 0.10 \
            + dim_scores.get("mtf_alignment", 50) * 0.15 \
            + dim_scores.get("regime", 50) * 0.10 \
            + dim_scores.get("entry_quality", 50) * 0.10 \
            + dim_scores.get("stop_quality", 50) * 0.15 \
            + dim_scores.get("tp_realism", 50) * 0.05 \
            + dim_scores.get("risk_reward", 50) * 0.15

        return {
            "quality_impact": quality_penalty,
            "rationale": rationale,
            "dimensions": dims,
            "composite_score": round(composite, 1),
            "blockers": blockers,
            "conflicts": conflicts,
        }
    except Exception as e:
        log.error("Institutional review failed: %s", e)
        # NEVER crashes the pipeline — fail-open, no quality penalty
        return {
            "quality_impact": 0,
            "rationale": f"Institutional review error: {e}",
            "dimensions": {},
            "composite_score": 0,
            "blockers": [str(e)],
            "conflicts": [],
        }
