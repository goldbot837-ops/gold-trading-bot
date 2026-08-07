"""
advanced — Professional "Advanced Analyzing" engine for the Gold Trading Bot.

This package powers a new Advanced Analyzing section in the dashboard. It is a
*analysis-only* engine: it never opens, closes, or sizes a position. It reads
live XAU/USD market data, applies market-structure + candlestick + SMC analysis
derived from the project's trading-PDF knowledge base, optionally analyzes a
chart screenshot via Gemini vision, reasons over all of it via Groq, produces a
professional, fully-attributed signal (bias, entry/invalidation/SL/TPs, R:R,
technical & rationale, risks, confidence scoring, WAIT outcomes), and journals
every signal so the engine learns from why predictions failed.

API key isolation is enforced HERE, at the service layer (never by hiding a
button on the frontend): only this package may consume the Gemini / Groq keys.
Other modules cannot import them.
"""