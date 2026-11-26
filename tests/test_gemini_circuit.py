"""The model-level 503 circuit breaker: after repeated free-lane 503s
the whole lane for that model tag is treated as down -- the next call
fails fast instead of grinding its full attempt budget into a lane that
just proved itself down.  The free key rotation is the only lane; there
is nothing to jump to.  Regression for the 2026-11-03 outage: 45
consecutive 503s burned ~14 minutes of retries per page."""
import json
import time
import unittest
from unittest.mock import patch

import gemini_client

MODEL = gemini_client.config.GEMINI_MODEL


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
            patch.object(gemini_client.request_ledger, "begin_attempt",
                         lambda **kw: "aid"),
            patch.object(gemini_client.request_ledger, "settle_attempt",
                         lambda *a, **kw: None),
            patch("gemini_client.time.sleep", lambda s: None),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)
        gemini_client._model_breaker_state.clear()

    def _set_keys(self, keys):
        gemini_client._keys = list(keys)
        gemini_client._sticky_key_idx = 0

    def test_breaker_opens_and_fails_fast(self):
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
        self.assertTrue(gemini_client._model_breaker_open(MODEL))
        state = gemini_client._model_breaker_state[MODEL]
        self.assertGreater(state["open_until"],
                           time.time() + gemini_client._BREAKER_BASE_S - 5)

    def test_open_breaker_fails_fast_before_any_http(self):
        gemini_client._model_breaker_state[MODEL] = {
            "streak": 0, "last_delay": 120.0,
            "open_until": time.time() + 300}
        calls = []
        with patch("gemini_client.requests.post",
                   lambda *a, **kw: calls.append(1) or _fake_resp(200)):
            self._set_keys(["AIstudioFREEKEY01"])
            result, err = gemini_client._try_model(
                MODEL, gemini_client._get_keys(), {"c": 1}, 30)
        self.assertIsNone(result)
        self.assertIn("circuit breaker", (err or "").lower())
        self.assertEqual(len(calls), 0)

    def test_free_success_resets_the_streak(self):
        model = MODEL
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
        model = MODEL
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

    def test_all_keys_cooling_fails_fast_with_provider_exhausted(self):
        self._set_keys(["AIstudioFREEKEY01", "AIstudioFREEKEY02"])
        for k in gemini_client._get_keys():
            gemini_client._mark_cooldown(k, MODEL, 300)
        calls = []
        with patch("gemini_client.requests.post",
                   lambda *a, **kw: calls.append(1) or _fake_resp(200)):
            with self.assertRaises(gemini_client.ProviderExhaustedError) as ctx:
                gemini_client._post({"contents": []})
        self.assertEqual(len(calls), 0)
        self.assertIn("cooling down", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()
