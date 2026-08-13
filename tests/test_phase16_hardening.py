"""
Phase 16 Hardening Tests — GoldBot v3.0

Verifies:
  - API governance: Twelve Data NEVER called during background polling
  - Twelve Data IS called (or attempted) during Advanced Analysis
  - Signal candidates use free data only
  - Instrument profiles are correct and complete
  - Instrument identification works for all major categories
  - Data governance ledger works
  - No safety system regressions
  - No secrets exposed
"""
import sys
import os
import types
import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class TestAPIGovernance(unittest.TestCase):
    """Phase 16 Req 2 — Twelve Data restricted to user-triggered analysis only."""

    def test_fetch_interval_free_data_skips_td(self):
        """When free_data_only=True, _td_fetch must never be called."""
        import advanced.market as mkt

        td_called = []
        orig_td = mkt._td_fetch

        def spy_td(interval, outputsize, inst):
            td_called.append(interval)
            return orig_td(interval, outputsize, inst)

        import pandas as pd
        import numpy as np
        from datetime import timedelta
        # Build a small fake yfinance DataFrame
        dates = pd.date_range(end=datetime.now(timezone.utc), periods=10, freq="h")
        fake_df = pd.DataFrame(
            {"Open": 2000.0, "High": 2002.0, "Low": 1998.0, "Close": 2001.0, "Volume": 100.0},
            index=dates
        )
        fake_df.index.name = "timestamp"

        with patch.object(mkt, "_td_fetch", side_effect=spy_td), \
             patch.object(mkt, "_yf_fetch", return_value=(fake_df, "yfinance")), \
             patch.object(mkt, "_cache_hit", return_value=(None, None)), \
             patch("advanced.market.save_memory"), \
             patch("advanced.market.load_memory", return_value={}):
            mkt.fetch_interval("1h", symbol="XAU/USD", free_data_only=True)

        self.assertEqual(td_called, [], "_td_fetch was called even with free_data_only=True")

    def test_fetch_interval_normal_attempts_td(self):
        """When free_data_only=False (default), _td_fetch should be attempted."""
        import advanced.market as mkt

        td_called = []
        import pandas as pd
        dates = pd.date_range(end=datetime.now(timezone.utc), periods=10, freq="h")
        fake_df = pd.DataFrame(
            {"Open": 2000.0, "High": 2002.0, "Low": 1998.0, "Close": 2001.0, "Volume": 100.0},
            index=dates
        )
        fake_df.index.name = "timestamp"

        def spy_td(interval, outputsize, inst):
            td_called.append(interval)
            return fake_df, "twelvedata"

        with patch.object(mkt, "_td_fetch", side_effect=spy_td), \
             patch.object(mkt, "_cache_hit", return_value=(None, None)), \
             patch("advanced.market.save_memory"), \
             patch("advanced.market.load_memory", return_value={}):
            mkt.fetch_interval("1h", symbol="XAU/USD", free_data_only=False)

        self.assertGreater(len(td_called), 0, "_td_fetch was NOT called with free_data_only=False")

    def test_signal_candidates_use_free_data(self):
        """get_signal_candidates must always use free_data_only=True."""
        import inspect
        import advanced.signal_candidates as sc

        source = inspect.getsource(sc.get_signal_candidates)
        # All fetch_interval calls should have free_data_only=True
        self.assertIn("free_data_only=True", source,
                      "signal_candidates.get_signal_candidates missing free_data_only=True")
        # And must NOT have free_data_only=False
        self.assertNotIn("free_data_only=False", source,
                         "signal_candidates uses free_data_only=False — this would consume Twelve Data credits")

    def test_loadAll_does_not_call_sig_terminal(self):
        """The loadAll JS function must NOT contain loadSigTerminal() call."""
        html_path = os.path.join(
            os.path.dirname(__file__), "..",
            "dashboard", "templates", "index.html"
        )
        with open(html_path, encoding="utf-8") as f:
            html = f.read()

        # Find loadAll function body
        idx = html.find("function loadAll()")
        self.assertGreater(idx, 0, "loadAll() function not found in index.html")
        # Extract function body (up to the closing brace)
        chunk = html[idx:idx + 1200]
        self.assertNotIn("loadSigTerminal()", chunk,
                         "loadAll() still contains loadSigTerminal() — auto-polling SIG terminal violates API governance")

    def test_scan_markets_button_exists_in_sig_panel(self):
        """SIG panel must have a manual SCAN MARKETS button."""
        html_path = os.path.join(
            os.path.dirname(__file__), "..",
            "dashboard", "templates", "index.html"
        )
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("SCAN MARKETS", html,
                      "SCAN MARKETS button missing from SIG panel")


