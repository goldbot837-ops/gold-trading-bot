import unittest
import os
import json
from advanced.doctor_agent import (
    get_doctor_system_health,
    diagnose_exception,
    record_doctor_incident,
    get_recent_doctor_incidents
)
from advanced.unified_swarm import FREE_MODELS_CASCADE, execute_master_unified_pipeline, query_openrouter_council
from dashboard.app import app

class TestDoctorAndUnifiedSwarm(unittest.TestCase):
    def setUp(self):
        self.app = app.test_client()
        self.app.testing = True

    def test_doctor_system_health_structure(self):
        health = get_doctor_system_health()
        self.assertIn('overall_status', health)
        self.assertIn('checks', health)
        self.assertIn('timestamp', health)
        self.assertIn('openrouter_ai', health['checks'])
        self.assertIn('database', health['checks'])
        self.assertIn('market_data', health['checks'])
        self.assertIn('telegram_service', health['checks'])
        self.assertIn('prop_risk_guard', health['checks'])

    def test_doctor_incident_recording_and_retrieval(self):
        record_doctor_incident(
            category='TEST_SUBSYSTEM',
            summary='Test mock diagnostic event',
            diagnosis='Automated self-check simulated warning',
            resolution='Verified non-blocking state'
        )
        incidents = get_recent_doctor_incidents(limit=5)
        self.assertIsInstance(incidents, list)
        self.assertTrue(any(i.get('summary') == 'Test mock diagnostic event' for i in incidents))

    def test_doctor_api_endpoints(self):
        res = self.app.get('/api/doctor/status')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get('success'))
        self.assertIn('health', data)

        res_diag = self.app.post('/api/doctor/diagnose', 
                                 data=json.dumps({'source': 'unit_test'}),
                                 content_type='application/json')
        self.assertEqual(res_diag.status_code, 200)
        data_diag = res_diag.get_json()
        self.assertTrue(data_diag.get('success'))

    def test_free_models_cascade_configured(self):
        self.assertIsInstance(FREE_MODELS_CASCADE, list)
        self.assertTrue(len(FREE_MODELS_CASCADE) >= 3)
        self.assertIn('deepseek/deepseek-chat', FREE_MODELS_CASCADE)

if __name__ == '__main__':
    unittest.main()
