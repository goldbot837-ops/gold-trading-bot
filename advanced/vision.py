"""
Gemini vision service for the advanced package — chart screenshot analysis.

Per product spec, Gemini is used for ONE purpose only: analyzing a chart
screenshot the user uploads in the Advanced Analyzing panel. It reads the
chart (structure, FVG/OB zones, session range, liquidity pools, price-action
patterns) and returns structured prose plus a parsed chart_context dict (price,
timeframe, regime, key levels, zones) the pipeline uses as the PRIMARY
analysis snapshot when present. The prose also folds into the Groq TRADE
engine as secondary reasoning input. It never decides trades and never reads
live market data.

Free-tier quota is aggressively rate-limited (429s are common), so this module
is careful: images are downscaled before upload, the model output is capped,
and a 429 becomes a typed RateLimitError the UI can show with a clear recovery
hint — never a silent failure.

API-key isolation: the Gemini key is consumed ONLY here, at the service layer.
It is read from the environment and never logged or committed.
"""
import base64
import hashlib
import io
import logging
import os
import re
import time
from datetime import datetime, timezone

import requests

from .errors import ConfigError, ProviderError, RateLimitError, ValidationError, VisionError
from .market import _ALIASES, resolve_instrument

log = logging.getLogger("advanced.vision")

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")

# Free-tier quota is precious — keep uploads small and outputs capped.
_MAX_IMAGE_DIM = 1280          # longest edge after downscale
_MAX_IMAGE_BYTES = 6 * 1024 * 1024  # reject anything huge outright
_JPEG_QUALITY = 88
_MAX_OUTPUT_TOKENS = 800
_CACHE_SECONDS = 3600  # repeat screenshot uploads reuse Gemini output for 1 hour

_VISION_PROMPT = (
    "You are a professional chart analyst. Analyze this chart screenshot and "
    "report ONLY what you can actually see, in compact prose with exact price "
    "levels where visible. Cover, in order:\n"
    "1. Visible timeframe & instrument (infer from axes/labels if shown).\n"
    "2. Market structure: swing highs/lows, HH/HL (bullish) or LH/LL (bearish), "
    "the current position relative to the most recent structure.\n"
    "3. Any fair value gaps / imbalance zones, order blocks, or demand/supply "
    "zones you can identify, with their approximate price ranges.\n"
    "4. Liquidity: obvious resting buy-stops above swing highs or sell-stops "
    "below swing lows; whether price has recently swept a level (long wick "
    "through a prior high/low).\n"
    "5. Recent session range (approx high/low) if the chart shows it.\n"
    "6. Price-action patterns: pin bars, engulfing, doji, fakeouts, breaks.\n"
    "7. The key levels / horizontal lines marked on the chart and their "
    "approximate prices.\n"
    "Be specific and numeric. If the image is unreadable, not a chart, or has "
    "no price scale, say so plainly — do not invent levels.\n\n"
    "Before the INSTRUMENT line below, add a single structured line exactly in "
    "this form:\n"
    "CHART_DATA: price=<number> timeframe=<tf> regime=<bullish|bearish|range>\n"
    "Where:\n"
    "- price = the current/last visible price as a plain number (no commas, "
    "no $ sign). Use the y-axis label, crosshair, or last candle close.\n"
    "- tf = chart timeframe: 5m, 15m, 30m, 1h, 4h, 1d, 1w.\n"
    "- regime = bullish if HH/HL, bearish if LH/LL, range if consolidation.\n"
    "Write price=UNKNOWN only if the price scale is truly unreadable.\n\n"
    "Finally, identify the instrument shown on the chart from its ticker/axis "
    "labels, and end your reply with a single final line exactly in this "
    "form:\n"
    "INSTRUMENT: <canonical name>\n"
    "Use one canonical name from: XAU/USD, XAG/USD, BTC/USD, ETH/USD, NIFTY, "
    "SENSEX, US30, US500, NAS100, EUR/USD, GBP/USD, USD/JPY, USD/INR. "
    "If the pair/ticker label (e.g. 'BTC/USD', 'XAU/USD', 'NIFTY', 'SENSEX') "
    "is visible anywhere — title, axis, or watermark — it MUST appear on that "
    "line; do not write UNKNOWN. Put only the canonical name after the colon "
    "(e.g. 'INSTRUMENT: BTC/USD'). Write 'INSTRUMENT: UNKNOWN' only when no "
    "ticker or price-scale label is visible anywhere on the chart."
)


