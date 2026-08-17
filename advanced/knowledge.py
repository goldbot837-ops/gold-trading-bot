"""
Trading-knowledge base for the advanced package.

This is the distilled, code-encoded understanding of the project's 20 trading
PDFs (candlestick patterns, technical analysis, SMC/ICT, Asian sweep, liquidity,
Golden-Zone fib, EMA setups, foundation Forex). It is not the live signal — it
is the *context* the Groq reasoning engine reasons over, and the rules the
scoring stage validates a candidate signal against.

It is deliberately kept as plain Python data (not prose-heavy prompts) so the
signal is deterministic where it should be (validating a structure, sizing,
risk) and only genuinely interpretive steps (weaving the bias narrative) are
left to the LLM.
"""

# ── Session/liquidity model (from Asian Sweep + Liquidity PDFs) ────────────
SESSION_MODEL = {
    "liquidity_equals_stoploss": "LIQUIDITY == STOPLOSS == MONEY. Price is drawn "
    "to resting buy-stops above swing highs and sell-stops below swing lows; "
    "an institutional sweep often precedes the real move.",
    "hierarchy": "HTF liquidity > LTF liquidity. Monthly > Weekly > Daily > "
    "Hourly > Minute.",
    "major_sources": ["prev monthly high/low", "prev yearly high/low",
                      "prev weekly high/low", "prev daily high/low",
                      "swing structure highs/lows (HTF)"],
    "asian_sweep": [
        "Trade only AFTER the Asian session box finishes (after ~11:30 AM local;"
        " the box is the pre-NY high/low range).",
        "Check higher-timeframe trend (4H then 1H) BEFORE deciding direction.",
        "Require a full candle-close confirmation opposite the sweep — wicks "
        "alone are invalid.",
        "Bullish: price dips below the Asian low (liquidity grab) then a strong "
        "bullish candle closes back inside the range. Entry on candle close. "
        "SL below the sweep low. Trail TP for extended moves.",
        "Bearish: price rises above the Asian high then a strong bearish candle "
        "closes back below it. Entry on candle close. SL above the sweep high.",
        "Pre-trade: R:R above the minimum, news/spread checked.",
    ],
}

# ── Fair Value Gap / imbalance model (FVG + Golden PDFs) ────────────────────
FVG_MODEL = {
    "definition": "3-candle imbalance. Bullish FVG: candle1.high < candle3.low "
    "(price gapped up leaving a void). Bearish FVG: candle1.low > candle3.high.",
    "ce_midpoint": "CE (consequent encroachment) = 50% of the FVG = the optimal "
    "smart-money entry zone (tight SL, best R:R).",
    "full_fill": "100% fill = imbalance finished, zone is weak, price often "
    "continues in trend and is NOT a re-entry.",
    "key_rule": "The 3rd candle close decides FVG vs Break-away gap. If candle3 "
    "closes STRONGLY ABOVE candle2.high it is a break-away gap (momentum, not "
    "pullback) — do not wait for price to return.",
    "golden_zone": "For Gold the highest-probability retracement is 0.62-0.79 of "
    "an impulsive leg, 0.705 the EQV. Enter with displacement/MSS/OB/FVG "
    "confirmation, never on the touch alone. SL below the swing low.",
}

# ── Market structure (Technical Analysis + SMC PDFs) ─────────────────────
STRUCTURE_MODEL = {
    "trend_level_signal": "Always take direction off the HTF (4H/1H). Buy "
    "pullbacks to a key level (support / FVG / OB / EMA8-21) in an uptrend; "
    "sell the return to resistance in a downtrend. Skip choppy, level-less "
    "markets.",
    "bos_mss": "BOS = break of prior structure; when a candle closes beyond the "
    "last opposite swing it signals direction. MSS = a deeper shift; price "
    "closes past multiple opposing swings → trend change likely.",
    "pd_arrays": "buy in DISCOUNT (below EQ), sell in PREMIUM (above EQ). "
    "FVG + order block + CE = highest-probability confluence.",
    "inducement": "A false move beyond a level traps stops (inducement) before "
    "the real move — respect the sweep then reverse.",
}

# ── Risk framework (Money Management / Academy PDFs) ───────────────────────
RISK_MODEL = {
    "risk_per_trade": "Risk 1-2% of account per trade (1% for beginners).",
    "min_rr": "Minimum R:R 1:1.3 (zhanna), professional floor 1:2; never risk "
    "more than reward.",
    "sl_basis": "Place SL on STRUCTURE (below swing low / FVG low / OB low for a "
    "long), never a random number or mental stop.",
    "tp": "Scale: TP1 at opposing liquidity / previous structure; trail into "
    "greater extension (Asian sweep model).",
    "fees_slippage": "Consider taker fee (0.1%) + slippage (0.05%) when a "
    "'setup' is thin — net it against R:R before recommending.",
}

