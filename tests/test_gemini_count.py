"""Offline one-send token-count transport boundary checks."""
import unittest
from unittest.mock import Mock, patch
import gemini_client
class CountTest(unittest.TestCase):
 def test_exact_inputs_header_auth_and_one_send(self):
  r=Mock(status_code=200);r.json.return_value={"totalTokens":123}
  with patch.object(gemini_client.requests,"post",return_value=r) as post:
   result=gemini_client.count_gemini_tokens("prompt",[("image/png","full-image")],"fake-key","gemini-3.8-flash")
   self.assertEqual(result,{"status_code":200,"total_tokens":123});post.assert_called_once()
   a,k=post.call_args;self.assertNotIn("fake-key",a[0]);self.assertFalse(k["allow_redirects"])
   self.assertEqual(k["headers"],{"x-goog-api-key":"fake-key"})
   self.assertEqual(k["json"]["contents"][0]["parts"],[{"text":"prompt"},{"inlineData":{"mimeType":"image/png","data":"full-image"}}])
 def test_no_retry_or_error_body_exposure(self):
  r=Mock(status_code=429)
  with patch.object(gemini_client.requests,"post",return_value=r) as post:
   self.assertEqual(gemini_client.count_gemini_tokens("p",[],"fake","gemini-3.8-flash"),{"status_code":429,"total_tokens":None});post.assert_called_once();r.json.assert_not_called()
 def test_malformed_counts_fail_closed(self):
  for value in (True,-1,0,1.2,"3",None):
   r=Mock(status_code=200);r.json.return_value={"totalTokens":value}
   with patch.object(gemini_client.requests,"post",return_value=r):self.assertIsNone(gemini_client.count_gemini_tokens("p",[],"fake","gemini-3.8-flash")["total_tokens"])
 def test_secret_exception_is_not_returned(self):
  with patch.object(gemini_client.requests,"post",side_effect=gemini_client.requests.ConnectionError("fake-key")) as post:
   result=gemini_client.count_gemini_tokens("p",[],"fake-key","gemini-3.8-flash");self.assertNotIn("fake-key",str(result));post.assert_called_once()
if __name__=="__main__":unittest.main()