_VALID_TIMEFRAMES = {"5m", "15m", "30m", "1h", "4h", "1d", "1w"}


def _get_key():
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise ConfigError(
            "GEMINI_API_KEY is not set — chart screenshot analysis cannot run. "
            "Set the Gemini key in Railway and redeploy.")
    return key


def _image_hash(image_bytes):
    """SHA-256 of the image bytes, truncated to 16 hex chars — short enough for
    a Postgres key, stable for identical files."""
    return hashlib.sha256(image_bytes).hexdigest()[:16]


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _parse_iso(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _cache_fresh(cached):
    """Return True when a cached vision result is still fresh (within
    ``_CACHE_SECONDS`` of analysis). Invalid or un-parseable cached dicts
    are treated as stale."""
    if not isinstance(cached, dict) or not cached.get("ok"):
        return False
    ts = _parse_iso(cached.get("analyzed_at") or "")
    if ts is None:
        return False
    return (datetime.now(timezone.utc) - ts).total_seconds() < _CACHE_SECONDS


def _validate_chart_data(ctx):
    """Validate chart_data has sane values before it's treated as PRIMARY.

    Rejects obviously invalid data (price <= 0, unrecognised timeframe) so a
    hallucinated CHART_DATA line never becomes the analysis anchor."""
    if not ctx or not isinstance(ctx, dict):
        return False
    price = ctx.get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        return False
    tf = ctx.get("timeframe")
    if tf and tf not in _VALID_TIMEFRAMES:
        return False
    return True


def _downscale(image_bytes):
    """Downscale and re-encode the screenshot so uploads stay small on the
    free tier. Returns (data_b64, mime_type). Raises ValidationError when the
    input isn't a readable image."""
    try:
        from PIL import Image
    except Exception:
        # No PIL — pass the raw bytes through if they're a sane size.
        if len(image_bytes) > _MAX_IMAGE_BYTES:
            raise ValidationError("Chart screenshot too large to upload.",
                                  details={"bytes": len(image_bytes)})
        return base64.b64encode(image_bytes).decode("ascii"), "image/png"
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.thumbnail((_MAX_IMAGE_DIM, _MAX_IMAGE_DIM))
        if img.mode in ("RGBA", "P", "LA"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_QUALITY)
    except Exception as e:
        raise ValidationError(
            "Could not read the uploaded chart as an image. Upload a PNG/JPG "
            "screenshot of the chart.",
            details={"error": str(e)})
    data = base64.b64encode(buf.getvalue()).decode("ascii")
    return data, "image/jpeg"


def _post(key, body):
    url = f"{GEMINI_ENDPOINT}/{GEMINI_MODEL}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=90)
    except requests.RequestException as e:
        raise ProviderError(f"Gemini request failed: {e}", provider="gemini")
    if resp.status_code == 429:
        raise RateLimitError(
            "Gemini free-tier quota is exhausted for the moment — chart "
            "analysis is rate-limited. Try again in a minute; the TRADE "
            "analysis still runs without the chart image.",
            provider="gemini")
    if not resp.ok:
        log.warning("Gemini returned %s: %s", resp.status_code, resp.text[:300])
        raise ProviderError(f"Gemini returned HTTP {resp.status_code}: "
                            f"{resp.text[:200]}", provider="gemini")
    return resp.json()


def _extract_text(data):
    candidates = data.get("candidates") or []
    if not candidates:
        # promptFeedback may explain why (e.g. blocked input).
        fb = data.get("promptFeedback") or {}
        raise VisionError("Gemini returned no analysis.",
                          details={"promptFeedback": fb})
    parts = (candidates[0].get("content") or {}).get("parts") or []
    texts = [p.get("text", "") for p in parts if p.get("text")]
    text = "\n".join(texts).strip()
    if not text:
        raise VisionError("Gemini returned an empty chart analysis.",
                          details={"candidates": str(candidates)[:300]})
    return text


# Instrument mentions to scan the vision prose for when the explicit
# INSTRUMENT: line is absent or says UNKNOWN. Built from the alias registry
# so a chart Gemini described in prose (e.g. "Bitcoin (BTC/USD) on the 1h")
# still drives the analysis instead of being rejected as unidentified.
# Longest label first so the most specific match wins.
_PROSE_LABELS = sorted(
    {k for k in _ALIASES if len(k) >= 3},
    key=len, reverse=True,
)


def _prose_instrument(summary):
    """Scan vision prose for the first supported instrument mention.

    Returns the canonical td key or None. Deliberately never returns a raw
    unsupported label: an unsupported market should surface via its explicit
    INSTRUMENT: line so it reports clearly, not get coerced onto a similar
    one by a loose prose match.
    """
    for label in _PROSE_LABELS:
        if re.search(r"\b%s\b" % re.escape(label), summary, re.IGNORECASE):
            try:
                return resolve_instrument(label)["td"]
            except Exception:
                continue
    return None


def _detect_instrument(summary):
    """Pull the instrument key out of the summary's trailing
    ``INSTRUMENT: ...`` line.

    Returns:
      - canonical td key (e.g. ``"BTC/USD"``) when the label resolves,
      - the raw detected label (e.g. ``"BTC/USDT"``) when it is detected
        but unsupported — the pipeline must report it rather than silently
        fall back to the selected instrument, or
      - ``None`` when the chart's instrument is genuinely unidentified
        (``UNKNOWN`` / absent line / no supported mention in prose).
    """
    if not summary:
        return None
    # Explicit trailing line first — any casing, since Gemini often writes
    # "Instrument:" / "instrument:" instead of the requested all-caps form.
    m = re.search(r"^\s*INSTRUMENT\s*:\s*([^\n]+)", summary,
                  re.IGNORECASE | re.MULTILINE)
    raw = m.group(1).strip().rstrip(".").strip() if m else ""
    if raw and raw.upper() not in ("UNKNOWN", "N/A"):
        # Exchange prefixes like "BINANCE:BTCUSDT" or "COINBASE:BTC/USD".
        if ":" in raw:
            raw = raw.split(":")[-1].strip()
        try:
            return resolve_instrument(raw)["td"]
        except Exception:
            return raw  # detected but unsupported — surface it to the pipeline
    # No usable explicit line (absent / UNKNOWN / N/A): fall back to scanning
    # the prose. Gemini sometimes names the ticker in the body but writes
    # UNKNOWN (or drops the line) — that chart is still analyzable.
    return _prose_instrument(summary)


def _strip_instrument_line(summary):
    """Remove the trailing ``INSTRUMENT: ...`` line so the prose stays clean
    for the LLM folding step."""
    if not summary:
        return summary
    # Any casing; the line may carry exchange prefixes (BINANCE:BTCUSDT), so
    # strip whatever follows the colon to end-of-line.
    return re.sub(r"\n*INSTRUMENT\s*:\s*[^\n]+$", "", summary,
                  flags=re.IGNORECASE | re.MULTILINE).rstrip()


# ── Structured CHART_DATA line from the Gemini prompt ────────────────────────
_CHART_DATA_RE = re.compile(
    r"^\s*CHART_DATA\s*:\s*(.*)$", re.IGNORECASE | re.MULTILINE)


def _parse_chart_data_line(raw):
    """Parse the structured CHART_DATA line emitted by Gemini.

    Returns a dict with price (float|None), timeframe (str|None),
    regime (str|None), and source='structured'.  Returns None when
    the line is absent or unusable."""
    if not raw:
        return None
    m = _CHART_DATA_RE.search(raw)
    if not m:
        return None
    content = m.group(1).strip()
    price, timeframe, regime = None, None, None
    for token in content.split():
        if token.lower().startswith("price="):
            val = token.split("=", 1)[1].replace(",", "")
            if val.upper() == "UNKNOWN":
                continue
            try:
                price = float(val)
            except ValueError:
                continue
        elif token.lower().startswith("timeframe="):
            timeframe = token.split("=", 1)[1].strip()
        elif token.lower().startswith("regime="):
            regime = token.split("=", 1)[1].strip().lower()
            if regime not in ("bullish", "bearish", "range"):
                regime = None
    if price is None:
        return None
    return {"price": price, "timeframe": timeframe, "regime": regime,
            "key_levels": [], "zones": [], "liquidity": {},
            "session_range": {}, "usable": True, "source": "structured"}


# ── Conservative prose-based chart-context parser (fallback) ─────────────────
_PRICE_RE = re.compile(
    r"(?:current\s+price|price\s+(?:is|~|around|at|:\s*)|"
    r"last\s+(?:visible\s+)?price|trading\s+(?:at|~)|"
    r"(?:now|now\s+trading))\s*[:~–\-]?\s*\$?"
    r"\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE)
_TIMEFRAME_RE = re.compile(
    r"(?:on\s+the\s+)?\b(5m|15m|30m|1h|4h|1d|1w)\b", re.IGNORECASE)
_RIME_BULL = re.compile(r"HH\s*/?\s*HL|higher\s+highs|higher\s+lows",
                         re.IGNORECASE)
_RIME_BEAR = re.compile(r"LH\s*/?\s*LL|lower\s+highs|lower\s+lows",
                         re.IGNORECASE)
_RIME_RANGE = re.compile(r"\b(?:ranging|consolidation|sideways|range)\b",
                          re.IGNORECASE)

# Level-associated words — only capture numbers next to these labels.
_LEVEL_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"(?:support|resistance|key\s+level|S/R|level)\s+(?:at|@|near|~)?\s*\$?"
        r"\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
        r"horizontal\s+(?:line|level)\s+(?:at|@)?\s*\$?"
        r"\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    ]
]

# FVG / OB / demand / supply zone — "from X to Y" or "(X–Y)" patterns
_ZONE_RE = re.compile(
    r"(?:fair\s+value\s+gap|FVG|imbalance|order\s+block|OB|"
    r"demand\s+zone|supply\s+zone|"
    r"(?:bullish|bearish)\s+(?:FVG|OB|gap|zone))\b"
    r".*?"
    r"(?:from|between)?\s*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)"
    r"\s*[–\-to]+\s*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE | re.DOTALL)

_LIQ_RE = re.compile(
    r"(?:buy[\-\s]*stops?|stops?\s+above|liquidity\s+above)"
    r"[^0-9]*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE)
_LIQ_BELOW_RE = re.compile(
    r"(?:sell[\-\s]*stops?|stops?\s+below|liquidity\s+below)"
    r"[^0-9]*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE)

_SESSION_RE = re.compile(
    r"session\s+(?:range|high|low).*?"
    r"(?:high)[:\s]*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)"
    r".*?(?:low)[:\s]*\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
    re.IGNORECASE | re.DOTALL)


def _num(s):
    """Parse a number string with optional thousands separators."""
    if not s:
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def parse_chart_context(summary):
    """Conservative prose-based extraction of chart context from vision text.

    Returns a dict: {price, timeframe, regime, key_levels, zones, liquidity,
    session_range, usable, source, note}.  `usable` is True when at least a
    confident price was extracted.  source is always 'prose'."""
    if not summary:
        return {"usable": False, "source": "prose", "note": "no summary"}
    # Price
    price = None
    pm = _PRICE_RE.search(summary)
    if pm:
        price = _num(pm.group(1))
    if price is None:
        # Fallback: look for a large number (4+ digits) near price keywords.
        for kw in ("current", "price", "trading", "last"):
            wm = re.search(
                r"\b" + re.escape(kw) + r"\b[^0-9]{0,20}"
                r"\$?\s*([0-9]+(?:[,][0-9]{3})*(?:\.[0-9]+)?)",
                summary, re.IGNORECASE)
            if wm:
                price = _num(wm.group(1))
                if price and price > 100:
                    break
                price = None
    usable = price is not None and price > 0

    # Timeframe
    tf = None
    tm = _TIMEFRAME_RE.search(summary)
    if tm:
        tf = tm.group(1).lower()

    # Regime
    regime = None
    if _RIME_BULL.search(summary):
        regime = "bullish"
    elif _RIME_BEAR.search(summary):
        regime = "bearish"
    elif _RIME_RANGE.search(summary):
        regime = "range"

    # Key levels (only those explicitly labeled as support/resistance/etc.)
    seen = set()
    key_levels = []
    for pat in _LEVEL_PATTERNS:
        for m in pat.finditer(summary):
            p = _num(m.group(1))
            if p and p not in seen:
                seen.add(p)
                key_levels.append({"price": p, "touches": 1})

    # FVG / OB zones
    zones = []
    for zm in _ZONE_RE.finditer(summary):
        lo, hi = _num(zm.group(1)), _num(zm.group(2))
        if lo and hi and lo != hi:
            kind = "fvg" if re.search(r"fvg|fair\s+value|gap|imbalance",
                                       zm.group(0), re.IGNORECASE) else "ob"
            side = "bearish" if re.search(r"bear|supply", zm.group(0),
                                          re.IGNORECASE) else "bullish"
            zones.append({"side": side, "bottom": min(lo, hi),
                          "top": max(lo, hi), "kind": kind,
                          "timeframe": tf})

    # Liquidity
    liq = {}
    lm = _LIQ_RE.search(summary)
    if lm:
        liq["above"] = _num(lm.group(1))
    lb = _LIQ_BELOW_RE.search(summary)
    if lb:
        liq["below"] = _num(lb.group(1))

    # Session range
    session_range = {}
    sm = _SESSION_RE.search(summary)
    if sm:
        hi, lo = _num(sm.group(1)), _num(sm.group(2))
        if hi and lo:
            session_range = {"high": max(hi, lo), "low": min(hi, lo)}

    note = None
    if not key_levels:
        note = "no key levels extracted from prose"
    elif not zones:
        note = "no FVG/OB zones extracted from prose"

    return {"price": price, "timeframe": tf, "regime": regime,
            "key_levels": key_levels, "zones": zones,
            "liquidity": liq, "session_range": session_range,
            "usable": usable, "source": "prose", "note": note}


def _strip_meta_lines(raw):
    """Strip both CHART_DATA and INSTRUMENT lines from the raw Gemini summary
    so only clean prose remains for the LLM folding step."""
    if not raw:
        return raw
    clean = re.sub(r"\n*\s*CHART_DATA\s*:\s*[^\n]+", "", raw,
                   flags=re.IGNORECASE).rstrip()
    return _strip_instrument_line(clean)


def analyze_chart(image_bytes, *, prompt_override=None):
    """Analyze a chart screenshot with Gemini vision.

    Returns a dict: {"ok": True, "summary": <prose>, "instrument": <canonical
    key or None>, "chart_data": <parsed chart context or None>, "model": <name>}.
    Raises ConfigError (no key), ValidationError (bad image), RateLimitError
    (429), ProviderError (upstream), VisionError (empty/unparseable).
    """
    if not image_bytes:
        raise ValidationError("No chart screenshot was provided.")
    # Exact same screenshot + prompt should not burn Gemini quota twice. Caching
    # happens after input validation is cheap but before key lookup / HTTP calls.
    img_hash = _image_hash(image_bytes)
    cache_key = f"adv_vision_{img_hash}_{hashlib.sha256((prompt_override or _VISION_PROMPT).encode('utf-8')).hexdigest()[:8]}"
    try:
        from database import load_memory, save_memory
        cached = load_memory(cache_key, None)
        if _cache_fresh(cached):
            cached = dict(cached)
            cached["cached"] = True
            return cached
    except Exception as e:
        log.warning("vision cache read failed: %s", e)
        load_memory = save_memory = None

    key = _get_key()
    data_b64, mime = _downscale(image_bytes)
    log.info("Gemini vision: model=%s payload=%d b64 chars",
             GEMINI_MODEL, len(data_b64))

    body = {
        "contents": [{
            "parts": [
                {"text": prompt_override or _VISION_PROMPT},
                {"inline_data": {"mime_type": mime, "data": data_b64}},
            ],
        }],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": _MAX_OUTPUT_TOKENS,
            "topP": 0.9,
        },
    }
    data = _post(key, body)
    raw_summary = _extract_text(data)
    instrument = _detect_instrument(raw_summary)
    # Parse the structured CHART_DATA line from raw Gemini output; fall back
    # to prose-based extraction when the line is missing or malformed. Validate
    # before exposing as PRIMARY chart context; malformed structured output is
    # ignored rather than trusted.
    chart_data = _parse_chart_data_line(raw_summary)
    if not _validate_chart_data(chart_data):
        stripped_prose = _strip_meta_lines(raw_summary)
        chart_data = parse_chart_context(stripped_prose)
    if not _validate_chart_data(chart_data):
        chart_data = {"usable": False, "source": "invalid",
                      "note": "chart data failed validation"}
    result = {"ok": True,
              "summary": _strip_meta_lines(raw_summary),
              "instrument": instrument,  # canonical key or None (e.g. UNKNOWN)
              "chart_data": chart_data,
              "model": GEMINI_MODEL,
              "analyzed_at": _now_iso(),
              "cached": False}
    try:
        if save_memory:
            save_memory(cache_key, result)
    except Exception as e:
        log.warning("vision cache write failed: %s", e)
    return result
