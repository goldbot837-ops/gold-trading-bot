import unittest
from dashboard.app import app
import advanced.gold_brain_db as db

class TestSignalRestorationComponents(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess['ok'] = True
        self.mock_sig = {
            'signal_num': 888,
            'direction': 'BUY',
            'confidence': 89,
            'confidence_score': 89,
            'entry_price': 2750.50,
            'sl': 2742.00,
            'tp1': 2760.00,
            'tp2': 2772.00,
            'tp3': 2785.00,
            'invalidation': 2740.00,
            'confluence_factors': ['Asian Liquidity Sweep', '15M FVG Retest', 'Orderblock Demand'],
            'thesis': 'High probability bullish expansion above liquidity pool.',
            'timestamp': '2026-09-21T10:00:00+05:30'
        }
        db.save_gold_brain_signal(self.mock_sig)

    def test_return_latest_zero_api(self):
        res = self.client.get('/pro/goldbrain/return/latest')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get('ok'))
        sig = data.get('signal')
        self.assertEqual(sig.get('signal_num'), 888)
        self.assertEqual(sig.get('direction'), 'BUY')
        self.assertEqual(sig.get('target_1'), 2760.00)
        self.assertEqual(sig.get('target_2'), 2772.00)
        self.assertEqual(sig.get('target_3'), 2785.00)
        self.assertEqual(sig.get('stop_loss'), 2742.00)
        self.assertEqual(sig.get('invalidation'), 2740.00)
        self.assertEqual(sig.get('confidence_score'), 89)

        # Board checks
        board = data.get('board')
        self.assertIsNotNone(board)
        self.assertEqual(board.get('direction'), 'BUY')
        self.assertIn('2,760.00', str(board.get('target_1')))
        self.assertIn('2,742.00', str(board.get('stop_loss')))

    def test_history_endpoint(self):
        res = self.client.get('/pro/goldbrain/history')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get('ok'))
        self.assertGreaterEqual(len(data.get('signals', [])), 1)

    def test_frontend_template_contains_all_components(self):
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Confidence Board
        self.assertIn('conf-gauge-box', html)
        self.assertIn('conf-gauge-val', html)
        self.assertIn('Confidence Level Board', html)

        # 6 Execution Levels
        self.assertIn('Trade Geometry & Execution Levels', html)
        self.assertIn('Entry Zone', html)
        self.assertIn('Stop Loss', html)
        self.assertIn('Invalidation', html)
        self.assertIn('Target 1 (TP1)', html)
        self.assertIn('Target 2 (TP2)', html)
        self.assertIn('Target 3 (TP3)', html)

        # Confluence and reasons
        self.assertIn('INSTITUTIONAL QUANT MEMO', html)
        self.assertIn('Council Deliberation & Telemetry', html)

        # Recall and History
        self.assertIn('btnRecallHeader', html)
        self.assertIn('btnRecallMain', html)
        self.assertIn('btnTabActiveSig', html)
        self.assertIn('btnTabSigHistory', html)
        self.assertIn('sigCardHistCount', html)
        self.assertIn('tabSigCount', html)

if __name__ == '__main__':
    unittest.main()