# ── Combine into one structure the engine & scoring read ───────────────────
KNOWLEDGE = {
    "session": SESSION_MODEL,
    "fvg": FVG_MODEL,
    "structure": STRUCTURE_MODEL,
    "risk": RISK_MODEL,
    "assertions": [
        "A price-action signal (pin bar, engulfing, FVG+OB confluence) at a key "
        "level in line with the HTF trend is a high-probability setup.",
        "Trade WITH the direction of the 4H/1D HTF bias.",
        "A break-away gap is NOT an FVG pullback — wait for structure retest, "
        "not gap fill, and prefer a momentum entry.",
        "Liquidity sweep + reclaim confirms order flow turn; wick alone is NOT "
        "a confirmation.",
        "If confluence/HTF alignment is missing, WAIT — it is a real, honest "
        "outcome, not an error.",
    ],
}


def knowledge_context():
    """Return the knowledge base as a compact, prompt-friendly string for the
    Groq engine and a machine-readable dict for the scoring stage."""
    lines = []
    lines.append("SESSION / LIQUIDITY:")
    for k, v in SESSION_MODEL.items():
        lines.append(f"- {k}: {v if isinstance(v,str) else v}")
    lines.append("FVG / GOLDEN:")
    for k, v in FVG_MODEL.items():
        lines.append(f"- {k}: {v}")
    lines.append("STRUCTURE:")
    for k, v in STRUCTURE_MODEL.items():
        lines.append(f"- {k}: {v}")
    lines.append("RISK/RR:")
    for k, v in RISK_MODEL.items():
        lines.append(f"- {k}: {v}")
    lines.append("RULES:")
    for a in KNOWLEDGE["assertions"]:
        lines.append(f"- {a}")
    try:
        from .journal import pattern_analysis
        patterns = pattern_analysis()
        if patterns:
            lines.append("LEARNED OUTCOME PATTERNS:")
            lines.append(patterns)
    except Exception:
        # Knowledge context is best-effort; DB analytics must never block signal
        # generation or turn a market analysis into an infrastructure error.
        pass
    return "\n".join(lines)


def brain_knowledge_context():
    """Knowledge structured for Brain reasoning — concepts it can apply.

    Unlike knowledge_context() which dumps raw data, this organises knowledge
    as actionable trading concepts with conditions and confirmations so the
    Brain can reason independently from market evidence.
    """
    lines = []
    lines.append("=== TRADING CONCEPTS ===")
    lines.append(
        "1. MARKET STRUCTURE: Buy pullbacks in uptrend, sell rallies in "
        "downtrend. HTF (4H/1D) sets direction. BOS = break of prior structure; "
        "MSS = deeper shift (trend change likely). Buy in DISCOUNT (below EQ), "
        "sell in PREMIUM (above EQ)."
    )
    lines.append(
        "2. FAIR VALUE GAP: 3-candle imbalance. Enter at CE (50% midpoint) for "
        "best R:R. Full fill = zone weak. Break-away gap is NOT an FVG — wait "
        "for structure retest, not gap fill."
    )
    lines.append(
        "3. ORDER BLOCK: Institutional footprint. Enter at OB boundary with "
        "displacement confirmation. FVG + OB + CE = highest-probability "
        "confluence."
    )
    lines.append(
        "4. LIQUIDITY SWEEP: Price grabs stops then reverses. Wait for FULL "
        "CANDLE CLOSE confirmation — wicks alone are invalid. Asian sweep: "
        "check HTF trend before deciding direction."
    )
    lines.append(
        "5. GOLDEN ZONE: 0.62–0.79 retracement of impulsive leg, 0.705 = EQV. "
        "Enter with displacement/MSS/OB/FVG confirmation, never on the touch "
        "alone."
    )
    lines.append(
        "6. SESSION MODEL: Asian sweep → NY entry. Trade only AFTER the Asian "
        "session box finishes. Bullish: price dips below Asian low (liquidity "
        "grab) then strong bullish candle closes back inside. Bearish: inverse."
    )
    lines.append("")
    lines.append("=== RISK RULES ===")
    lines.append(
        "• SL on STRUCTURE (below swing low / FVG low / OB low for long), "
        "never a random number."
    )
    lines.append(
        "• Minimum R:R 1:2 professional floor; never risk more than reward."
    )
    lines.append("• Risk 1–2% of account per trade.")
    lines.append(
        "• Consider taker fee (0.1%) + slippage (0.05%) when evaluating R:R."
    )
    lines.append(
        "• TP1 at opposing liquidity / previous structure; trail into extension."
    )
    lines.append("")
    lines.append("=== DECISION RULES ===")
    for a in KNOWLEDGE["assertions"]:
        lines.append(f"• {a}")
    lines.append(
        "• If confluence/HTF alignment is missing, WAIT — it is a real, honest "
        "outcome, not an error."
    )

    # Append learned journal patterns if available
    try:
        from .journal import pattern_analysis
        patterns = pattern_analysis()
        if patterns:
            lines.append("")
            lines.append("=== LEARNED OUTCOME PATTERNS ===")
            lines.append(patterns)
    except Exception:
        pass

    return "\n".join(lines)