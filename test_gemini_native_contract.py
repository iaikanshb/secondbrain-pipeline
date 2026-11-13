import json
import traceback
import unittest
from unittest.mock import patch
import requests
import gemini_client as gc

KEY='SENTINEL-PRIVATE-KEY'

def body():
    return {'candidates':[{'content':{'role':'model','parts':[{'text':'answer'}]},'finishReason':'STOP'}],
            'usageMetadata':{'promptTokenCount':10,'candidatesTokenCount':2,'totalTokenCount':12}}

def call(value, status=200):
    response=unittest.mock.Mock(status_code=status,headers={})
    response.json.return_value=value
    with patch.object(gc.requests,'post',return_value=response):
        return gc.native_chat_detailed(model='gemini-flash-latest',api_key=KEY,prompt='p',max_tokens=20,images=[],pre_send=lambda *a:None)

class NativeContract(unittest.TestCase):
    def test_documented_candidate_content_is_parsed(self):
        result=call(body())
        self.assertTrue(result['ok']);self.assertEqual(result['text'],'answer')

    def test_flat_candidate_parts_are_not_a_valid_response(self):
        value=body();candidate=value['candidates'][0];candidate['parts']=candidate.pop('content')['parts']
        self.assertFalse(call(value)['ok'])

    def test_full_traceback_never_contains_credential_url(self):
        with patch.object(gc.requests,'post',side_effect=requests.RequestException('https://example.invalid/?key='+KEY)):
            try:gc.native_chat_detailed(model='gemini-flash-latest',api_key=KEY,prompt='p',max_tokens=20,images=[],pre_send=lambda *a:None)
            except requests.RequestException:
                self.assertNotIn(KEY,traceback.format_exc())
            else:self.fail('network error not raised')

    def test_missing_prompt_usage_is_not_success(self):
        value=body();value['usageMetadata'].pop('promptTokenCount');value['usageMetadata']['totalTokenCount']=2
        self.assertFalse(call(value)['ok'])

    def test_unrequested_tool_usage_is_ambiguous_not_success(self):
        value=body();value['usageMetadata']['toolUsePromptTokenCount']=1;value['usageMetadata']['totalTokenCount']=13
        self.assertFalse(call(value)['ok'])


    def test_only_verified_empty_quota_response_is_free(self):
        error = {"error": {"status": "RESOURCE_EXHAUSTED"}}
        self.assertTrue(call(error, 429)["no_generation_verified"])
        generated = body();generated.update(error)
        self.assertFalse(call(generated, 429)["no_generation_verified"])
        charged = dict(error, usageMetadata={"totalTokenCount": 1})
        self.assertFalse(call(charged, 429)["no_generation_verified"])

    def test_extra_unrequested_candidates_are_not_success(self):
        value = body();value["candidates"] *= 2
        self.assertFalse(call(value)["ok"])
