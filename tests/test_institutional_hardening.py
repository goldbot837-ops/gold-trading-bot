import pytest
import json
from unittest.mock import patch, MagicMock
from advanced.unified_swarm import execute_master_unified_pipeline, generate_unified_proposal
from advanced.grok_verifier import verify_and_refine_signal, reset_grok_session_counter

def test_news_blackout_gatekeeper():
    with patch('news_guard.is_news_blackout', return_value=(True, 'US Non-Farm Payrolls')):
        sig = execute_master_unified_pipeline()
        assert sig['bias'] == 'STAND ASIDE'
        assert sig['action'] == 'STAND ASIDE'
        assert sig['is_defensive_stand_aside'] is True
        assert 'Non-Farm Payrolls' in sig['stand_aside_reason']
        assert sig['reward_risk'] == '0:0'
        assert any(c['status'] == 'HALTED' for c in sig['war_room'])

def test_chop_equilibrium_filter():
    with patch('advanced.gold_brain.run_gold_brain') as mock_brain:
        mock_brain.return_value = {
            'atr': 2.20,
            'ict_precision': {
                'htf_levels': {'pdh_swept': False, 'pdl_swept': False},
                'volumetric_obs': {'manipulation_raids': []}
            },
            'consensus': 'BUY'
        }
        with patch('news_guard.is_news_blackout', return_value=(False, '')):
            sig = generate_unified_proposal(4385.00)
            assert sig['bias'] == 'STAND ASIDE'
            assert sig['action'] == 'STAND ASIDE'
            assert sig['is_defensive_stand_aside'] is True
            assert any(c['status'] == 'EQUILIBRIUM' for c in sig['war_room'])

def test_llm_cannot_corrupt_deterministic_geometry():
    reset_grok_session_counter()
    deterministic_draft = {
        'bias': 'BUY',
        'entry_price': 4380.00,
        'stop_loss': 4370.00,
        'target_1': 4395.00,
        'target_2': 4410.00,
        'target_3': 4430.00,
        'thesis': 'Bullish SMC setup',
        'signal_num': 165
    }
    llm_payload = {
        'choices': [{
            'message': {
                'content': json.dumps({
                    'verdict': 'APPROVED',
                    'confluence_score': 95,
                    'grok_critique': 'Solid setup',
                    'entry_price': 99999.0,
                    'stop_loss': 1.0
                })
            }
        }]
    }
    mock_llm_response = MagicMock()
    mock_llm_response.read.return_value = json.dumps(llm_payload).encode('utf-8')
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_llm_response
    mock_cm.__exit__.return_value = None

    with patch('urllib.request.urlopen', return_value=mock_cm):
        with patch.dict('os.environ', {'OPENROUTER_API_KEY': 'fake_test_key'}):
            res = verify_and_refine_signal(deterministic_draft, live_spot=4380.00)
            refined = res['signal']
            assert refined['entry_price'] == 4380.00
            assert refined['stop_loss'] == 4370.00
            assert refined['target_1'] == 4395.00
            assert refined['grok_audit_verdict'] == 'APPROVED'
            assert refined['confidence'] == 95

def test_llm_rejection_downgrades_to_stand_aside():
    reset_grok_session_counter()
    deterministic_draft = {
        'bias': 'BUY',
        'entry_price': 4380.00,
        'stop_loss': 4370.00,
        'target_1': 4395.00,
        'target_2': 4410.00,
        'target_3': 4430.00,
        'thesis': 'Bullish SMC setup',
        'signal_num': 166
    }
    llm_payload = {
        'choices': [{
            'message': {
                'content': json.dumps({
                    'verdict': 'REJECTED',
                    'confluence_score': 25,
                    'grok_critique': 'Massive momentum divergence'
                })
            }
        }]
    }
    mock_llm_response = MagicMock()
    mock_llm_response.read.return_value = json.dumps(llm_payload).encode('utf-8')
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_llm_response
    mock_cm.__exit__.return_value = None

    with patch('urllib.request.urlopen', return_value=mock_cm):
        with patch.dict('os.environ', {'OPENROUTER_API_KEY': 'fake_test_key'}):
            res = verify_and_refine_signal(deterministic_draft, live_spot=4380.00)
            refined = res['signal']
            assert refined['bias'] == 'STAND ASIDE'
            assert refined['action'] == 'STAND ASIDE'
            assert refined['grok_audit_verdict'] == 'REJECTED'
            assert 'Auditor rejected trade' in refined['thesis']

def test_risk_gatekeeper_blocks_when_daily_loss_limit_exceeded():
    from engine.risk_gatekeeper import validate_and_size_order
    with patch('engine.risk_gatekeeper.get_portfolio_state', return_value={'current_equity': 4780.0, 'daily_pnl': -220.0}):
        ok, reason, telemetry = validate_and_size_order({'entry_price': 2860.0, 'stop_loss': 2850.0})
        assert ok is False
        assert "Daily Loss Ceiling Hit" in reason
        assert telemetry["status"] == "BLOCKED_DRAWDOWN"

def test_risk_gatekeeper_dynamic_lot_sizing():
    from engine.risk_gatekeeper import validate_and_size_order
    # With $5000 equity, 0.5% risk = $25 max loss.
    # Entry 2860, SL 2850 -> sl_dist = $10 (1000 pips).
    # 0.01 lot * $10 * 100 = $10.
    # 0.02 lot * $10 * 100 = $20.
    # $25 / 1000 = 0.025 -> rounded to 0.03 or 0.02.
    with patch('engine.risk_gatekeeper.get_portfolio_state', return_value={'current_equity': 5000.0, 'daily_pnl': 0.0}):
        ok, reason, approved = validate_and_size_order({'entry_price': 2860.0, 'stop_loss': 2850.0})
        assert ok is True
        assert 0.01 <= approved['lots'] <= 0.05
        assert approved['risk_dollars'] <= 35.0

