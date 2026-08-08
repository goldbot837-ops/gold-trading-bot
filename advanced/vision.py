"""
Gemini vision service for the advanced package — chart screenshot analysis.

Per product spec, Gemini is used for ONE purpose only: analyzing a chart
screenshot the user uploads in the Advanced Analyzing panel. It reads the
chart (structure, FVG/OB zones, session range, liquidity pools, price-action
patterns) and returns structured prose the Groq TRADE engine folds in as a
secondary input. It never decides trades and never reads market data.

Free-tier quota is aggressively rate-limited (429s are common), so this module
is careful: images are downscaled before upload, the model output is capped,
and a 429 becomes a typed RateLimitError the UI can show with a clear recovery
hint — never a silent failure.

API-key isolation: the Gemini key is consumed ONLY here, at the service layer.
It is read from the environment and never logged or committed.
"""
import base64
import io
import logging
import os
import re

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
    "no price scale, say so plainly — do not invent levels.\n"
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


def _get_key():
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise ConfigError(
            "GEMINI_API_KEY is not set — chart screenshot analysis cannot run. "
            "Set the Gemini key in Railway and redeploy.")
    return key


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


def analyze_chart(image_bytes, *, prompt_override=None):
    """Analyze a chart screenshot with Gemini vision.

    Returns a dict: {"ok": True, "summary": <prose>, "instrument": <canonical
    key or None>, "model": <name>}.
    Raises ConfigError (no key), ValidationError (bad image), RateLimitError
    (429), ProviderError (upstream), VisionError (empty/unparseable).
    """
    if not image_bytes:
        raise ValidationError("No chart screenshot was provided.")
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
    summary = _extract_text(data)
    instrument = _detect_instrument(summary)
    return {"ok": True,
            "summary": _strip_instrument_line(summary),
            "instrument": instrument,  # canonical key or None (e.g. UNKNOWN)
            "model": GEMINI_MODEL}
