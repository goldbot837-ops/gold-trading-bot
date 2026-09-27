"""
Unit and Integration Tests for Microstructure Quantitative Models.

Tests:
1. Lee & Ready (1991) Trade Direction Inference.
2. Hasbrouck (1991) Net Order Flow & Z-Score.
3. Okunev & White (2003) Autocorrelation Unsmoothing Quadratic Solver.
4. Leung & Li (2015) Ornstein-Uhlenbeck Optimal Mean Reversion.
5. Hilary Till (2002) Commodity Kurtosis Circuit Breaker.
6. GrandUnifiedMicrostructureAlphaStrategy signal contract & R:R.
7. End-to-end integration with Unified Swarm (Run Advanced Analyze pipeline).
"""

import pytest
import numpy as np
import pandas as pd
from strategies.microstructure_quant import (
    lee_ready_direction,
    net_order_flow_zscore,
    okunev_white_unsmooth,
    ornstein_uhlenbeck_parameters,
    check_commodity_circuit_breaker,
)
from strategies.strategy_library import (
    ALL_STRATEGIES,
    STRATEGY_MAP,
    GrandUnifiedMicrostructureAlphaStrategy,
)
from advanced.indicators import compute_microstructure_quant_metrics
from advanced.unified_swarm import generate_unified_proposal


def make_sample_df(n=60, base_price=2000.0, trend=0.5):
    dates = pd.date_range('2026-09-01', periods=n, freq='5min')
    np.random.seed(42)
    noise = np.random.normal(0, 1.0, n)
    closes = base_price + np.arange(n) * trend + noise
    highs = closes + np.random.uniform(0.5, 2.0, n)
    lows = closes - np.random.uniform(0.5, 2.0, n)
    opens = (highs + lows) / 2.0 + np.random.uniform(-0.5, 0.5, n)
    volumes = np.random.uniform(500, 2500, n)
    
    return pd.DataFrame({
        'Open': opens,
        'High': highs,
        'Low': lows,
        'Close': closes,
        'Volume': volumes
    }, index=dates)


class TestLeeReadyDirection:
    def test_quote_test_above_midpoint(self):
        df = pd.DataFrame({
            'High': [10.0, 12.0],
            'Low': [8.0, 10.0],
            'Close': [9.0, 11.5],  # mid is 11.0, close is 11.5 -> +1
            'Volume': [100, 100]
        })
        dirs = lee_ready_direction(df)
        assert dirs.iloc[-1] == 1

    def test_quote_test_below_midpoint(self):
        df = pd.DataFrame({
            'High': [10.0, 12.0],
            'Low': [8.0, 10.0],
            'Close': [9.0, 10.2],  # mid is 11.0, close is 10.2 -> -1
            'Volume': [100, 100]
        })
        dirs = lee_ready_direction(df)
        assert dirs.iloc[-1] == -1

    def test_tick_test_at_midpoint(self):
        df = pd.DataFrame({
            'High': [10.0, 12.0],
            'Low': [8.0, 10.0],
            'Close': [10.0, 11.0],  # mid is 11.0, prev close was 10.0 -> tick test +1
            'Volume': [100, 100]
        })
        dirs = lee_ready_direction(df)
        assert dirs.iloc[-1] == 1


class TestNetOrderFlowZScore:
    def test_order_flow_zscore_computation(self):
        df = make_sample_df(n=70)
        smoothed, zscore = net_order_flow_zscore(df, lag_len=8, window=50)
        assert len(smoothed) == len(df)
        assert len(zscore) == len(df)
        assert not zscore.isna().any()
        # Z-scores should normally lie in a realistic statistical range
        assert -5.0 <= float(zscore.iloc[-1]) <= 5.0


class TestOkunevWhiteUnsmoothing:
    def test_unsmoothing_solver(self):
        df = make_sample_df(n=70)
        res = okunev_white_unsmooth(df, window=24)
        assert 'c1' in res
        assert 'unsmoothed_momentum' in res
        assert 'is_vol_spike' in res
        # c1 must be properly bounded in (-1, 1)
        assert -0.90 <= res['c1'] <= 0.90
        assert isinstance(res['is_vol_spike'], bool)


class TestOrnsteinUhlenbeckBands:
    def test_ou_parameters_and_dead_zone(self):
        df = make_sample_df(n=50)
        res = ornstein_uhlenbeck_parameters(df, lookback=30)
        assert 'theta' in res
        assert 'sigma' in res
        assert 'z_distance' in res
        assert 'in_stop_dead_zone' in res
        assert res['theta'] > 0


class TestHilaryTillCircuitBreaker:
    def test_circuit_breaker_detection(self):
        df = make_sample_df(n=20)
        # Normal bar:
        is_shock, _ = check_commodity_circuit_breaker(df, atr_val=5.0, threshold_mult=3.0)
        assert not is_shock

        # Extreme bar explosion:
        df.iloc[-1, df.columns.get_loc('High')] = df.iloc[-1]['Low'] + 30.0
        is_shock, reason = check_commodity_circuit_breaker(df, atr_val=5.0, threshold_mult=3.0)
        assert is_shock
        assert 'Catastrophic expansion' in reason


class TestGrandUnifiedMicrostructureStrategy:
    def test_strategy_registered(self):
        assert 'GRAND_UNIFIED_MICROSTRUCTURE_ALPHA' in STRATEGY_MAP
        strat = STRATEGY_MAP['GRAND_UNIFIED_MICROSTRUCTURE_ALPHA']
        assert isinstance(strat, GrandUnifiedMicrostructureAlphaStrategy)

    def test_strategy_get_signal_structure(self):
        strat = GrandUnifiedMicrostructureAlphaStrategy()
        df = make_sample_df(n=60)
        sig = strat.get_signal(df_1h=df, df_5m=df)
        assert isinstance(sig, dict)
        assert sig['signal'] in ('LONG', 'SHORT', 'NONE')
        if sig['signal'] in ('LONG', 'SHORT'):
            assert 'entry' in sig
            assert 'sl' in sig
            assert 'tp' in sig
            assert sig['rr'] == 1.75
            assert 'concepts' in sig


class TestUnifiedSwarmEndToEnd:
    def test_indicator_helper_metrics(self):
        df = make_sample_df(n=50)
        metrics = compute_microstructure_quant_metrics(df)
        assert 'order_flow_zscore' in metrics
        assert 'okunev_white_c1' in metrics
        assert 'ou_theta' in metrics

    def test_run_advanced_analyze_includes_council_5(self):
        proposal = generate_unified_proposal(spot=2650.0)
        assert 'war_room' in proposal
        council_names = [c['council'] for c in proposal['war_room']]
        assert any('Microstructure Quant' in name for name in council_names)
        assert 'microstructure_quant' in proposal
