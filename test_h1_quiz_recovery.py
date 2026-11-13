"""Actual client/guard integration, fake HTTP and temporary state only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zai_client
from h1_request import RequestGuard, ReconcileRequired, GuardDenied

class Response:
    status_code = 200
    ok = True
    headers = {}
    def json(self):
        return {'choices': [{'message': {'content': 'notes'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 5939, 'completion_tokens': 10, 'total_tokens': 5949}}

class QuizRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / 'state.json'
    def guard(self):
        g = RequestGuard(self.temp.name, {'input_per_1k': .00075, 'output_per_1k': .00375},
                         True, 1, 20480, .05, {'document': 'trusted-fake'})
        g.bind_input_bound('quiz', 12288)
        return g
    def call(self, g):
        return g.gemini_request('prompt', 'quiz', ['fake-secret'], 'gemini-3.8-flash',
                                [], 8192, 'low', timeout=(15, 300))
    def test_real_client_sees_guard_intent_before_one_http_send(self):
        g = self.guard()
        def send(*args, **kwargs):
            ledger = json.loads(self.state.read_text())
            self.assertEqual(ledger['tasks']['quiz']['attempts'][0]['state'], 'sent_ambiguous')
            self.assertEqual(kwargs['timeout'], (15, 300))
            self.assertFalse(kwargs['allow_redirects'])
            return Response()
        with patch.object(zai_client.requests, 'post', side_effect=send) as post:
            self.assertEqual(self.call(g)['text'], 'notes')
            self.assertEqual(post.call_count, 1)
    def test_real_read_timeout_keeps_full_liability_and_denies_restart(self):
        g = self.guard()
        with patch.object(zai_client.requests, 'post',
                          side_effect=zai_client.requests.ReadTimeout('fake-secret')) as post:
            result = self.call(g)
            self.assertTrue(result['ambiguous'])
            self.assertNotIn('fake-secret', result['error'])
            st = json.loads(self.state.read_text())
            self.assertEqual(st['totals']['tokens'], 20480)
            self.assertAlmostEqual(st['totals']['spend'], .039936)
            before = self.state.read_bytes()
            with self.assertRaises(ReconcileRequired):
                self.call(self.guard())
            self.assertEqual(post.call_count, 1)
            self.assertEqual(self.state.read_bytes(), before)
    def test_success_reopens_and_replays_without_another_send(self):
        with patch.object(zai_client.requests, 'post', return_value=Response()) as post:
            self.call(self.guard())
            self.assertTrue(self.call(self.guard())['replayed'])
            self.assertEqual(post.call_count, 1)
    def test_reconcile_unknown_retains_liability_and_cannot_reset_cap(self):
        g = self.guard()
        with patch.object(zai_client.requests, 'post',
                          side_effect=zai_client.requests.ReadTimeout('unavailable')) as post:
            result = self.call(g)
            g.reconcile('quiz', result['identity'], None)
            with self.assertRaises(GuardDenied):
                self.call(self.guard())
            self.assertEqual(post.call_count, 1)
            self.assertEqual(json.loads(self.state.read_text())['totals']['tokens'], 20480)

if __name__ == '__main__':
    unittest.main()
