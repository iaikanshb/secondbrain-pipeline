"""Independent offline acceptance probes; all credentials and transport are fake."""
import json, os, tempfile, unittest
from pathlib import Path
from h1_request import RequestGuard, GuardError, ReconcileRequired

ZERO={"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}
def good():
 return {"ok":True,"status_code":200,"json":{"choices":[{"message":{"content":"notes"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}},"text":"notes"}
def bad(status=429, **extra):
 d={"ok":False,"status_code":status,"json":{"error":{"message":"quota"}},"text":None}; d.update(extra); return d
class Transport:
 DEFAULT_MODEL="fake-model"; DEFAULT_URL=RequestGuard.GEMINI_OPENAI_URL
 def __init__(self, replies, tamper=None): self.replies=list(replies);self.sends=[];self.tamper=tamper
 def chat_detailed(self,prompt,**kw):
  content=[{"type":"text","text":prompt}]+[{"type":"image_url","image_url":{"url":f"data:{m};base64,{b}"}} for m,b in kw.get("images",[])]
  p={"model":kw["model"],"max_tokens":kw["max_tokens"],"temperature":0.1,"messages":[{"role":"user","content":content}]}
  if kw.get("reasoning_effort") is not None:p["reasoning_effort"]=kw["reasoning_effort"]
  if self.tamper:self.tamper(p)
  kw["pre_send"](p,kw["url"]);self.sends.append(p)
  return self.replies.pop(0)
class Probes(unittest.TestCase):
 def setUp(self): self.tmp=tempfile.TemporaryDirectory();self.t=1000000.;self.c=Transport([good(),good()])
 def tearDown(self):self.tmp.cleanup()
 def guard(self):return RequestGuard(self.tmp.name,{"input_per_1k":1,"output_per_1k":1},True,2,10000,100,{"trusted":"manifest"},client=self.c,clock=lambda:self.t)
 def runreq(self,g,**extra):return g.gemini_request("prompt","task",["fake-a","fake-b"],"fake-model",max_tokens=100,**extra)
 def setupguard(self):g=self.guard();g.bind_input_bound("task",100);return g
 def state(self):return json.loads(Path(self.tmp.name,"state.json").read_text())
 def write(self,s):Path(self.tmp.name,"state.json").write_text(json.dumps(s))
 def test_positive_usage_429_is_ambiguous(self):
  self.c=Transport([bad(json={"error":{"message":"quota"},"usage":{"prompt_tokens":1,"completion_tokens":0,"total_tokens":1}}),good()]);g=self.setupguard();r=self.runreq(g)
  self.assertTrue(r.get("ambiguous"));self.assertEqual(len(self.c.sends),1)
  with self.assertRaises(ReconcileRequired):self.runreq(g)
 def test_content_on_429_is_ambiguous(self):
  self.c=Transport([bad(json=good()["json"],text="notes"),good()]);r=self.runreq(self.setupguard());self.assertTrue(r.get("ambiguous"));self.assertEqual(len(self.c.sends),1)
 def test_unknown_429_body_is_ambiguous(self):
  self.c=Transport([bad(json=None),good()]);r=self.runreq(self.setupguard());self.assertTrue(r.get("ambiguous"));self.assertEqual(len(self.c.sends),1)
 def test_malformed_usage_401_is_ambiguous(self):
  self.c=Transport([bad(401,json={"error":{"message":"auth"},"usage":{"prompt_tokens":True}}),good()]);r=self.runreq(self.setupguard());self.assertTrue(r.get("ambiguous"));self.assertEqual(len(self.c.sends),1)
 def test_missing_completed_cache_never_resends(self):
  g=self.setupguard();r=self.runreq(g);Path(g._cache_path(r["identity"])).unlink()
  with self.assertRaises(GuardError):self.runreq(self.guard())
  self.assertEqual(len(self.c.sends),1)
 def test_malformed_cycle_denies(self):
  g=self.setupguard();self.c=Transport([bad(),bad()]);g.client=self.c;self.runreq(g);s=self.state();s["tasks"]["task"]["cycle"]["retry_at"]=float("nan");self.write(s)
  with self.assertRaises(GuardError):self.runreq(self.guard())
 def test_extra_generation_option_denied_before_send(self):
  self.c=Transport([good()],lambda p:p.update(n=20));r=self.runreq(self.setupguard());self.assertTrue(r.get("ambiguous"));self.assertEqual(len(self.c.sends),0)
 def test_cache_recovers_ambiguous_once(self):
  g=self.setupguard();r=self.runreq(g);s=self.state();a=s["tasks"]["task"]["attempts"][0];a["state"]="sent_ambiguous";a["usage"]=None;s["totals"]={"tokens":a["reserved_tokens"],"spend":a["reserved_cost"]};self.write(s)
  self.assertTrue(self.runreq(self.guard())["replayed"]);self.assertEqual(len(self.c.sends),1);self.assertEqual(self.state()["totals"]["tokens"],15)
 def test_changed_reasoning_binds_payload(self):
  g=self.setupguard();self.assertEqual(self.runreq(g,reasoning_effort="low")["text"],"notes");self.assertEqual(self.c.sends[0]["reasoning_effort"],"low")
 def test_key_cardinality_survives_reservation_reload(self):
  self.c=Transport([bad(),bad()]);g=self.setupguard();self.assertTrue(self.runreq(g)["deferred"])
  self.assertEqual(self.state()["tasks"]["task"]["cycle"]["key_count"],2)
  reopened=self.guard()
  with self.assertRaises(GuardError):reopened.gemini_request("prompt","task",["fake-a","fake-b","fake-c"],"fake-model",max_tokens=100)
  self.assertEqual(len(self.c.sends),2)
 def test_provider_delay_persisted_before_next_key(self):
  self.c=Transport([bad(retry_after=1800)])
  g=self.setupguard();r=self.runreq(g)
  self.assertTrue(r["ambiguous"])
  self.assertGreaterEqual(self.state()["tasks"]["task"]["cycle"]["provider_retry_at"],self.t+1800)
 def test_duplicate_keys_only_tried_once(self):
  self.c=Transport([bad(),bad()]);g=self.setupguard()
  r=g.gemini_request("prompt","task",["fake-a","fake-a"],"fake-model",max_tokens=100)
  self.assertTrue(r["deferred"]);self.assertEqual(len(self.c.sends),1)
 def test_invalid_output_cap_denies(self):
  g=self.setupguard()
  for value in (True, -1, 1.5):
   with self.assertRaises(GuardError):g.gemini_request("p","task",["fake-a"],"fake-model",max_tokens=value)
  self.assertEqual(len(self.c.sends),0)
 def test_concurrent_tasks_cannot_overspend(self):
  import concurrent.futures
  g=self.setupguard()
  # Each reservation needs 200; only one fits while transport remains pending.
  import threading
  entered=threading.Event();release=threading.Event();original=self.c.chat_detailed
  def blocked(*a,**kw):entered.set();release.wait(2);return original(*a,**kw)
  self.c.chat_detailed=blocked
  # Use an isolated tight policy; no in-place policy edits.
  with tempfile.TemporaryDirectory() as d:
   g=RequestGuard(d,{"input_per_1k":1,"output_per_1k":1},True,2,200,100,{"trusted":"manifest"},client=self.c,clock=lambda:self.t)
   g.bind_input_bound("a",100);g.bind_input_bound("b",100)
   with concurrent.futures.ThreadPoolExecutor(2) as pool:
    f=pool.submit(g.gemini_request,"p","a",["fake-a"],"fake-model",max_tokens=100)
    self.assertTrue(entered.wait(1))
    with self.assertRaises(GuardError):g.gemini_request("p","b",["fake-a"],"fake-model",max_tokens=100)
    release.set();self.assertEqual(f.result()["text"],"notes")
   self.assertEqual(len(self.c.sends),1)
class ActualTransportProbes(unittest.TestCase):
 def test_actual_payload_reasoning_and_no_retry(self):
  from unittest.mock import patch
  import zai_client
  class Resp:
   status_code=429;ok=False;headers={"Retry-After":"600"}
   def json(self):return {"error":{"message":"quota","details":[{"retryDelay":"1800s"}]}}
  with patch.object(zai_client.requests,"post",return_value=Resp()) as post:
   d=zai_client.chat_detailed("prompt",api_key="fake-gemini",model="fake-model",url=RequestGuard.GEMINI_OPENAI_URL,reasoning_effort="low",max_tokens=100,allow_redirects=False)
   post.assert_called_once();a,k=post.call_args
   self.assertEqual(a[0],RequestGuard.GEMINI_OPENAI_URL);self.assertEqual(k["headers"]["Authorization"],"Bearer fake-gemini");self.assertEqual(k["json"]["reasoning_effort"],"low");self.assertFalse(k["allow_redirects"]);self.assertGreaterEqual(d["retry_after"],1800)
 def test_http_date_delay(self):
  from unittest.mock import patch
  from email.utils import formatdate
  import time, zai_client
  class Resp:
   status_code=429;ok=False;headers={"Retry-After":formatdate(time.time()+1200,usegmt=True)}
   def json(self):return {"error":{"message":"quota"}}
  with patch.object(zai_client.requests,"post",return_value=Resp()):
   d=zai_client.chat_detailed("prompt",api_key="fake-gemini")
   self.assertGreater(d["retry_after"],1190)
if __name__=="__main__":unittest.main(verbosity=2)
