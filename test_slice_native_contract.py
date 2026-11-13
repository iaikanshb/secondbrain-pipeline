import json
import unittest
from pathlib import Path
from unittest.mock import patch
import gemini_client
import slice_assess as sa
import test_slice_native_guard as fixtures
_resp = fixtures._resp
_stop_body = fixtures._stop_body

class SliceBoundary(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.SliceNativeWiringTests();self.fx.setUp();self.addCleanup(self.fx.doCleanups)
    def test_untracked_legacy_receipt_never_blindly_resends(self):
        manifest=json.loads((Path(self.fx.root)/'slice-manifest.json').read_text());digest=manifest['sources'][0]['document_sha256'];page=digest[:12]+'-p0001'
        root=Path(self.fx.root)/'results';root.mkdir();old=root/(page+'.json');old.write_text(json.dumps({'page_id':page,'text':'saved legacy success'}));before=old.read_bytes()
        with patch.object(gemini_client.requests,'post',return_value=_resp(body=_stop_body())) as post:
            self.fx._run()
        self.fx.count.assert_not_called();post.assert_not_called();self.assertEqual(old.read_bytes(),before)
    def test_round_number_cannot_repeat_ambiguous_same_version(self):
        with patch.object(gemini_client.requests,'post',return_value=_resp(status=503)) as post:
            self.fx._run(recovery_round=0);self.fx._run(recovery_round=1)
        self.assertEqual(post.call_count,1,'recovery number bypassed unresolved exact-version claim')
        self.assertEqual(self.fx.count.call_count,1)
    def test_cached_render_cannot_bypass_physical_page_range(self):
        spec=json.loads((Path(self.fx.root)/'slice-manifest.json').read_text())['sources'][0]
        spec['pages']=[2];spec['page_renders']={'2':'hash'}
        with patch.object(sa,'_accepted_render',return_value=b'cached image'):
            with self.assertRaises(ValueError):sa.source_page_image(spec,2)
    def test_same_identity_failure_never_overwrites_first_archive(self):
        first=_stop_body();first['candidates'][0]['finishReason']='MAX_TOKENS'
        second=_stop_body(cand=7);second['candidates'][0]['finishReason']='MAX_TOKENS'
        with patch.object(gemini_client.requests,'post',side_effect=[_resp(body=first),_resp(body=second)]):
            result=self.fx._run();page=result['pages'][0]['page_id'];archive=Path(self.fx.root)/'results'/(page+'.r0.json');before=archive.read_bytes();self.fx._run()
        self.assertEqual(archive.read_bytes(),before,'same identity/status was mistaken for same attempt')

import hashlib
import tempfile
import h1_request as hr

class AdditionalSourceBoundary(unittest.TestCase):
    def test_invalid_pdf_cannot_use_cached_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'fake.pdf';p.write_bytes(b'not a PDF')
            image=b'cached page'
            spec={'file':str(p),'document_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'pages':[1],'page_renders':{'1':hashlib.sha256(image).hexdigest()}}
            with patch.object(sa,'_accepted_render',return_value=image):
                with self.assertRaises(ValueError):sa.source_page_image(spec,1)
    def test_cache_filename_alone_is_not_accounting_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            guard=hr.RequestGuard(tmp,rates={'input_per_1k':1,'output_per_1k':1},entitlement=True,max_attempts=1,token_ceiling=1000,spend_ceiling=10,source_manifest={'source':'fixture'})
            ident='a'*64;(Path(tmp)/'cache'/(ident+'.json')).write_text('{}')
            self.assertFalse(sa._receipt_has_guard_proof(guard,{'result_identity':ident}))
