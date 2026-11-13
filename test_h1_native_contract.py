import tempfile
import unittest
from unittest.mock import patch
import config
import gemini_client as gc
import h1_request as hr
from test_h1_native_guard import _resp, _stop_body, _usage

class NativeGuardBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.guard=hr.RequestGuard(self.tmp.name,rates={'input_per_1k':0.5,'output_per_1k':1.5},entitlement=True,max_attempts=2,token_ceiling=10000,spend_ceiling=100,source_manifest={'source':'fixture'})
        self.guard.bind_input_bound('task',100)
    def call(self):
        return self.guard.gemini_request('prompt','task',['SENTINEL'], 'gemini-flash-latest',max_tokens=20,images_b64=['QUJD'],transport='native')
    def test_shared_endpoint_change_after_reservation_is_denied(self):
        original_save=self.guard._save;changed=False
        def save(state):
            nonlocal changed
            original_save(state)
            if not changed and any(t.get('attempts') for t in state['tasks'].values()):
                config.GEMINI_URL='https://wrong.invalid/{model}:generateContent?key={key}';changed=True
        with patch.object(config,'GEMINI_URL',config.GEMINI_URL), patch.object(self.guard,'_save',side_effect=save), patch.object(gc.requests,'post',return_value=_resp(body=_stop_body())) as post:
            self.call()
        post.assert_not_called()
    def test_known_truncation_is_charged_failed_and_allows_bounded_next_attempt(self):
        truncated=_stop_body();truncated['candidates'][0]['finishReason']='MAX_TOKENS'
        with patch.object(gc.requests,'post',side_effect=[_resp(body=truncated),_resp(body=_stop_body())]) as post:
            first=self.call();self.assertFalse(first.get('ambiguous',False))
            second=self.call();self.assertEqual(second['text'],'hello')
        self.assertEqual(post.call_count,2)
    def test_charged_quota_overage_closes_guard(self):
        charged=_stop_body(usage=_usage(cand=30));charged['error']={'status':'RESOURCE_EXHAUSTED'}
        with patch.object(gc.requests,'post',return_value=_resp(status=429,body=charged)):
            with self.assertRaises(hr.GuardDenied):self.call()
        self.assertTrue(self.guard._load()['overage_latch'])

    def test_inconsistent_usage_cannot_hide_known_input_overage(self):
        partial = _stop_body(usage={'promptTokenCount': 120,
                                    'candidatesTokenCount': 1,
                                    'totalTokenCount': 1})
        with patch.object(gc.requests, 'post', return_value=_resp(body=partial)):
            with self.assertRaises(hr.GuardDenied):
                self.call()
        self.assertTrue(self.guard._load()['overage_latch'])
