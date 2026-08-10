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


def test_vote_returns_none_below_floor():
    ev = [
        {"side": "buy",  "weight": 20, "name": "a", "detail": ""},
        {"side": "sell", "weight": 20, "name": "b", "detail": ""},
    ]
    side, agreement, buy, sell = _vote(ev)
    assert side is None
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


def test_direction_label_neutral_below_floor():
    assert _direction_label("buy", QUALITY_WEAK_FLOOR - 1) == ("neutral", "NEUTRAL")


def test_direction_label_none_side():
    assert _direction_label(None, 0) == ("neutral", "NEUTRAL")