class TestInstrumentProfiles(unittest.TestCase):
    """Phase 16 Req 7-9 — Instrument profiles correct."""

    def test_xauusd_profile_is_metal(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("XAU/USD")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "METAL")
        self.assertIn("SMC_ICT", p["weights"])
        self.assertFalse(p["is_default_profile"])

    def test_nifty_profile_is_indian_index(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("NIFTY")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "EQUITY_INDEX")
        self.assertIn("INDIA", p["primary_session"])
        self.assertFalse(p["is_default_profile"])

    def test_eurusd_profile_is_forex(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("EUR/USD")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "FOREX")
        self.assertFalse(p["is_default_profile"])

    def test_btcusd_profile_is_crypto(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("BTC/USD")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "CRYPTO")
        self.assertEqual(p["market_hours"], "24/7")
        self.assertFalse(p["is_default_profile"])

    def test_gbpusd_profile_is_forex(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("GBP/USD")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "FOREX")
        self.assertFalse(p["is_default_profile"])

    def test_usdjpy_profile_is_forex(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("USD/JPY")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "FOREX")
        self.assertFalse(p["is_default_profile"])

    def test_usdinr_profile_is_forex(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("USD/INR")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "FOREX")
        self.assertFalse(p["is_default_profile"])

    def test_xagusd_profile_is_metal(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("XAG/USD")
        self.assertTrue(p["ok"])
        self.assertEqual(p["asset_class"], "METAL")
        self.assertFalse(p["is_default_profile"])

    def test_unknown_instrument_returns_default_profile(self):
        from advanced.instrument_profiles import get_instrument_profile
        p = get_instrument_profile("UNKNOWN/INSTRUMENT")
        self.assertTrue(p["ok"])
        self.assertTrue(p["is_default_profile"])

    def test_all_profiles_have_required_keys(self):
        from advanced.instrument_profiles import PROFILES
        required = ["label", "asset_class", "market_type", "decimals",
                    "primary_session", "primary_weights", "description"]
        for sym, profile in PROFILES.items():
            for key in required:
                self.assertIn(key, profile, f"Profile {sym} missing key {key}")

    def test_us30_us500_nas100_profiles_exist(self):
        from advanced.instrument_profiles import PROFILES
        for sym in ["US30", "US500", "NAS100"]:
            self.assertIn(sym, PROFILES, f"{sym} missing from PROFILES")


class TestInstrumentResolution(unittest.TestCase):
    """Phase 16 Req 6 — Instrument identification works."""

    def test_gold_alias_resolves(self):
        from advanced.market import resolve_instrument
        inst = resolve_instrument("GOLD")
        self.assertEqual(inst["td"], "XAU/USD")

    def test_nifty50_alias_resolves(self):
        from advanced.market import resolve_instrument
        inst = resolve_instrument("NIFTY 50")
        self.assertEqual(inst["td"], "NIFTY")

    def test_bitcoin_alias_resolves(self):
        from advanced.market import resolve_instrument
        inst = resolve_instrument("BITCOIN")
        self.assertEqual(inst["td"], "BTC/USD")

    def test_unknown_raises_market_data_error(self):
        from advanced.market import resolve_instrument
        from advanced.errors import MarketDataError
        with self.assertRaises(MarketDataError):
            resolve_instrument("FAKETOKEN")


class TestDataGovernanceLedger(unittest.TestCase):
    """Phase 16 Req 23 — Observability audit log works."""

    def test_record_and_retrieve(self):
        from advanced.data_governance import record_api_call, get_governance_log

        with patch("advanced.data_governance.save_memory"), \
             patch("advanced.data_governance.load_memory", return_value=[]):
            record_api_call(
                provider="yfinance",
                request_type="background_poll",
                instrument="XAU/USD",
                interval="1h",
                user_triggered=False,
                background_triggered=True,
                reason="15s background refresh",
            )

        with patch("advanced.data_governance.load_memory", return_value=[
            {"provider": "yfinance", "request_type": "background_poll",
             "instrument": "XAU/USD", "user_triggered": False,
             "background_triggered": True, "timestamp_utc": "2026-08-13T00:00:00+00:00",
             "epoch": 0}
        ]):
            log = get_governance_log(limit=10)

        self.assertTrue(log["ok"])
        self.assertGreater(log["total_recorded_calls"], 0)

    def test_no_credentials_in_governance_log(self):
        """Governance log entries must never contain API key material."""
        from advanced.data_governance import get_governance_log
        fake_history = [
            {"provider": "yfinance", "request_type": "background_poll",
             "instrument": "XAU/USD", "user_triggered": False,
             "background_triggered": True, "timestamp_utc": "2026-08-13T00:00:00+00:00",
             "epoch": 0}
        ]
        with patch("advanced.data_governance.load_memory", return_value=fake_history):
            result = get_governance_log(limit=10)

        result_str = str(result)
        # Should not contain any string that looks like an API key
        self.assertNotIn("TWELVE_DATA_API_KEY", result_str)
        self.assertNotIn("apikey", result_str.lower().replace("api_call", ""))


class TestNoSecretsExposed(unittest.TestCase):
    """Phase 16 Req 20 — No secrets must appear in code or responses."""

    def test_no_api_key_in_signal_candidates_source(self):
        import inspect
        import advanced.signal_candidates as sc
        source = inspect.getsource(sc)
        self.assertNotIn("TWELVE_DATA_API_KEY", source)
        self.assertNotIn("api_key =", source.lower().replace("api_key_used", ""))

    def test_no_hardcoded_key_in_data_governance_source(self):
        import inspect
        import advanced.data_governance as dg
        source = inspect.getsource(dg)
        self.assertNotIn("TWELVE_DATA_API_KEY", source)


class TestSafetyInvariants(unittest.TestCase):
    """Phase 16 Req 19 — Safety systems unchanged."""

    def test_execution_broker_defaults_to_paper(self):
        from advanced.execution_broker import execution_broker
        self.assertEqual(execution_broker.broker_name, "PAPER_BROKER",
                         "ExecutionBroker must default to PAPER_BROKER")

    def test_kill_switch_module_importable(self):
        from advanced.kill_switch import get_kill_switch_status
        self.assertIsNotNone(get_kill_switch_status)

    def test_circuit_breaker_module_importable(self):
        from advanced.circuit_breaker import get_circuit_breaker_status
        self.assertIsNotNone(get_circuit_breaker_status)

    def test_no_live_mode_activated_by_import(self):
        """Importing any Phase 16 module must not activate LIVE mode."""
        import advanced.data_governance  # noqa
        import advanced.instrument_profiles  # noqa
        from advanced.execution_broker import execution_broker
        self.assertEqual(execution_broker.broker_name, "PAPER_BROKER")


class TestStrategyDiscovery(unittest.TestCase):
    """Phase 16 Req 14 — Existing strategies discoverable."""

    def test_all_strategies_importable(self):
        from strategies.strategy_library import ALL_STRATEGIES
        self.assertGreater(len(ALL_STRATEGIES), 5,
                           "ALL_STRATEGIES should have more than 5 strategies")

    def test_all_strategies_have_name_and_get_signal(self):
        from strategies.strategy_library import ALL_STRATEGIES
        for strat in ALL_STRATEGIES:
            self.assertTrue(hasattr(strat, "name"), f"Strategy missing .name: {strat}")
            self.assertTrue(callable(getattr(strat, "get_signal", None)),
                            f"Strategy {getattr(strat, 'name', '?')} missing .get_signal()")

    def test_registry_loadable(self):
        from advanced.strategy_registry import _load_registry
        registry = _load_registry()
        self.assertIsInstance(registry, list)


class TestIndicatorDiscovery(unittest.TestCase):
    """Phase 16 Req 15 — Existing indicators discoverable."""

    def test_indicators_module_importable(self):
        import advanced.indicators as ind
        self.assertIsNotNone(ind)

    def test_key_indicators_exist(self):
        import advanced.indicators as ind
        for fn in ["rsi_series", "macd_series", "bollinger_bands", "ema", "atr_series"]:
            self.assertTrue(hasattr(ind, fn),
                            f"Indicator function '{fn}' missing from advanced.indicators")


class TestUIStructure(unittest.TestCase):
    """Phase 16 Req 16 — All panel IDs exist in HTML."""

    @classmethod
    def setUpClass(cls):
        html_path = os.path.join(
            os.path.dirname(__file__), "..",
            "dashboard", "templates", "index.html"
        )
        with open(html_path, encoding="utf-8") as f:
            cls.html = f.read()

    def _panel_exists(self, panel_id):
        return f'id="{panel_id}"' in self.html

    def test_pnl_stress_exists(self):
        self.assertTrue(self._panel_exists("pnl-stress"), "pnl-stress panel missing")

    def test_pnl_sig_exists(self):
        self.assertTrue(self._panel_exists("pnl-sig"), "pnl-sig panel missing")

    def test_pnl_port_exists(self):
        self.assertTrue(self._panel_exists("pnl-port"), "pnl-port panel missing")

    def test_pnl_ctrl_exists(self):
        self.assertTrue(self._panel_exists("pnl-ctrl"), "pnl-ctrl panel missing")

    def test_pnl_adv_exists(self):
        self.assertTrue(self._panel_exists("pnl-adv"), "pnl-adv panel missing")

    def test_pnl_brain_exists(self):
        self.assertTrue(self._panel_exists("pnl-brain"), "pnl-brain panel missing")

    def test_all_panels_inside_main(self):
        """All pnl-* panels must be inside the .main div wrapper."""
        import re
        lines = self.html.split("\n")
        main_open = None
        main_close = None
        depth = 0
        for i, line in enumerate(lines, 1):
            if 'class="main"' in line:
                main_open = i
            if main_open and i >= main_open:
                depth += line.count("<div") - line.count("</div")
                if main_open and i > main_open and depth <= 0 and "</div>" in line:
                    main_close = i
                    break

        self.assertIsNotNone(main_open, ".main div not found")
        self.assertIsNotNone(main_close, ".main div never closes")

        for i, line in enumerate(lines, 1):
            if 'id="pnl-' in line:
                m = re.search(r'id="(pnl-\w+)"', line)
                if m:
                    pid = m.group(1)
                    self.assertLess(i, main_close,
                        f"{pid} is outside .main wrapper (line {i} > .main close line {main_close})")


if __name__ == "__main__":
    unittest.main()
