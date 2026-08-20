"""Tests for the extracted evidence engine (advanced/evidence.py).

Each Phase-2 evidence source (MACD, Bollinger squeeze, volume confirmation,
VWAP position, RSI divergence) is tested independently against hand-built
snapshots. Also covers the vote / quality / label pure functions and the
family-dominance rule: RSI divergence suppresses RSI extreme (same family).
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced.evidence import (
    _ev_macd,
    _ev_bollinger,
    _ev_volume,
    _ev_vwap,
    _ev_rsi_divergence,
    _evidence,
    _vote,
    _quality,
    _direction_label,
    _dominant_regime,
    _adaptive_weights,
    _rsi_thresholds,
    _VOLUME_CONFIRM_RATIO,
)
from advanced.config import (
    EVIDENCE_WEIGHTS as _W,
    AGREE_FLOOR,
    QUALITY_WEAK_FLOOR,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _snap(**overrides):
    """Minimal skeleton snapshot with every optional block set to None/[].
    Only the overrides you pass are set — useful for single-source testing."""
    base = {
        "live_price": 100.0,
        "structure": {"4h": {}, "1h": {}},
        "ema": {"1h": {}},
        "rsi": {"1h": None},
        "fvg": {"4h": [], "1h": []},
        "order_blocks": {"4h": {"bullish": [], "bearish": []},
                         "1h": {"bullish": [], "bearish": []}},
        "key_levels": [],
        "macd": {"1h": None},
        "bollinger": {"1h": None},
        "volume": {"1h": None},
        "vwap": {"1h": None},
        "rsi_divergence": {"1h": None},
    }
    base.update(overrides)
    return base


# ═════════════════════════════════════════════════════════════════════════════
#  MACD
# ═════════════════════════════════════════════════════════════════════════════

def test_macd_buy_positive_momentum():
    ev = _ev_macd(_snap(macd={"1h": {"macd": 1.0, "signal": 0.5,
                                     "histogram": 0.4, "prev_histogram": 0.1}}))
    assert ev is not None
    assert ev["side"] == "buy"
    assert ev["weight"] == _W["macd"]
    assert "MACD" in ev["name"]


def test_macd_sell_negative_momentum():
    ev = _ev_macd(_snap(macd={"1h": {"macd": 0.5, "signal": 1.0,
                                     "histogram": -0.4, "prev_histogram": -0.1}}))
    assert ev is not None and ev["side"] == "sell"


def test_macd_none_balanced_histogram():
    ev = _ev_macd(_snap(macd={"1h": {"macd": 1.0, "signal": 1.0,
                                     "histogram": 0.0, "prev_histogram": 0.0}}))
    assert ev is None


def test_macd_none_missing():
    assert _ev_macd(_snap(macd={"1h": None})) is None
    assert _ev_macd(_snap()) is None


# ═════════════════════════════════════════════════════════════════════════════
#  Bollinger Squeeze
# ═════════════════════════════════════════════════════════════════════════════

def test_bollinger_buy_lower_band_squeeze():
    ev = _ev_bollinger(_snap(bollinger={"1h": {"pct_b": 0.1, "squeeze": True}}))
    assert ev is not None and ev["side"] == "buy"
    assert ev["weight"] == _W["bb_squeeze"]


def test_bollinger_sell_upper_band_squeeze():
    ev = _ev_bollinger(_snap(bollinger={"1h": {"pct_b": 0.9, "squeeze": True}}))
    assert ev is not None and ev["side"] == "sell"


def test_bollinger_none_no_squeeze():
    assert _ev_bollinger(_snap(bollinger={"1h": {"pct_b": 0.1, "squeeze": False}})) is None


def test_bollinger_none_mid_band_in_squeeze():
    assert _ev_bollinger(_snap(bollinger={"1h": {"pct_b": 0.5, "squeeze": True}})) is None


def test_bollinger_none_missing():
    assert _ev_bollinger(_snap(bollinger={"1h": None})) is None
    assert _ev_bollinger(_snap()) is None


# ═════════════════════════════════════════════════════════════════════════════
#  Volume Confirmation
# ═════════════════════════════════════════════════════════════════════════════

def test_volume_buy_above_avg_up_move():
    ev = _ev_volume(_snap(volume={"1h": {"ratio": 2.0, "change_pct": 0.5}}))
    assert ev is not None and ev["side"] == "buy"
    assert ev["weight"] == _W["volume"]


def test_volume_sell_above_avg_down_move():
    ev = _ev_volume(_snap(volume={"1h": {"ratio": 2.0, "change_pct": -0.5}}))
    assert ev is not None and ev["side"] == "sell"


def test_volume_none_below_confirmation_ratio():
    assert _ev_volume(_snap(volume={"1h": {"ratio": 1.1, "change_pct": 0.5}})) is None


def test_volume_none_zero_change():
    assert _ev_volume(_snap(volume={"1h": {"ratio": 2.0, "change_pct": 0.0}})) is None


def test_volume_none_missing():
    assert _ev_volume(_snap(volume={"1h": None})) is None
    assert _ev_volume(_snap()) is None


# ═════════════════════════════════════════════════════════════════════════════
#  VWAP Position
# ═════════════════════════════════════════════════════════════════════════════

def test_vwap_buy_above():
    ev = _ev_vwap(_snap(vwap={"1h": 99.0}))  # price 100 > VWAP 99
    assert ev is not None and ev["side"] == "buy"
    assert ev["weight"] == _W["vwap"]


def test_vwap_sell_below():
    ev = _ev_vwap(_snap(vwap={"1h": 101.0}))
    assert ev is not None and ev["side"] == "sell"


def test_vwap_none_equal_to_price():
    ev = _ev_vwap(_snap(vwap={"1h": 100.0}))
    assert ev is None


def test_vwap_none_missing():
    assert _ev_vwap(_snap(vwap={"1h": None})) is None
    assert _ev_vwap(_snap()) is None


# ═════════════════════════════════════════════════════════════════════════════
#  RSI Divergence
# ═════════════════════════════════════════════════════════════════════════════

def test_rsi_divergence_bullish():
    d = {"type": "bullish", "detail": "price LL (10.00 < 11.00) but indicator HL (48.00 > 45.00)"}
    ev = _ev_rsi_divergence(_snap(rsi_divergence={"1h": d}))
    assert ev is not None and ev["side"] == "buy"
    assert ev["weight"] == _W["rsi"]
    assert "10.00" in ev["detail"]


def test_rsi_divergence_bearish():
    d = {"type": "bearish", "detail": "price HH (13.00 > 11.00) but indicator LH (58.00 < 60.00)"}
    ev = _ev_rsi_divergence(_snap(rsi_divergence={"1h": d}))
    assert ev is not None and ev["side"] == "sell"


def test_rsi_divergence_none():
    assert _ev_rsi_divergence(_snap(rsi_divergence={"1h": {"type": "none"}})) is None
    assert _ev_rsi_divergence(_snap(rsi_divergence={"1h": None})) is None
    assert _ev_rsi_divergence(_snap()) is None


# ═════════════════════════════════════════════════════════════════════════════
#  Full _evidence() collection
# ═════════════════════════════════════════════════════════════════════════════

def test_evidence_collects_all_new_sources():
    """All four new directional sources + MACD fire on a bullish snapshot."""
    snap = _snap(
        live_price=100.0,
        structure={"4h": {"regime": "bullish", "up_legs": 2, "down_legs": 0},
                   "1h": {"regime": "bullish", "up_legs": 2, "down_legs": 0}},
        ema={"1h": {"ema8": 101, "ema21": 100, "ema50": 99}},
        rsi={"1h": 55},
        macd={"1h": {"macd": 1.0, "signal": 0.5, "histogram": 0.4,
                      "prev_histogram": 0.1}},
        bollinger={"1h": {"pct_b": 0.1, "squeeze": True}},
        volume={"1h": {"ratio": 2.0, "change_pct": 0.5}},
        vwap={"1h": 99.0},
        rsi_divergence={"1h": None},
    )
    ev = _evidence(snap, 100.0)
    names = {e["name"] for e in ev}
    assert "MACD momentum (1H)" in names
    assert "BB squeeze (1H)" in names
    assert "Volume confirm (1H)" in names
    assert "VWAP (1H)" in names
    # Legacy sources also present
    assert "4H SMC structure" in names
    assert "EMA trend (1H)" in names
    assert "RSI oversold (1H)" not in names  # RSI 55 is neutral
    assert "RSI overbought (1H)" not in names


def test_evidence_rsi_divergence_suppresses_extreme():
    """Divergence and RSI extreme share the rsi weight family — divergence wins,
    so RSI family contributes at most one evidence item."""
    snap = _snap(
        rsi={"1h": 25},                          # RSI oversold → buy
        rsi_divergence={"1h": {"type": "bearish", "detail": "price HH"}},
    )
    ev = _evidence(snap, 100.0)
    rsi_family = [e for e in ev if "RSI" in e["name"]]
    assert len(rsi_family) == 1
    assert rsi_family[0]["side"] == "sell"       # divergence (bearish) wins


def test_evidence_fires_key_level_support():
    snap = _snap(
        live_price=100.0,
        # Levels on BOTH sides of price: the proximity read needs a nearest
        # level above and below. 99.9 is 0.1% away — inside the 0.3% threshold.
        key_levels=[{"price": 99.9, "touches": 3},
                    {"price": 100.5, "touches": 2}],
    )
    ev = _evidence(snap, 100.0)
    names = {e["name"] for e in ev}
    assert "Key level support" in names


def test_evidence_returns_empty_for_bare_snapshot():
    assert _evidence(_snap(), 100.0) == []


# ═════════════════════════════════════════════════════════════════════════════
#  _vote
# ═════════════════════════════════════════════════════════════════════════════

def test_vote_majority_direction():
    ev = [
        {"side": "buy",  "weight": 20, "name": "a", "detail": ""},
        {"side": "buy",  "weight": 15, "name": "b", "detail": ""},
        {"side": "sell", "weight": 10, "name": "c", "detail": ""},
    ]
    side, agreement, buy, sell = _vote(ev)
    assert side == "buy"
    assert agreement == pytest.approx(35 / 45, rel=1e-6)
    assert buy == 35 and sell == 10


def test_vote_below_floor_unequal_picks_heavier():
    """When agreement is below floor, _vote picks the heavier side instead of None."""
    ev = [
        {"side": "buy",  "weight": 22, "name": "a", "detail": ""},
        {"side": "sell", "weight": 18, "name": "b", "detail": ""},
    ]
    side, agreement, buy, sell = _vote(ev)
    assert side == "buy"  # heavier side wins even below floor
    assert agreement == pytest.approx(22 / 40, rel=1e-6)
    assert buy == 22 and sell == 18


def test_vote_below_floor_exact_tie_uses_tiebreaker():
    """Exact tie below floor → tie-breaker resolves to buy or sell, never None."""
    ev = [
        {"side": "buy",  "weight": 20, "name": "a", "detail": ""},
        {"side": "sell", "weight": 20, "name": "b", "detail": ""},
    ]
    side, agreement, buy, sell = _vote(ev)
    assert side in ("buy", "sell")  # tie-breaker always picks one
    assert agreement == pytest.approx(0.5)
    assert buy == 20 and sell == 20


def test_vote_empty_evidence():
    assert _vote([])[0] is None
    assert _vote([])[1] == pytest.approx(0.0)


# ═════════════════════════════════════════════════════════════════════════════
#  _quality
# ═════════════════════════════════════════════════════════════════════════════

def test_quality_zero_for_empty():
    assert _quality(0, 0) == 0


def test_quality_increases_with_coverage():
    """More weight at the same agreement → higher quality."""
    q_lo = _quality(20, 0)
    q_hi = _quality(60, 0)
    assert q_hi > q_lo
    assert 0 <= q_lo <= 100


def test_quality_never_exceeds_100():
    assert _quality(1000, 0) <= 100


def test_quality_balanced_fair():
    """50/50 evidence still yields some quality from the total coverage term."""
    q = _quality(20, 20)
    assert q > 0


# ═════════════════════════════════════════════════════════════════════════════
#  _direction_label
# ═════════════════════════════════════════════════════════════════════════════

def test_direction_label_strong_buy():
    assert _direction_label("buy", 80) == ("strong", "STRONG BUY")


def test_direction_label_moderate_sell():
    assert _direction_label("sell", 60) == ("moderate", "SELL")


def test_direction_label_weak_below_floor():
    """Low quality with a valid side produces WEAK BUY/SELL, never NEUTRAL."""
    assert _direction_label("buy", QUALITY_WEAK_FLOOR - 1) == ("weak", "WEAK BUY")


def test_direction_label_none_side():
    """Only side=None should produce NEUTRAL — no price data case."""
    assert _direction_label(None, 0) == ("neutral", "NEUTRAL")


# ═════════════════════════════════════════════════════════════════════════════
#  Phase-6: regime-adaptive weights + per-instrument RSI thresholds
# ═════════════════════════════════════════════════════════════════════════════

def test_dominant_regime_prefers_4h_falls_back_1h():
    assert _dominant_regime(_snap()) is None
    assert _dominant_regime(_snap(structure={"4h": {}, "1h": {}})) is None
    # 4H wins over 1H when both are readable.
    assert _dominant_regime(_snap(structure={"4h": {"regime": "bullish"},
                                            "1h": {"regime": "ranging"}})) == "bullish"
    # "insufficient" is skipped; the readable 1H regime is used.
    assert _dominant_regime(_snap(structure={"4h": {"regime": "insufficient"},
                                            "1h": {"regime": "bearish"}})) == "bearish"


def test_dominant_regime_normalizes_range():
    assert _dominant_regime(_snap(structure={"4h": {"regime": "range"},
                                            "1h": {}})) == "ranging"
    assert _dominant_regime(_snap(structure={"4h": {"regime": "ranging"},
                                            "1h": {}})) == "ranging"


def test_adaptive_weights_unknown_regime_returns_base():
    for regime in (None, "insufficient", "weird"):
        w = _adaptive_weights(regime)
        assert w == _W
        # A fresh copy — mutating it must not corrupt the base weights.
        assert w is not _W


def test_adaptive_weights_trending_boosts_structure_trims_rsi():
    for regime in ("bullish", "bearish"):
        w = _adaptive_weights(regime)
        assert w["struct_4h"] == 24.0          # 20 * 1.2
        assert w["struct_1h"] == 11.0          # 10 * 1.1
        assert w["rsi"] == 4.8                 #  6 * 0.8
        assert w["ema"] == 15                  # untouched sources stay int
        # Every scaled weight stays within ±20% of base (float rounding may
        # land a hair over the exact boundary, so add a tiny epsilon).
        for k, base in _W.items():
            rel = abs(w[k] - base) / base
            assert rel <= 0.2 + 1e-9


def test_adaptive_weights_ranging_normalizes_range():
    for regime in ("ranging", "range"):
        w = _adaptive_weights(regime)
        assert w["rsi"] == 7.2                 #  6 * 1.2
        assert w["key"] == 7.2                 #  6 * 1.2
        assert w["struct_4h"] == 16.0          # 20 * 0.8
        assert w["struct_1h"] == 8.0           # 10 * 0.8
        assert w["ema"] == 15


def test_rsi_thresholds_per_instrument():
    # Wider extremes for trend-happy instruments.
    assert _rsi_thresholds("XAU/USD") == (27, 73)
    assert _rsi_thresholds("BTC/USD") == (27, 73)
    # Tighter extremes for range-bound FX pairs.
    assert _rsi_thresholds("EUR/USD") == (32, 68)
    assert _rsi_thresholds("GBP/USD") == (32, 68)
    # Unlisted / missing symbols fall back to base 30/70.
    assert _rsi_thresholds("US30") == (30, 70)
    assert _rsi_thresholds("") == (30, 70)
    assert _rsi_thresholds() == (30, 70)


def test_evidence_uses_per_instrument_rsi_thresholds():
    """RSI 31 is oversold for EUR/USD (threshold 32) but neutral for XAU/USD
    (threshold 27) — the same snapshot votes differently per instrument."""
    snap = _snap(rsi={"1h": 31})
    ev_eur = _evidence(snap, 100.0, symbol="EUR/USD")
    ev_xau = _evidence(snap, 100.0, symbol="XAU/USD")
    eur_names = {e["name"] for e in ev_eur}
    assert "RSI oversold (1H)" in eur_names
    assert all("RSI" not in e["name"] for e in ev_xau)
    # The threshold itself is visible in the detail.
    rsi_ev = [e for e in ev_eur if e["name"] == "RSI oversold (1H)"][0]
    assert "≤ 32" in rsi_ev["detail"]


def test_evidence_adaptive_weights_in_trending_regime():
    """A trending snapshot emits structure evidence with the boosted weight."""
    snap = _snap(structure={"4h": {"regime": "bullish", "up_legs": 3,
                                   "down_legs": 0},
                            "1h": {"regime": "bullish", "up_legs": 2,
                                   "down_legs": 0}})
    ev = _evidence(snap, 100.0)
    s4 = [e for e in ev if e["name"] == "4H SMC structure"][0]
    assert s4["side"] == "buy"
    assert s4["weight"] == 24.0               # 20 * 1.2 (trending)
    s1 = [e for e in ev if e["name"] == "1H SMC structure"][0]
    assert s1["weight"] == 11.0               # 10 * 1.1 (trending)


# ═════════════════════════════════════════════════════════════════════════════
#  Regression: WAIT/NEUTRAL/NONE elimination (Aug 2026)
# ═════════════════════════════════════════════════════════════════════════════

def test_regression_vote_never_returns_none_with_evidence():
    """FIX-1: _vote() must NEVER return side=None when buy+sell > 0.
    The old code returned None when agreement was below the floor with
    equal buy/sell, causing the board to produce NEUTRAL."""
    cases = [
        # Unequal below floor
        [{"side": "buy", "weight": 22, "name": "a", "detail": ""},
         {"side": "sell", "weight": 18, "name": "b", "detail": ""}],
        # Exact tie below floor
        [{"side": "buy", "weight": 20, "name": "a", "detail": ""},
         {"side": "sell", "weight": 20, "name": "b", "detail": ""}],
        # Three-way split below floor
        [{"side": "buy", "weight": 10, "name": "a", "detail": ""},
         {"side": "sell", "weight": 10, "name": "b", "detail": ""},
         {"side": "sell", "weight": 5, "name": "c", "detail": ""}],
    ]
    for ev in cases:
        side, agreement, buy, sell = _vote(ev)
        assert side in ("buy", "sell"), (
            f"_vote returned side={side!r} for evidence "
            f"buy={buy}, sell={sell}, agreement={agreement:.2f}"
        )


def test_regression_direction_label_never_neutral_with_side():
    """FIX-2: _direction_label() must NEVER return NEUTRAL when side is set.
    Low quality → 'WEAK BUY/SELL', never NEUTRAL."""
    for side in ("buy", "sell"):
        for quality in (0, 10, QUALITY_WEAK_FLOOR - 1, QUALITY_WEAK_FLOOR):
            strength, label = _direction_label(side, quality)
            assert "NEUTRAL" not in label, (
                f"_direction_label({side!r}, {quality}) returned label={label!r}"
            )
            assert "BUY" in label or "SELL" in label, (
                f"_direction_label({side!r}, {quality}) returned label={label!r}"
            )


def test_regression_directional_confidence_never_none_with_side():
    """FIX-3: _directional_confidence() must NEVER return NONE when side is set.
    Low agreement/quality → 'LOW', never 'NONE'."""
    from advanced.board import _directional_confidence
    for side in ("buy", "sell"):
        for agreement in (None, 0.50, 0.60):
            for quality in (0, 30, 50):
                dc = _directional_confidence(side, agreement, quality)
                assert dc != "NONE", (
                    f"_directional_confidence({side!r}, {agreement}, {quality}) "
                    f"returned NONE"
                )


def test_regression_why_signal_never_returns_neutral_text():
    """FIX-4: _why_signal() must never contain 'NEUTRAL. WAIT.' text."""
    from advanced.board import _why_signal
    # With a valid side
    evidence = [{"side": "buy", "weight": 10, "name": "RSI", "detail": "oversold"},
                {"side": "sell", "weight": 5, "name": "MACD", "detail": "bearish"}]
    text = _why_signal("buy", evidence, True, {})
    assert "NEUTRAL" not in text.upper() or "NEUTRAL" not in text
    assert "WAIT" not in text.upper() or "wait for" not in text.lower()


def test_regression_vote_exact_tie_picks_side():
    """Exact tie in _vote → tie-breaker always resolves to buy or sell."""
    ev = [
        {"side": "buy",  "weight": 15, "name": "a", "detail": ""},
        {"side": "sell", "weight": 15, "name": "b", "detail": ""},
    ]
    side, agreement, buy, sell = _vote(ev)
    assert side in ("buy", "sell")
    assert buy == 15 and sell == 15
    assert agreement == pytest.approx(0.5)


def test_evidence_adaptive_weights_in_ranging_regime():
    """A ranging snapshot uses the base 30/70 RSI cutoffs with boosted weight.

    ``symbol="US30"`` is unlisted, so the RSI threshold falls back to the base
    30/70 — the boost is what this test isolates, not an instrument offset.
    """
    snap = _snap(structure={"4h": {"regime": "range"}, "1h": {}},
                 rsi={"1h": 28})
    ev = _evidence(snap, 100.0, symbol="US30")
    rsi_ev = [e for e in ev if e["name"] == "RSI oversold (1H)"]
    assert len(rsi_ev) == 1
    assert rsi_ev[0]["weight"] == 7.2         # 6 * 1.2 (ranging)
    assert "≤ 30" in rsi_ev[0]["detail"]      # unlisted symbol → base 30/70
    # Ranging trims structure — no structure evidence on a bare range read.
    assert all("SMC structure" not in e["name"] for e in ev)
