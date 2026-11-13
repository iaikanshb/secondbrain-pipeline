"""The model-level 503 circuit breaker: after repeated free-lane 503s the
whole free lane for that model tag is treated as down -- selection jumps
straight to the Vertex sentinel (when configured), one in-flight call stops
retrying the dead lane, and without Vertex configured the call fails fast
instead of grinding its full attempt budget into a lane that just proved
itself down.  Regression for the 2026-11-03 outage: 45 consecutive 503s
burned ~14 minutes of retries per page while a healthy Vertex lane sat
unused behind free-first selection that never re-ordered on 503s."""
import json
import time
import unittest
from unittest.mock import patch

import gemini_client


def _fake_resp(status, text=""):
    import types
    resp = types.SimpleNamespace(status_code=status, text=text)
    if status == 200:
        resp.json = lambda: {"candidates": [{"content": {"parts": [{"text": "ok"}],
                                                    "finishReason": "STOP"}}],
                             "usageMetadata": {"promptTokenCount": 1,
                                               "candidatesTokenCount": 1}}
    else:
        resp.json = lambda: {"error": {"message": text}}
    return resp


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cooldowns = __import__("os").path.join(self.tmp.name, "key_cooldowns.json")
        self.patchers = [
            patch.object(gemini_client, "COOLDOWN_FILE", cooldowns),
            patch.object(gemini_client.request_ledger, "enforce", lambda: None),
            patch.object(gemini_client.request_ledger, "enforce_vertex_budget",
                         lambda **kw: None),
            patch.object(gemini_client.request_ledger, "begin_attempt",
                         lambda **kw: "aid"),
            patch.object(gemini_client.request_ledger, "settle_attempt",
                         lambda *a, **kw: None),
            patch.object(gemini_client.request_ledger, "compute_vertex_cost",
                         lambda *a, **kw: 0.0),
            patch.object(gemini_client, "get_vertex_access_token",
                         lambda timeout=15: "test-token"),
            patch("gemini_client.time.sleep", lambda s: None),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)
        gemini_client._model_breaker_state.clear()

    def _set_keys(self, keys):
        gemini_client._keys = list(keys)
        gemini_client._sticky_key_idx = 0

    def test_breaker_opens_and_fails_fast_without_vertex(self):
        calls = []
        with patch("gemini_client.requests.post",
                   lambda *a, **kw: calls.append(1) or _fake_resp(503, "down")):
            self._set_keys(["AIstudioFREEKEY01"])
            with self.assertRaises(RuntimeError) as ctx:
                gemini_client._post({"contents": []})
        # threshold attempts, then the breaker opens and the call fails
        # fast -- NOT the old full attempt-budget grind
        self.assertEqual(len(calls), gemini_client._BREAKER_THRESHOLD)
        self.assertIn("circuit breaker", str(ctx.exception).lower())
        self.assertTrue(gemini_client._model_breaker_open("gemini-3.8-flash"))
        state = gemini_client._model_breaker_state["gemini-3.8-flash"]
        self.assertGreater(state["open_until"],
                           time.time() + gemini_client._BREAKER_BASE_S - 5)

    def test_breaker_routes_inflight_call_to_vertex(self):
        def fake_post(url, **kwargs):
            if "Authorization" in (kwargs.get("headers") or {}):
                return _fake_resp(200)
            return _fake_resp(503, "overloaded")
        calls = []
        with patch("gemini_client.requests.post",
                   lambda *a, **kw: calls.append(kw) or fake_post(*a, **kw)):
            self._set_keys(["AIstudioFREEKEY01", "vertex:adc"])
            out = gemini_client._post({"contents": []})
        self.assertIsNotNone(out)
        # the dead lane got exactly the threshold attempts, then the SAME
        # call finished on Vertex -- no new call needed
        n_vertex = sum(1 for kw in calls
                       if "Authorization" in (kw.get("headers") or {}))
        self.assertEqual(len(calls) - n_vertex, gemini_client._BREAKER_THRESHOLD)
        self.assertEqual(n_vertex, 1)

    def test_open_breaker_skips_free_keys_from_the_start(self):
        gemini_client._model_breaker_state["gemini-3.8-flash"] = {
            "streak": 0, "last_delay": 120.0,
            "open_until": time.time() + 300}
        calls = []
        with patch("gemini_client.requests.post",
                   lambda *a, **kw: calls.append(kw.get("Authorization"))
                   or _fake_resp(200)):
            self._set_keys(["AIstudioFREEKEY01", "vertex:adc"])
            out = gemini_client._post({"contents": []})
        self.assertIsNotNone(out)
        self.assertEqual(len(calls), 1)  # one Vertex call, zero free attempts

    def test_open_breaker_without_vertex_fails_fast_before_any_http(self):
        gemini_client._model_breaker_state["gemini-3.8-flash"] = {
            "streak": 0, "last_delay": 120.0,
            "open_until": time.time() + 300}
        calls = []
        with patch("gemini_client.requests.post",
                   lambda *a, **kw: calls.append(1) or _fake_resp(200)):
            self._set_keys(["AIstudioFREEKEY01"])
            result, err = gemini_client._try_model(
                "gemini-3.8-flash", gemini_client._get_keys(), {"c": 1}, 30)
        self.assertIsNone(result)
        self.assertIn("circuit breaker", (err or "").lower())
        self.assertEqual(len(calls), 0)

    def test_free_success_resets_the_streak(self):
        model = "gemini-3.8-flash"
        for _ in range(gemini_client._BREAKER_THRESHOLD - 1):
            gemini_client._note_free_503(model)
        self.assertFalse(gemini_client._model_breaker_open(model))
        gemini_client._clear_free_503(model)  # a free-lane 200 landed
        for _ in range(gemini_client._BREAKER_THRESHOLD - 1):
            gemini_client._note_free_503(model)
        self.assertFalse(gemini_client._model_breaker_open(model))
        gemini_client._note_free_503(model)  # 4th consecutive: opens
        self.assertTrue(gemini_client._model_breaker_open(model))

    def test_reopens_double_the_delay_up_to_the_cap(self):
        model = "gemini-3.8-flash"
        seen = []
        for _round in range(6):
            for _ in range(gemini_client._BREAKER_THRESHOLD):
                gemini_client._note_free_503(model)
            state = gemini_client._model_breaker_state[model]
            seen.append(state["open_until"] - time.time())
            # force-expire so the next round is a half-open re-open
            state["open_until"] = time.time() - 1
        self.assertEqual(round(seen[0]), gemini_client._BREAKER_BASE_S)
        self.assertEqual(round(seen[1]), gemini_client._BREAKER_BASE_S * 2)
        self.assertEqual(round(seen[2]), gemini_client._BREAKER_BASE_S * 4)
        self.assertEqual(round(seen[-1]), gemini_client._BREAKER_CAP_S)


if __name__ == "__main__":
    unittest.main()
