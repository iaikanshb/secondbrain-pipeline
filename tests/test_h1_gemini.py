"""RequestGuard.gemini_request: key rotation, deferral, boundaries, and client/guard quiz-recovery integration."""
from __future__ import annotations

import base64

import json

import os

import tempfile

import unittest

import h1_request

from h1_request import GuardError, RequestGuard

import json, os, tempfile, unittest

from pathlib import Path

from h1_request import RequestGuard, GuardError, ReconcileRequired

import json

import tempfile

import unittest

from pathlib import Path

from unittest.mock import patch

import zai_client

from h1_request import RequestGuard, ReconcileRequired, GuardDenied


# ---- merged from test_h1_gemini.py ----
RATES = {"input_per_1k": 0.5, "output_per_1k": 2.0}


TASK = "gemini-notes"


GEMINI_URL = RequestGuard.GEMINI_OPENAI_URL


KEYS = ["fake-key-A", "fake-key-B", "fake-key-C"]


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def _body(text="notes ok", pt=100, ct=20):
    return {"choices": [{"message": {"content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct,
                      "total_tokens": pt + ct}}


class FakeGeminiClient:
    """Queue of scripted responses, one per send. Each item: dict with
    optional status_code/retry_after/ok/json/text, or callable(payload, key).

    The payload model is set from the explicit model arg (like the real
    client); tamper hooks can mutate it before pre_send to test divergence.
    """

    DEFAULT_MODEL = "unused"
    DEFAULT_URL = GEMINI_URL

    def __init__(self, responses, tamper=None, clock=None,
                 reasoning_effort=None):
        self.reasoning_effort = reasoning_effort
        self.responses = list(responses)
        self.tamper = tamper
        self.sends: list[dict] = []
        self.clock = clock or FakeClock()

    def chat_detailed(self, prompt, timeout=120, max_tokens=4096,
                      pre_send=None, images=None, image_b64=None,
                      mime_type="image/png", url=None, api_key=None,
                      model=None, allow_redirects=True,
                      reasoning_effort=None):
        r = self.responses.pop(0)
        payload = {"model": model,
                   "messages": [{"role": "user", "content":
                                 [{"type": "text", "text": prompt}]
                                 + [{"type": "image_url",
                                     "image_url":
                                     {"url": f"data:{m};base64,{b}"}}
                                    for m, b in (images or [])]}],
                   "temperature": 0.1, "max_tokens": max_tokens,
                   **({"reasoning_effort": self.reasoning_effort}
                      if self.reasoning_effort else {})}
        if self.tamper is not None:
            self.tamper(payload)
        if pre_send is not None:
            pre_send(payload, url or GEMINI_URL)
        self.sends.append({"model": model, "url": url, "api_key": api_key,
                           "max_tokens": max_tokens, "images": images})
        out = dict(r) if isinstance(r, dict) else r(self.clock())
        out.setdefault("status_code", 200)
        out.setdefault("ok", out["status_code"] == 200)
        out.setdefault("json", _body())
        if "text" not in out and isinstance(out["json"], dict) and \
                "choices" in out["json"]:
            out["text"] = out["json"]["choices"][0]["message"]["content"]
        out.setdefault("text", None)
        out.setdefault("retry_after", None)
        return out


def _429(retry_after=None):
    return {"status_code": 429, "ok": False, "retry_after": retry_after,
            "json": {"error": {"message": "quota"}}, "text": None}


def _401():
    return {"status_code": 401, "ok": False,
            "json": {"error": {"message": "bad key"}}, "text": None}


class GeminiGuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="h1gemini-test-")
        self.old_key = os.environ.get("ZAI_API_KEY")
        os.environ["ZAI_API_KEY"] = "fake-zai-key-not-a-gemini-key"
        self.clock = FakeClock()
        self.img = base64.b64encode(b"\x89PNG-fake-gemini-001").decode()

    def tearDown(self):
        if self.old_key is None:
            os.environ.pop("ZAI_API_KEY", None)
        else:
            os.environ["ZAI_API_KEY"] = self.old_key

    def guard(self, client):
        return RequestGuard(state_dir=self.dir, rates=RATES,
                            entitlement=True, max_attempts=2,
                            token_ceiling=100000, spend_ceiling=1000.0,
                            source_manifest={"manifest": "trusted-sha"},
                            client=client, clock=self.clock)

    def bind(self, g, task=TASK):
        g.bind_input_bound(task, 5000)

    def run_gemini(self, g, prompt="summarize notes page"):
        return g.gemini_request(prompt, TASK, KEYS, "gemini-2.5-flash",
                                [self.img], 4096, None)

    # ---------- rotation ----------
    def test_key429_rotates_to_next_success(self):
        client = FakeGeminiClient([_429(), {}])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertFalse(r.get("deferred"))
        self.assertEqual(r["text"], "notes ok")
        self.assertEqual(len(client.sends), 2)
        self.assertEqual(client.sends[0]["api_key"], KEYS[0])
        self.assertEqual(client.sends[1]["api_key"], KEYS[1])
        # quota attempt settled zero liability
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["totals"]["tokens"], 120)

    def test_all_429_returns_600s_deferred(self):
        client = FakeGeminiClient([_429(), _429(), _429()])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["deferred"])
        self.assertGreaterEqual(r["retry_at"], self.clock.t + 600)
        self.assertEqual(len(client.sends), 3)

    def test_longer_provider_delay_honored(self):
        client = FakeGeminiClient([_429(retry_after=1800), _429(),
                                   _429(retry_after=900)])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertGreaterEqual(r["retry_at"], self.clock.t + 1800)

    def test_cooldown_durable_no_send_before_deadline(self):
        client = FakeGeminiClient([_429(), _429(), _429(), {}])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["deferred"])
        # reopen with a brand-new guard BEFORE retry_at: deferred, 0 sends
        g2 = self.guard(client)
        r2 = self.run_gemini(g2)
        self.assertTrue(r2["deferred"])
        self.assertEqual(r2["retry_at"], r["retry_at"])
        self.assertEqual(len(client.sends), 3)
        # after the deadline: fresh cycle allowed
        self.clock.advance(601)
        r3 = self.run_gemini(g2)
        self.assertFalse(r3.get("deferred"))
        self.assertEqual(len(client.sends), 4)  # one cycle, one key

    # ---------- auth failure ----------
    def test_all_401_auth_failure_no_quota_wait(self):
        client = FakeGeminiClient([_401(), _401(), _401()])
        g = self.guard(client)
        self.bind(g)
        with self.assertRaises(GuardError):
            self.run_gemini(g)
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertIsNone(st["tasks"][TASK]["cycle"]["retry_at"])

    # ---------- ambiguous: liability retained, no auto retry ----------
    def test_5xx_ambiguous_blocks_retry(self):
        client = FakeGeminiClient([{"status_code": 500, "ok": False,
                                    "json": None, "text": None}])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["ambiguous"])
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["totals"]["tokens"], 5000 + 4096)  # liability
        # next call must NOT auto-retry
        with self.assertRaises(h1_request.ReconcileRequired):
            self.run_gemini(g)
        self.assertEqual(len(client.sends), 1)

    # ---------- replay / cap / identity binding ----------
    def test_success_replays_zero_send(self):
        client = FakeGeminiClient([{}, {}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        r2 = self.run_gemini(g)
        self.assertTrue(r2["replayed"])
        self.assertEqual(len(client.sends), 1)

    def test_generated_cap_counts_across_restarts(self):
        # two failed-unknown (ambiguous) attempts consume the cap; the
        # zero-send replay of a cached success is not a new attempt
        client = FakeGeminiClient([{"status_code": 500, "ok": False,
                                    "json": None, "text": None},
                                   {"status_code": 500, "ok": False,
                                    "json": None, "text": None}])
        g = self.guard(client)
        self.bind(g)
        ident = h1_request.identity(
            "summarize notes page", [self.img], "gemini-2.5-flash",
            GEMINI_URL, 4096, 0.1, {"manifest": "trusted-sha"}, None)
        self.assertTrue(self.run_gemini(g)["ambiguous"])
        g.reconcile(TASK, ident, None)
        self.assertTrue(self.run_gemini(g)["ambiguous"])  # attempt 2 allowed
        g.reconcile(TASK, ident, None)
        g3 = self.guard(client)
        with self.assertRaises(h1_request.GuardDenied):
            self.run_gemini(g3)  # cap 2 reached

    def test_reasoning_effort_binds_identity_and_payload(self):
        client = FakeGeminiClient([{}, {}], reasoning_effort="high")
        g = self.guard(client)
        self.bind(g)
        r = g.gemini_request("p", TASK, KEYS, "gemini-2.5-flash",
                             [self.img], 4096, "high")
        self.assertEqual(r["text"], "notes ok")
        self.assertEqual(client.sends[0]["model"], "gemini-2.5-flash")
        # different reasoning_effort -> different identity -> cache miss
        r2 = g.gemini_request("p", TASK, KEYS, "gemini-2.5-flash",
                              [self.img], 4096, "low")
        self.assertFalse(r2["replayed"])

    def test_tampered_payload_denied_before_send(self):
        client = FakeGeminiClient([{}],
                                  tamper=lambda p: p.update(
                                      max_tokens=999999))
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["ambiguous"])
        self.assertEqual(len(client.sends), 0)

    def test_explicit_model_reaches_transport(self):
        client = FakeGeminiClient([{}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        self.assertEqual(client.sends[0]["url"], GEMINI_URL)

    # ---------- credential hygiene ----------
    def test_no_key_material_in_state_cache_or_errors(self):
        client = FakeGeminiClient([_429(), {}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        blob = b""
        for root, _, files in os.walk(self.dir):
            for fn in files:
                with open(os.path.join(root, fn), "rb") as f:
                    blob += f.read()
        for k in KEYS:
            self.assertNotIn(k.encode(), blob)
            self.assertNotIn(k.encode(), str(
                h1_request.identity("p", [], "m", "u", 1, 0.1, {})).encode())

    def test_key_slots_not_values_persisted(self):
        client = FakeGeminiClient([_429(), {}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        with open(os.path.join(self.dir, "state.json")) as f:
            raw = f.read()
        self.assertIn('"key_slot": 0', raw)



# ---- merged from test_h1_gemini_boundaries.py ----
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



# ---- merged from test_h1_quiz_recovery.py ----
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
