"""Tests for Geometry Engine V2 and Geometry Intelligence V2.

Covers:
  - Structural entry anchoring (FVG/OB zone, market fallback)
  - Structural SL anchoring (key level > zone > ATR fallback)
  - Tight/wide SL detection and repair
  - Obstruction-aware target mapping
  - Target clustering detection and repair
  - R:R calculation and improvement
  - Geometry reconstruction ordering guarantees
  - Integration: build_geometry + validate_and_repair end-to-end
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ── Synthetic snapshot builder ───────────────────────────────────────────────

def _make_snapshot(price=2350.0, atr=15.0, key_levels=None,
                   fvg_4h=None, fvg_1h=None,
                   ob_4h=None, ob_1h=None,
                   liq=None):
    """Build a minimal snapshot matching board_levels._collect_zones format.

    FVG format per timeframe: {"4h": [{"bottom": float, "top": float, "side": str}, ...]}
    OB format per timeframe:  {"4h": {"bullish": [...], "bearish": [...]}, ...}
    """
    snap = {
        "live_price": price,
        "key_levels": key_levels or [],
        "fvg": {
            "4h": fvg_4h or [],
            "1h": fvg_1h or [],
        },
        "order_blocks": {
            "4h": ob_4h or {"bullish": [], "bearish": []},
            "1h": ob_1h or {"bullish": [], "bearish": []},
        },
        "liquidity": liq or {},
    }
    return snap


def _make_signal(bias="long", entry_zone=None, sl=None, t1=None, t2=None,
                 t3=None, rr="1:2.0", entry_kind="market"):
    """Build a minimal signal for geometry testing."""
    sig = {
        "bias": bias,
        "entry_zone": entry_zone,
        "entry_kind": entry_kind,
        "stop_loss": sl,
        "target_1": t1,
        "target_2": t2,
        "target_3": t3,
        "reward_risk": rr,
    }
    return sig


def _make_board(atr=15.0, tf=""):
    return {"atr": atr, "chart_timeframe": tf, "trade_quality": 50,
            "quality_label": "Moderate"}


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 1: Structural Entry & Invalidation
# ═════════════════════════════════════════════════════════════════════════════

class TestAnchorEntry:
    def test_keeps_brain_structural_entry_in_reach(self):
        from advanced.geometry_engine import _anchor_entry
        snap = _make_snapshot(price=2350.0, atr=15.0)
        sig = _make_signal(entry_zone={"low": 2345.0, "high": 2348.0},
                           entry_kind="pullback")
        lo, hi, kind, note = _anchor_entry(sig, snap, "buy", 15.0)
        assert kind == "pullback"
        assert lo == 2345.0

    def test_picks_fvg_entry_when_brain_is_market(self):
        from advanced.geometry_engine import _anchor_entry
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            fvg_1h=[{"bottom": 2338.0, "top": 2342.0, "side": "bullish"}])
        sig = _make_signal(entry_kind="market")
        lo, hi, kind, note = _anchor_entry(sig, snap, "buy", 15.0)
        assert kind == "FVG (1H)"
        assert lo == 2338.0
        assert "pullback" in note

    def test_market_entry_fallback_when_no_zones(self):
        from advanced.geometry_engine import _anchor_entry
        snap = _make_snapshot(price=2350.0, atr=15.0)
        sig = _make_signal(entry_kind="market")
        lo, hi, kind, note = _anchor_entry(sig, snap, "buy", 15.0)
        assert kind == "market"
        assert lo == 2350.0

    def test_rejects_brain_entry_out_of_reach(self):
        from advanced.geometry_engine import _anchor_entry
        snap = _make_snapshot(price=2350.0, atr=15.0)
        # Brain entry is 4×ATR away — out of reach
        sig = _make_signal(entry_zone={"low": 2290.0, "high": 2295.0},
                           entry_kind="pullback")
        lo, hi, kind, note = _anchor_entry(sig, snap, "buy", 15.0)
        # Should fall back to market (no zones in snapshot)
        assert kind == "market"


class TestAnchorSl:
    def test_structural_sl_anchored_to_key_level(self):
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0, "type": "support"},
                        {"price": 2360.0, "type": "resistance"}])
        sl, kind, inv, issues = _anchor_sl(
            _make_signal(), snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert kind in ("structural", "structural_relaxed")
        assert sl < 2340.0

    def test_tight_sl_widened(self):
        from advanced.geometry_engine import _anchor_sl
        # Structural level far below so the structural SL is also far
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2310.0, "type": "support"}])
        # Brain SL at 2339.5 — only 0.5 from entry_low (2340.0)
        # 0.5 < 0.10 × 15 = 1.5, so this is suspiciously tight
        sig = _make_signal(sl=2339.5)
        sl, kind, inv, issues = _anchor_sl(sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert any("tight" in i for i in issues)

    def test_wide_sl_tightened(self):
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0, "type": "support"}])
        # SL is 40 points away — 2.67×ATR — too wide
        sig = _make_signal(sl=2300.0)
        sl, kind, inv, issues = _anchor_sl(sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert any("wide" in i for i in issues)

    def test_sl_on_wrong_side_replaced(self):
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(price=2350.0, atr=15.0)
        # SL above entry for buy — wrong side
        sig = _make_signal(sl=2360.0)
        sl, kind, inv, issues = _anchor_sl(sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert sl < 2340.0
        assert any("wrong side" in i for i in issues)

    def test_atr_fallback_when_no_structure(self):
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(price=2350.0, atr=15.0)
        sig = _make_signal()
        sl, kind, inv, issues = _anchor_sl(sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert kind == "atr_fallback"

    def test_sell_sl_above_entry(self):
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2370.0, "type": "resistance"}])
        sl, kind, inv, issues = _anchor_sl(
            _make_signal(bias="short"), snap, "sell", 2348.0, 2352.0, 15.0, 2)
        assert sl > 2352.0


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 2: Obstruction & Target Mapping
# ═════════════════════════════════════════════════════════════════════════════

class TestObstruction:
    def test_bearish_zone_blocks_buy_target(self):
        from advanced.geometry_engine import _check_obstruction
        zones = [(2355.0, 2365.0, "OB (1H)", "bearish", "1h")]
        assert _check_obstruction(2370.0, "buy", 2345.0, zones) is True

    def test_bullish_zone_blocks_sell_target(self):
        from advanced.geometry_engine import _check_obstruction
        zones = [(2330.0, 2340.0, "OB (1H)", "bullish", "1h")]
        assert _check_obstruction(2325.0, "sell", 2348.0, zones) is True

    def test_no_obstruction_when_zone_outside_range(self):
        from advanced.geometry_engine import _check_obstruction
        zones = [(2355.0, 2365.0, "OB (1H)", "bearish", "1h")]
        # Target is below the zone — not blocked
        assert _check_obstruction(2352.0, "buy", 2345.0, zones) is False

    def test_no_obstruction_empty_zones(self):
        from advanced.geometry_engine import _check_obstruction
        assert _check_obstruction(2370.0, "buy", 2345.0, []) is False


class TestMapTargets:
    def test_builds_3_tps_from_key_levels(self):
        from advanced.geometry_engine import _map_targets
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2360.0}, {"price": 2375.0},
                        {"price": 2390.0}, {"price": 2400.0}])
        t1, t2, t3, issues, tsrc = _map_targets(snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert t1 is not None and t2 is not None and t3 is not None
        assert t1 < t2 < t3  # ascending for buy
        # Structural key levels carry provenance, never passed as atr_fallback
        assert tsrc.get("target_1") == "key_level"

    def test_marks_blocked_tps_in_issues(self):
        from advanced.geometry_engine import _map_targets
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2360.0}, {"price": 2380.0}, {"price": 2400.0}],
            ob_1h={"bullish": [],
                   "bearish": [{"bottom": 2365.0, "top": 2375.0}]})
        t1, t2, t3, issues, tsrc = _map_targets(snap, "buy", 2340.0, 2345.0, 15.0, 2)
        # At least one TP was blocked
        assert any("blocked" in i for i in issues)

    def test_sell_tps_descending(self):
        from advanced.geometry_engine import _map_targets
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2340.0}, {"price": 2325.0},
                        {"price": 2310.0}, {"price": 2290.0}])
        t1, t2, t3, issues, tsrc = _map_targets(snap, "sell", 2348.0, 2352.0, 15.0, 2)
        assert t1 > t2 > t3  # descending for sell

    def test_intraday_cap_applied(self):
        from advanced.geometry_engine import _map_targets
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2400.0}, {"price": 2420.0},
                        {"price": 2450.0}, {"price": 2500.0}])
        t1, t2, t3, issues, tsrc = _map_targets(snap, "buy", 2340.0, 2345.0, 15.0, 2,
                                           intraday=True)
        # All TPs should be within 2.5×ATR = 37.5 of entry_high
        assert t1 - 2345.0 <= 37.5 + 0.1
        assert t2 - 2345.0 <= 37.5 + 0.1
        assert t3 - 2345.0 <= 37.5 + 0.1

    def test_fills_missing_tps_with_atr(self):
        from advanced.geometry_engine import _map_targets
        snap = _make_snapshot(price=2350.0, atr=15.0)
        t1, t2, t3, issues, tsrc = _map_targets(snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert t1 is not None
        assert t2 is not None
        assert t3 is not None
        # No structural data → every TP is an explicit atr_fallback
        assert tsrc.get("target_1") == "atr_fallback"


# ═════════════════════════════════════════════════════════════════════════════
#  Sub-component 3: Real-Time Geometry Reconstruction
# ═════════════════════════════════════════════════════════════════════════════

class TestReconstructGeometry:
    def test_swaps_inverted_entry(self):
        from advanced.geometry_engine import _reconstruct_geometry
        geo = {
            "entry_zone": {"low": 2350.0, "high": 2340.0},  # inverted!
            "stop_loss": 2330.0,
            "target_1": 2360.0, "target_2": 2370.0, "target_3": 2380.0,
        }
        geo, issues = _reconstruct_geometry(
            geo, _make_snapshot(), "buy", 15.0, 2)
        assert geo["entry_zone"]["low"] < geo["entry_zone"]["high"]
        assert any("swapped" in i for i in issues)

    def test_corrects_sl_on_wrong_side(self):
        from advanced.geometry_engine import _reconstruct_geometry
        geo = {
            "entry_zone": {"low": 2340.0, "high": 2345.0},
            "stop_loss": 2350.0,  # above entry for buy
            "target_1": 2360.0, "target_2": 2370.0, "target_3": 2380.0,
        }
        geo, issues = _reconstruct_geometry(
            geo, _make_snapshot(), "buy", 15.0, 2)
        assert geo["stop_loss"] < 2340.0
        assert any("corrected" in i for i in issues)

    def test_orders_buy_tps_ascending(self):
        from advanced.geometry_engine import _reconstruct_geometry
        geo = {
            "entry_zone": {"low": 2340.0, "high": 2345.0},
            "stop_loss": 2330.0,
            "target_1": 2360.0, "target_2": 2355.0, "target_3": 2370.0,  # t2 < t1
        }
        geo, issues = _reconstruct_geometry(
            geo, _make_snapshot(), "buy", 15.0, 2)
        assert geo["target_1"] < geo["target_2"] < geo["target_3"]

    def test_orders_sell_tps_descending(self):
        from advanced.geometry_engine import _reconstruct_geometry
        geo = {
            "entry_zone": {"low": 2348.0, "high": 2352.0},
            "stop_loss": 2365.0,
            "target_1": 2340.0, "target_2": 2345.0, "target_3": 2330.0,  # t2 > t1
        }
        geo, issues = _reconstruct_geometry(
            geo, _make_snapshot(), "sell", 15.0, 2)
        assert geo["target_1"] > geo["target_2"] > geo["target_3"]

    def test_rr_computed_correctly_for_buy(self):
        from advanced.geometry_engine import _reconstruct_geometry
        geo = {
            "entry_zone": {"low": 2340.0, "high": 2345.0},
            "stop_loss": 2330.0,  # risk = 15
            "target_1": 2375.0,  # reward = 30
            "target_2": 2390.0, "target_3": 2400.0,
        }
        geo, issues = _reconstruct_geometry(
            geo, _make_snapshot(), "buy", 15.0, 2)
        assert geo["rr_value"] == 2.0
        assert geo["reward_risk"] == "1:2.0"
        assert geo["rr_ok"] is True

    def test_rr_computed_correctly_for_sell(self):
        from advanced.geometry_engine import _reconstruct_geometry
        geo = {
            "entry_zone": {"low": 2348.0, "high": 2352.0},
            "stop_loss": 2363.0,  # risk = 2363 - 2348 = 15
            "target_1": 2318.0,  # reward = 2348 - 2318 = 30
            "target_2": 2300.0, "target_3": 2280.0,
        }
        geo, issues = _reconstruct_geometry(
            geo, _make_snapshot(), "sell", 15.0, 2)
        assert geo["rr_value"] == 2.0
        assert geo["rr_ok"] is True


# ═════════════════════════════════════════════════════════════════════════════
#  Top-level: build_geometry
# ═════════════════════════════════════════════════════════════════════════════

class TestBuildGeometry:
    def test_returns_none_for_neutral_bias(self):
        from advanced.geometry_engine import build_geometry
        sig = _make_signal(bias="neutral")
        geo, issues, trace = build_geometry(sig, _make_snapshot(), _make_board())
        assert geo is None

    def test_returns_none_for_missing_price(self):
        from advanced.geometry_engine import build_geometry
        sig = _make_signal(bias="long")
        geo, issues, trace = build_geometry(sig, _make_snapshot(price=None),
                                           _make_board())
        assert geo is None

    def test_returns_none_for_missing_atr(self):
        from advanced.geometry_engine import build_geometry
        sig = _make_signal(bias="long")
        geo, issues, trace = build_geometry(sig, _make_snapshot(), _make_board(atr=None))
        assert geo is None

    def test_complete_geometry_for_buy(self):
        from advanced.geometry_engine import build_geometry
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0}, {"price": 2360.0},
                        {"price": 2375.0}, {"price": 2390.0}])
        sig = _make_signal(bias="long")
        geo, issues, trace = build_geometry(sig, snap, _make_board(atr=15.0))
        assert geo is not None
        assert "entry_zone" in geo
        assert "stop_loss" in geo
        assert "target_1" in geo
        assert "target_2" in geo
        assert "target_3" in geo
        assert "reward_risk" in geo
        assert geo["entry_zone"]["low"] <= geo["entry_zone"]["high"]
        assert geo["stop_loss"] < geo["entry_zone"]["low"]
        assert geo["target_1"] < geo["target_2"] < geo["target_3"]

    def test_complete_geometry_for_sell(self):
        from advanced.geometry_engine import build_geometry
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0}, {"price": 2325.0},
                        {"price": 2310.0}, {"price": 2370.0}])
        sig = _make_signal(bias="short")
        geo, issues, trace = build_geometry(sig, snap, _make_board(atr=15.0))
        assert geo is not None
        assert geo["stop_loss"] > geo["entry_zone"]["high"]
        assert geo["target_1"] > geo["target_2"] > geo["target_3"]

    def test_trace_contains_expected_keys(self):
        from advanced.geometry_engine import build_geometry
        snap = _make_snapshot(price=2350.0, atr=15.0)
        sig = _make_signal(bias="long")
        geo, issues, trace = build_geometry(sig, snap, _make_board(atr=15.0))
        assert "entry_kind" in trace
        assert "sl_kind" in trace
        assert "repairs" in trace


# ═════════════════════════════════════════════════════════════════════════════
#  Geometry Intelligence: validate_and_repair
# ═════════════════════════════════════════════════════════════════════════════

class TestValidateAndRepair:
    def test_no_repair_for_clean_geometry(self):
        from advanced.geometry_intelligence import validate_and_repair
        sig = _make_signal(bias="long", sl=2330.0, t1=2380.0, t2=2400.0, t3=2420.0)
        sig["entry_zone"] = {"low": 2340.0, "high": 2345.0}
        snap = _make_snapshot(price=2350.0, atr=15.0)
        sig, issues, repaired = validate_and_repair(sig, snap, _make_board(atr=15.0))
        # Clean geometry should have no suspicious patterns
        # (R:R = 30/15 = 2.0 which is fine)
        assert not any("suspiciously tight" in i for i in issues)

    def test_repair_tight_sl(self):
        from advanced.geometry_intelligence import validate_and_repair
        # SL only 0.3 points from entry — too tight for 15.0 ATR
        sig = _make_signal(bias="long", sl=2344.7, t1=2380.0, t2=2400.0, t3=2420.0)
        sig["entry_zone"] = {"low": 2340.0, "high": 2345.0}
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0}])
        sig, issues, repaired = validate_and_repair(sig, snap, _make_board(atr=15.0))
        assert sig["stop_loss"] < 2344.0  # should be widened

    def test_detects_clustered_tps(self):
        from advanced.geometry_intelligence import validate_and_repair
        sig = _make_signal(bias="long", sl=2330.0, t1=2360.0, t2=2361.0, t3=2362.0)
        sig["entry_zone"] = {"low": 2340.0, "high": 2345.0}
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2370.0}, {"price": 2390.0}, {"price": 2410.0}])
        sig, issues, repaired = validate_and_repair(sig, snap, _make_board(atr=15.0))
        assert any("cluster" in i for i in issues)

    def test_no_repair_for_non_directional(self):
        from advanced.geometry_intelligence import validate_and_repair
        sig = _make_signal(bias="neutral")
        sig, issues, repaired = validate_and_repair(sig, _make_snapshot(), _make_board())
        assert repaired is False

    def test_ensure_complete_geometry_fills_missing(self):
        from advanced.geometry_intelligence import ensure_complete_geometry
        sig = {
            "bias": "long",
            "entry_zone": {"low": 2340.0, "high": 2345.0},
            "stop_loss": None,
            "target_1": None,
            "target_2": None,
            "target_3": None,
        }
        snap = _make_snapshot(price=2350.0, atr=15.0)
        issues = ensure_complete_geometry(sig, snap, _make_board(atr=15.0),
                                         "buy", 15.0, 2)
        assert sig["stop_loss"] is not None
        assert sig["target_1"] is not None
        assert sig["target_2"] is not None
        assert sig["target_3"] is not None
        assert len(issues) > 0


# ═════════════════════════════════════════════════════════════════════════════
#  End-to-end: build_geometry → validate_and_repair
# ═════════════════════════════════════════════════════════════════════════════

class TestEndToEnd:
    def test_full_pipeline_buy_with_obstruction(self):
        from advanced.geometry_engine import build_geometry
        from advanced.geometry_intelligence import validate_and_repair
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0}, {"price": 2360.0},
                        {"price": 2375.0}, {"price": 2390.0}],
            ob_1h={"bullish": [],
                   "bearish": [{"bottom": 2362.0, "top": 2372.0}]})
        sig = _make_signal(bias="long")
        board = _make_board(atr=15.0)

        geo, geo_issues, trace = build_geometry(sig, snap, board)
        assert geo is not None
        # Apply geometry to signal
        for k, v in geo.items():
            sig[k] = v

        sig, intel_issues, repaired = validate_and_repair(sig, snap, board)
        # Signal should have complete geometry
        assert sig.get("stop_loss") is not None
        assert sig.get("target_1") is not None
        assert sig.get("target_2") is not None
        assert sig.get("target_3") is not None

    def test_full_pipeline_sell(self):
        from advanced.geometry_engine import build_geometry
        from advanced.geometry_intelligence import validate_and_repair
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0}, {"price": 2325.0},
                        {"price": 2370.0}])
        sig = _make_signal(bias="short")
        board = _make_board(atr=15.0)

        geo, geo_issues, trace = build_geometry(sig, snap, board)
        assert geo is not None
        for k, v in geo.items():
            sig[k] = v

        sig, intel_issues, repaired = validate_and_repair(sig, snap, board)
        assert sig.get("stop_loss") > 2352.0  # above entry for sell
        assert sig.get("target_1") is not None


# ═════════════════════════════════════════════════════════════════════════════
#  Structural noise guard — regression tests for the stopped-out SELL
#  (Entry 4520.20 / SL 4525.25 / Structural Invalidation 4532.23): the old
#  logic accepted a Brain SL floating materially short of genuine
#  invalidation, so normal XAUUSD noise swept it before the setup failed.
# ═════════════════════════════════════════════════════════════════════════════

class TestStructuralNoiseGuard:
    def test_sell_noise_guard_widens_to_invalidation(self):
        """Real failure pattern (SELL): Brain SL 4525.25 sits 0.47×ATR short
        of invalidation 4532.23 — must widen to the invalidation + buffer."""
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=4518.0, atr=15.0,
            key_levels=[{"price": 4532.23, "type": "resistance"}])
        sig = _make_signal(bias="short",
                           entry_zone={"low": 4515.20, "high": 4520.20},
                           sl=4525.25)
        sl, kind, inv, issues = _anchor_sl(
            sig, snap, "sell", 4515.20, 4520.20, 15.0, 2)
        assert sl == 4532.98          # 4532.23 + 0.05×ATR sweep buffer
        assert kind == "structural_noise_guard"
        # Invalidation reports the GENUINE anchor level (not a fabricated
        # legacy value), on the correct side of entry
        assert inv == 4532.23
        assert inv > 4520.20          # beyond entry_high for a sell
        assert any("short of structural invalidation" in i for i in issues)

    def test_buy_noise_guard_widens_to_invalidation(self):
        """Mirror of the failure pattern (LONG): Brain SL floating short of
        support-based invalidation must widen to the invalidation + buffer."""
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=4518.0, atr=15.0,
            key_levels=[{"price": 4503.23, "type": "support"}])
        sig = _make_signal(bias="long",
                           entry_zone={"low": 4515.20, "high": 4520.20},
                           sl=4510.15)
        sl, kind, inv, issues = _anchor_sl(
            sig, snap, "buy", 4515.20, 4520.20, 15.0, 2)
        assert sl == 4502.48          # 4503.23 − 0.05×ATR sweep buffer
        assert kind == "structural_noise_guard"
        assert inv == 4503.23         # genuine anchor, not a legacy guess
        assert inv < 4515.20          # below entry_low for a buy
        assert any("short of structural invalidation" in i for i in issues)

    def test_valid_brain_sl_at_invalidation_preserved(self):
        """A tight-but-genuinely-valid SL sitting ON its invalidation is NOT
        widened — precision is preserved, only noise-stops are repaired."""
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2330.0, "type": "support"}])
        sig = _make_signal(entry_zone={"low": 2340.0, "high": 2345.0},
                           sl=2330.0)
        sl, kind, inv, issues = _anchor_sl(
            sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert sl == 2330.0           # untouched
        assert kind == "brain_structural"
        assert issues == []

    def test_nearest_defensible_not_widest(self):
        """With two valid levels below, the NEAREST defensible one hosts the
        stop — wide invalidation is never blindly selected."""
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2325.0, "type": "support"},
                        {"price": 2290.0, "type": "support"}])
        sig = _make_signal(entry_zone={"low": 2340.0, "high": 2345.0})
        sl, kind, inv, issues = _anchor_sl(
            sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert sl == 2324.25          # anchored to 2325, NOT 2290
        assert kind == "structural"
        assert inv == 2325.0

    def test_sweep_noise_floor_clamp(self):
        """Any final stop closer than 0.30×ATR to entry is clamped out to the
        sweep-noise floor, whatever its source."""
        from advanced.geometry_engine import _anchor_sl
        snap = _make_snapshot(price=2350.0, atr=15.0)   # no structure at all
        sig = _make_signal(entry_zone={"low": 2340.0, "high": 2345.0},
                           sl=2338.2)                    # 0.12×ATR risk
        sl, kind, inv, issues = _anchor_sl(
            sig, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert sl == 2335.5           # 2340 − 0.30×ATR
        assert any("sweep-noise floor" in i for i in issues)

    def test_end_to_end_sell_failure_pattern(self):
        """Full pipeline on the real failure numbers: build_geometry widens
        the noise-stop, validate_and_repair confirms clean geometry and
        recalculates R:R from the repaired stop."""
        from advanced.geometry_engine import build_geometry
        from advanced.geometry_intelligence import validate_and_repair
        snap = _make_snapshot(
            price=4518.0, atr=15.0,
            key_levels=[{"price": 4532.23, "type": "resistance"}])
        sig = _make_signal(bias="short",
                           entry_zone={"low": 4515.20, "high": 4520.20},
                           sl=4525.25, t1=4480.0, t2=4460.0, t3=4440.0,
                           entry_kind="pullback")
        board = _make_board(atr=15.0)

        geo, geo_issues, trace = build_geometry(sig, snap, board)
        assert trace.get("sl_kind") == "structural_noise_guard"
        assert geo["stop_loss"] == 4532.98
        assert geo["invalidation"] == 4532.23   # genuine anchor reported
        assert geo["invalidation"] > sig["entry_zone"]["high"]

        for k, v in geo.items():
            sig[k] = v
        sig, intel_issues, repaired = validate_and_repair(sig, snap, board)
        # Engine already produced a noise-defensible stop — intelligence
        # must confirm it clean, not re-repair it
        assert sig["stop_loss"] == 4532.98
        assert repaired is False
        # R:R recalculated from the repaired geometry (not the Brain's claim)
        risk = sig["stop_loss"] - sig["entry_zone"]["low"]
        reward = sig["entry_zone"]["low"] - sig["target_1"]
        expected_rr = round(reward / risk, 2)
        assert sig["rr_value"] == expected_rr
        assert sig["reward_risk"] == "1:%s" % expected_rr

    def test_intelligence_detects_and_repairs_noise_band(self):
        """Intelligence layer independently catches a noise-band SL that
        bypassed the engine, repairs it to the nearest defensible level, and
        recalculates R:R afterwards."""
        from advanced.geometry_intelligence import (_detect_suspicious_geometry,
                                                    _repair_sl,
                                                    validate_and_repair)
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2325.0, "type": "support"}])

        # Detection: SL 2334 floats 0.60×ATR short of invalidation 2325
        sig = _make_signal(entry_zone={"low": 2340.0, "high": 2345.0},
                           sl=2334.0)
        issues = _detect_suspicious_geometry(sig, snap, "buy", 15.0, 2)
        assert any("SL inside noise band" in i for i in issues)

        # Repair: re-anchor to nearest noise-defensible level
        sig2 = _make_signal(entry_zone={"low": 2340.0, "high": 2345.0},
                            sl=2334.0)
        repairs = _repair_sl(sig2, snap, "buy", 2340.0, 2345.0, 15.0, 2)
        assert sig2["stop_loss"] == 2324.25
        assert any("noise-defensible" in r for r in repairs)

        # Full gate: repair + R:R recalculation from the new stop
        sig3 = _make_signal(entry_zone={"low": 2340.0, "high": 2345.0},
                            sl=2334.0, t1=2380.0, t2=2400.0, t3=2420.0,
                            rr="1:2.0")
        sig3, all_issues, repaired = validate_and_repair(
            sig3, snap, _make_board(atr=15.0))
        assert repaired is True
        assert sig3["stop_loss"] == 2324.25
        # risk = 2345 − 2324.25 = 20.75, reward = 2380 − 2345 = 35 → 1.69
        assert sig3["rr_value"] == 1.69
        assert sig3["reward_risk"] == "1:1.69"
        assert sig3["rr_ok"] is True


# ═════════════════════════════════════════════════════════════════════════════
#  Whole-Geometry Evaluation (Sub-component 4) — regression for the audited
#  production case: BUY Entry 4555.28–4558.72 / SL 4525.89 / TP1 4578.89 /
#  R:R 1:0.61.  The joint pass must either extend TP1 to a realizable level
#  reaching MIN_RR or honestly downgrade — never tighten SL to manufacture R:R.
# ═════════════════════════════════════════════════════════════════════════════

class TestWholeGeometry:
    def _audited_buy_snapshot(self):
        """Reconstruct the audited production snapshot shape.

        Entry zone 4555.28–4558.72 (bullish FVG), SL anchored at key support
        4526.14 − buffer, TP1 blocked short of entry by the nearest key level
        4578.89 → R:R = (4578.89−4558.72)/(4558.72−4525.89) ≈ 0.61.
        ATR ≈ 33.62 so 4592.34 = entry_high + 1.0×ATR is reachable.
        """
        return _make_snapshot(
            price=4550.0, atr=33.62,
            key_levels=[{"price": 4526.14, "type": "support"},
                        {"price": 4578.89, "type": "resistance"},
                        {"price": 4640.0, "type": "resistance"}],
            fvg_1h=[{"bottom": 4555.28, "top": 4558.72, "side": "bullish"}])

    def test_repair_rr_keeps_honest_subfloor_geometry(self):
        """Audited case: sub-floor R:R (0.61) is left honest — geometry is
        NEVER mutated to reach MIN_RR.

        The R:R-manufacture directive forbids tightening SL, extending TP1
        along an ATR ladder, or moving any level purely to hit the floor.
        validate_and_repair now reports the honest sub-floor R:R, keeps SL
        and TP1 exactly where the engine placed them, and marks rr_ok False.
        """
        from advanced.geometry_intelligence import validate_and_repair
        snap = self._audited_buy_snapshot()
        sig = _make_signal(
            bias="long",
            entry_zone={"low": 4555.28, "high": 4558.72},
            sl=4525.89, t1=4578.89, t2=4600.0, t3=4640.0)
        out, issues, repaired = validate_and_repair(
            sig, snap, _make_board(atr=33.62))
        # risk = 4558.72 − 4525.89 = 32.83; reward = 4578.89 − 4558.72 = 20.17
        assert out["rr_value"] == 0.61, (
            "R:R must stay honest at 0.61, got %s — geometry was mutated to "
            "manufacture the ratio" % out["rr_value"])
        assert out["rr_ok"] is False  # sub-floor flagged, not fabricated
        # SL must NOT have been tightened to manufacture the improvement
        assert abs(out["stop_loss"] - 4525.89) < 0.01, (
            "SL moved from %s — R:R must never come from stop shrinkage"
            % out["stop_loss"])
        # TP1 must NOT have been extended along an ATR ladder to hit MIN_RR
        assert abs(out["target_1"] - 4578.89) < 0.01, (
            "TP1 moved from %s — R:R must never come from target inflation"
            % out["target_1"])
        assert any("below" in i and "honest" in i for i in issues), \
            "expected an honest sub-floor R:R report in issues: %s" % issues

    def test_whole_geometry_primary_ok_no_downgrade(self):
        """When primary geometry already clears MIN_RR, no re-anchor/downgrade."""
        from advanced.geometry_engine import build_geometry
        snap = self._audited_buy_snapshot()
        sig = _make_signal(
            bias="long",
            entry_zone={"low": 4555.28, "high": 4558.72},
            sl=4525.89, t1=4592.34, t2=4610.0, t3=4640.0)
        geo, issues, trace = build_geometry(sig, snap, _make_board(atr=33.62))
        assert geo is not None
        wg = trace.get("whole_geometry") or {}
        if wg.get("joint_rr") is not None and wg["joint_rr"] >= 1.0:
            primary_rr = (geo["target_1"] - geo["entry_zone"]["high"]) / \
                         (geo["entry_zone"]["high"] - geo["stop_loss"])
            assert primary_rr >= 1.0
            assert "re-anchored" not in str(wg.get("quality_downgrade") or "")

    def test_whole_geometry_downgrades_when_no_combination_clears(self):
        """No structural alternative can clear MIN_RR → honest downgrade,
        directional signal preserved."""
        from advanced.geometry_engine import build_geometry
        # Huge SL distance vs tiny target headroom: every combination fails
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2200.0, "type": "support"},
                        {"price": 2360.0, "type": "resistance"}])
        sig = _make_signal(
            bias="long",
            entry_zone={"low": 2340.0, "high": 2345.0},
            sl=2200.0, t1=2358.0, t2=2359.0, t3=2360.0)
        geo, issues, trace = build_geometry(snap and sig, snap,
                                            _make_board(atr=15.0))
        assert geo is not None  # signal stays directional
        wg = trace.get("whole_geometry") or {}
        dg = wg.get("quality_downgrade")
        assert dg is not None and "downgraded" in dg
        assert geo.get("quality_downgrade") == dg

    def test_whole_geometry_reanchors_to_alternative_entry(self):
        """Primary entry fails R:R but an alternative bullish zone within
        1.4×ATR clears it → geometry adopts that entry + its own anchored SL."""
        from advanced.geometry_engine import build_geometry
        snap = _make_snapshot(
            price=2350.0, atr=15.0,
            key_levels=[{"price": 2325.0, "type": "support"},
                        {"price": 2400.0, "type": "resistance"}],
            fvg_1h=[
                # Primary: shallow FVG whose TP1 rung sits just above entry
                {"bottom": 2340.0, "top": 2345.0, "side": "bullish"},
                # Alternative: deeper FVG — same SL anchor but more headroom
                {"bottom": 2332.0, "top": 2336.0, "side": "bullish"},
            ])
        sig = _make_signal(
            bias="long",
            entry_zone={"low": 2340.0, "high": 2345.0},
            sl=2324.25, t1=2350.0, t2=2360.0, t3=2400.0)
        geo, issues, trace = build_geometry(sig, snap, _make_board(atr=15.0))
        assert geo is not None
        wg = trace.get("whole_geometry") or {}
        # Either the primary was fine, or the engine adopted the deeper zone
        rr = geo.get("rr_value")
        assert rr is not None
        if wg.get("joint_rr") is not None and wg["joint_rr"] >= 1.0 and rr < 1.0:
            assert "+whole_geo_reanchor" in trace.get("entry_kind", "")
            assert geo["entry_zone"]["low"] == 2332.0
            # Adopted SL comes from the same structural anchoring rules
            assert geo["stop_loss"] < geo["entry_zone"]["low"]

    def test_sell_mirror_sl_never_tightened_for_rr(self):
        """SHORT mirror of the audited pattern: sub-floor R:R (0.61) left
        honest — SL and TP1 untouched, rr_ok False."""
        from advanced.geometry_intelligence import validate_and_repair
        snap = _make_snapshot(
            price=4550.0, atr=33.62,
            key_levels=[{"price": 4573.86, "type": "resistance"},
                        {"price": 4521.11, "type": "support"},
                        {"price": 4460.0, "type": "support"}],
            fvg_1h=[{"bottom": 4541.28, "top": 4544.72, "side": "bearish"}])
        sig = _make_signal(
            bias="short",
            entry_zone={"low": 4541.28, "high": 4544.72},
            sl=4574.11, t1=4521.11, t2=4500.0, t3=4460.0)
        out, issues, repaired = validate_and_repair(
            sig, snap, _make_board(atr=33.62))
        # risk = 4574.11 − 4541.28 = 32.83; reward = 4541.28 − 4521.11 = 20.17
        assert out["rr_value"] == 0.61, (
            "mirrored R:R must stay honest at 0.61, got %s — geometry mutated"
            % out["rr_value"])
        assert out["rr_ok"] is False
        assert abs(out["stop_loss"] - 4574.11) < 0.01, (
            "SL moved from %s on SHORT — forbidden" % out["stop_loss"])
        assert abs(out["target_1"] - 4521.11) < 0.01, (
            "TP1 moved from %s on SHORT — forbidden" % out["target_1"])
        assert any("below" in i and "honest" in i for i in issues), \
            "expected an honest sub-floor R:R report: %s" % issues

    def test_trace_records_joint_rr(self):
        """whole_geometry trace carries joint_rr for observability."""
        from advanced.geometry_engine import build_geometry
        snap = self._audited_buy_snapshot()
        sig = _make_signal(
            bias="long",
            entry_zone={"low": 4555.28, "high": 4558.72},
            sl=4525.89, t1=4592.34, t2=4610.0, t3=4640.0)
        geo, issues, trace = build_geometry(sig, snap, _make_board(atr=33.62))
        wg = trace.get("whole_geometry")
        assert isinstance(wg, dict)
        assert "joint_rr" in wg
        assert "quality_downgrade" in wg
