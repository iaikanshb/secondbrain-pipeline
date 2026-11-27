"""Offline tests for the 2-model overhaul: header auth, smart free-first RPM wait,
paid credit key hard lock + daily/monthly caps, opencode_client, gemini_batch,
and link_enrichment Sources preservation."""
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import gemini_batch
import gemini_client
import link_enrichment
import opencode_client
import request_ledger


def _resp(status=200, body=None, text="", headers=None):
    obj = types.SimpleNamespace(
        status_code=status,
        ok=(200 <= status < 300),
        text=text or (json.dumps(body) if isinstance(body, dict) else ""),
        headers=headers or {},
    )
    obj.json = lambda: body if body is not None else {}
    return obj


class OverhaulProvidersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = str(Path(self.tmp.name) / "ledger.jsonl")
        self.cooldowns = str(Path(self.tmp.name) / "cooldowns.json")
        self.policy = str(Path(self.tmp.name) / "budget.json")
        Path(self.policy).write_text(json.dumps({
            "window_seconds": 3600, "max_failed": 250, "max_held": 15,
            "max_attempts": 1500, "paid_enabled": False,
            "paid_not_before": "2026-12-01",
            "max_paid_usd_day": 1.0, "max_paid_usd_month": 8.5,
        }))
        for p in (
            patch.object(request_ledger, "LEDGER_PATH", self.ledger),
            patch.object(request_ledger, "BUDGET_POLICY_PATH", self.policy),
            patch.object(gemini_client, "COOLDOWN_FILE", self.cooldowns),
            patch.object(config, "AI_FREE_MIN_GAP_S", 0.0),
        ):
            p.start()
            self.addCleanup(p.stop)
        gemini_client._model_breaker_state.clear()

    def test_header_auth_and_no_raw_key_in_url_or_ledger(self):
        secret = "AQ.SUPER_SECRET_FREE_KEY_XYZ987"
        seen = {}
        ok_body = {
            "candidates": [{"content": {"parts": [{"text": "hello"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
        }
        def fake_post(url, headers=None, **kw):
            seen["url"] = url
            seen["headers"] = headers or {}
            return _resp(200, ok_body)

        with patch.object(gemini_client, "_get_keys", return_value=[secret]):
            with patch.object(gemini_client.requests, "post", side_effect=fake_post):
                out = gemini_client.native_text_call("hi", thinking_level="LOW", json_mode=True)
        self.assertEqual(out, "hello")
        self.assertNotIn(secret, seen["url"])
        self.assertNotIn("key=", seen["url"])
        self.assertEqual(seen["headers"].get("x-goog-api-key"), secret)
        raw_ledger = Path(self.ledger).read_text()
        self.assertNotIn(secret, raw_ledger)
        self.assertNotIn(secret[:10], raw_ledger)

    def test_smart_rpm_wait_retries_free_and_never_touches_paid(self):
        free_key = "FREE_KEY_1"
        paid_key = "PAID_KEY_SECRET"
        Path(self.policy).write_text(json.dumps({
            "window_seconds": 3600, "max_failed": 250, "max_held": 15,
            "max_attempts": 1500, "paid_enabled": True, "paid_not_before": "",
            "max_paid_usd_day": 1.0, "max_paid_usd_month": 8.5,
        }))
        ok_body = {
            "candidates": [{"content": {"parts": [{"text": "free_ok"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
        }
        calls = []
        sleeps = []
        def fake_post(url, headers=None, **kw):
            k = (headers or {}).get("x-goog-api-key")
            calls.append(k)
            if len(calls) == 1:
                return _resp(429, {"error": {"status": "RESOURCE_EXHAUSTED",
                                             "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                                          "retryDelay": "15s"}]}})
            return _resp(200, ok_body)

        def fake_sleep(s):
            sleeps.append(s)
            # expire cooldown to simulate time passing
            Path(self.cooldowns).write_text("{}")

        with patch.object(gemini_client, "_get_keys", return_value=[free_key]):
            with patch.object(config, "load_gemini_paid_key", return_value=paid_key):
                with patch.object(gemini_client.requests, "post", side_effect=fake_post):
                    with patch.object(gemini_client.time, "sleep", side_effect=fake_sleep):
                        res = gemini_client.native_text_call_detailed("hi")
        self.assertEqual(res["text"], "free_ok")
        self.assertEqual(res["provider"], "gemini")
        self.assertEqual(calls, [free_key, free_key])
        self.assertNotIn(paid_key, calls)
        self.assertTrue(sleeps and sleeps[0] >= 15.0)

    def test_paid_key_never_called_when_disabled(self):
        free_key = "FREE_KEY_1"
        paid_key = "PAID_KEY_LOCKED"
        calls = []
        def fake_post(url, headers=None, **kw):
            calls.append((headers or {}).get("x-goog-api-key"))
            return _resp(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "GenerateRequestsPerDay exceeded"}},
                         text="GenerateRequestsPerDay exceeded")

        with patch.object(gemini_client, "_get_keys", return_value=[free_key]):
            with patch.object(config, "load_gemini_paid_key", return_value=paid_key):
                with patch.object(gemini_client.requests, "post", side_effect=fake_post):
                    with self.assertRaises(gemini_client.ProviderExhaustedError):
                        gemini_client.native_text_call("hi")
        self.assertEqual(calls, [free_key])
        self.assertNotIn(paid_key, calls)

    def test_opencode_client_rejects_medium_and_sends_session_header(self):
        with self.assertRaises(ValueError):
            opencode_client.chat_detailed("hi", thinking="medium", api_key="oc-k")
        seen = {}
        body = {
            "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 100, "completion_tokens": 50,
                "prompt_tokens_details": {"cached_tokens": 80},
                "completion_tokens_details": {"reasoning_tokens": 20},
                "opencode": {"allowance": 0.00012},
            },
        }
        def fake_post(url, headers=None, json=None, **kw):
            seen["headers"] = headers
            seen["payload"] = json
            return _resp(200, body)

        with patch.object(opencode_client.requests, "post", side_effect=fake_post):
            res = opencode_client.chat_detailed(
                "hi", thinking="low", json_mode=True, session_id="sid-123", api_key="oc-k"
            )
        self.assertTrue(res["ok"])
        self.assertEqual(seen["headers"]["x-opencode-session"], "sid-123")
        self.assertEqual(seen["payload"]["reasoning_effort"], "low")
        self.assertEqual(seen["payload"]["thinking"], {"type": "enabled"})
        self.assertEqual(seen["payload"]["max_tokens"], 16384)
        self.assertEqual(res["usage"]["cached_tokens"], 80)
        self.assertAlmostEqual(res["usage"]["allowance_usd"], 0.00012, places=6)

    def test_gemini_batch_refuses_when_paid_disabled_and_parses_jsonl(self):
        items = [gemini_batch.build_batch_item("p1", "prompt 1", thinking_level="LOW", json_mode=True)]
        with patch.object(config, "load_gemini_paid_key", return_value="PAID_K"):
            with self.assertRaises(request_ledger.BudgetExceeded):
                gemini_batch.run_batch(items, job_id_key="job1")
        sample_jsonl = json.dumps({
            "key": "p1",
            "response": {
                "candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}],
                "usageMetadata": {"promptTokenCount": 500, "cachedContentTokenCount": 300,
                                  "candidatesTokenCount": 100, "thoughtsTokenCount": 50},
            },
        }) + "\n"
        parsed = gemini_batch.parse_batch_output_jsonl(sample_jsonl)
        self.assertTrue(parsed["p1"]["ok"])
        self.assertEqual(parsed["p1"]["text"], '{"a": 1}')
        self.assertEqual(parsed["p1"]["usage"]["cached_tokens"], 300)

    def test_repair_source_lines_preserves_all_lines_not_wiping_sources(self):
        vault = Path(self.tmp.name) / "vault"
        (vault / "02-Resources").mkdir(parents=True)
        (vault / "02-Resources" / "L1.pdf").write_bytes(b"%PDF")
        note = (
            "# Title\n\nBody.\n\n## Sources\n"
            "- L1.pdf p.1\n"
            "- L1.pdf p.2\n"
            "- Textbook: Kurose p.10\n"
        )
        cited = []
        fixed_text, count = link_enrichment.repair_source_lines(note, str(vault), cited)
        self.assertEqual(count, 2)
        self.assertIn("[[L1.pdf#page=1|L1 p.1]]", fixed_text)
        self.assertIn("[[L1.pdf#page=2|L1 p.2]]", fixed_text)
        self.assertIn("- Textbook: Kurose p.10", fixed_text)

    def test_synthesize_mocs_indexes_all_decks_with_spaces_commas_and_preserves_fm(self):
        vault = Path(self.tmp.name) / "vault_mocs"
        notes = vault / "01-Notes"
        mocs = vault / "05-MOCs"
        notes.mkdir(parents=True)
        mocs.mkdir(parents=True)
        (notes / "IPv6 Note.md").write_text(
            "---\n"
            "title: IPv6 Note\n"
            "source:\n"
            "- CN_L18_DHCP_NAT.pdf\n"
            "decks: [CN_L18_DHCP_NAT.pdf, CN_L19_IPv6_Middleboxes.pdf]\n"
            "---\n\nBody.\n",
            encoding="utf-8",
        )
        (notes / "RDT Note.md").write_text(
            "---\n"
            "title: RDT Note\n"
            "source:\n"
            "- CN_L11-RDT-bit error.pdf\n"
            "decks: [CN_L11-RDT-bit error.pdf, CN_L12- RDT-loss, GBN.pdf]\n"
            "---\n\nBody.\n",
            encoding="utf-8",
        )
        # Pre-populate frontmatter on an existing MOC and Course Index
        (mocs / "CN_L18_DHCP_NAT MOC.md").write_text(
            "---\ntitle: CN_L18_DHCP_NAT MOC\ncourse: CN\n---\n\nold\n",
            encoding="utf-8",
        )
        (mocs / "Course Index.md").write_text(
            "---\ntitle: Course Index\ncourse: multi\n---\n\nold\n",
            encoding="utf-8",
        )

        count = link_enrichment.synthesize_mocs(str(vault))
        self.assertEqual(count, 5)  # 4 deck MOCs + Course Index
        self.assertTrue((mocs / "CN_L19_IPv6_Middleboxes MOC.md").exists())
        self.assertTrue((mocs / "CN_L11-RDT-bit error MOC.md").exists())
        self.assertTrue((mocs / "CN_L12- RDT-loss, GBN MOC.md").exists())
        self.assertFalse((mocs / "GBN MOC.md").exists())
        l18 = (mocs / "CN_L18_DHCP_NAT MOC.md").read_text(encoding="utf-8")
        self.assertTrue(l18.startswith("---\ntitle: CN_L18_DHCP_NAT MOC\ncourse: CN\n---\n\n"))
        self.assertEqual(l18.count("[[IPv6 Note]]"), 1)
        idx = (mocs / "Course Index.md").read_text(encoding="utf-8")
        self.assertTrue(idx.startswith("---\ntitle: Course Index\ncourse: multi\n---\n\n"))
        self.assertIn("[[CN_L19_IPv6_Middleboxes MOC]]", idx)
        self.assertIn("[[CN_L12- RDT-loss, GBN MOC]]", idx)
    # -- key-tier hardening helpers -----------------------------------
    def _write_policy(self, *, pin_key: str = "", **overrides):
        data = {
            "window_seconds": 3600, "max_failed": 250, "max_held": 15,
            "max_attempts": 1500, "paid_enabled": False,
            "paid_not_before": "", "max_paid_usd_day": 1.0,
            "max_paid_usd_month": 8.5,
        }
        data.update(overrides)
        if pin_key:
            data["paid_key_sha256"] = config.key_fingerprint(pin_key)
            data["paid_key_label"] = config.key_label(pin_key, "paid")
        Path(self.policy).write_text(json.dumps(data))
        return data

    def _env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("GEMINI_API_KEY", "GEMINI_PAID_API_KEY",
                            "REQUEST_BUDGET_PATH")}
        env.update(extra)
        return patch.dict(os.environ, env, clear=True)

    def _assert_boundaries_blocked(self, paid_key: str):
        calls = {
            "native_chat_detailed": lambda: gemini_client.native_chat_detailed(
                model="gemini-4-hydrogen", api_key=paid_key, prompt="p",
                max_tokens=8, images=[],
                pre_send=lambda payload, endpoint: None),
            "count_gemini_tokens": lambda: gemini_client.count_gemini_tokens(
                "p", [], paid_key, "gemini-4-hydrogen"),
            "_try_model": lambda: gemini_client._try_model(
                "gemini-4-hydrogen", [paid_key], {"contents": []}, 5),
            "_upload_jsonl": lambda: gemini_batch._upload_jsonl(
                b"{}\n", paid_key, "job"),
        }
        for name, call in calls.items():
            with patch.object(gemini_client.requests, "post") as post:
                with self.assertRaises(request_ledger.BudgetExceeded, msg=name):
                    call()
                self.assertFalse(post.called, msg=name)

    # -- check a: key-tier collisions fail closed ---------------------
    def test_paid_key_in_env_free_pool_fails_closed(self):
        paid = "paid-key-1"
        with self._env(GEMINI_API_KEY=paid, GEMINI_PAID_API_KEY=paid):
            with self.assertRaisesRegex(RuntimeError, "Key tier collision"):
                config.load_gemini_keys()

    def test_paid_key_sha_pin_in_keys_file_fails_closed(self):
        paid = "paid-key-1"
        keys_file = Path(self.tmp.name) / "gemini-keys.txt"
        keys_file.write_text("free-key-1\nfree-key-2\n" + paid + "\n")
        self._write_policy(pin_key=paid)
        with patch.object(config, "EXTRA_GEMINI_KEYS_FILES", (str(keys_file),)):
            # pinned SHA-256 alone (no GEMINI_PAID_API_KEY env) must collide
            with self._env(REQUEST_BUDGET_PATH=self.policy):
                with self.assertRaisesRegex(RuntimeError, "Key tier collision"):
                    config.load_gemini_keys()
            keys_file.write_text("free-key-1\nfree-key-2\n")
            with self._env(REQUEST_BUDGET_PATH=self.policy):
                self.assertEqual(config.load_gemini_keys(),
                                 ["free-key-1", "free-key-2"])

    # -- check b: HTTP boundary fail-closed ---------------------------
    def test_paid_key_blocked_at_every_http_boundary_when_disabled(self):
        paid = "paid-key-1"
        self._write_policy(pin_key=paid)
        with self._env(GEMINI_PAID_API_KEY=paid):
            self._assert_boundaries_blocked(paid)

    def test_paid_key_blocked_when_before_paid_not_before(self):
        paid = "paid-key-1"
        self._write_policy(pin_key=paid, paid_enabled=True,
                           paid_not_before="2999-01-01")
        with self._env(GEMINI_PAID_API_KEY=paid):
            self._assert_boundaries_blocked(paid)

    def test_paid_key_blocked_when_only_sha256_is_pinned(self):
        paid = "paid-key-1"
        self._write_policy(pin_key=paid)
        with self._env():  # no GEMINI_PAID_API_KEY at all
            self._assert_boundaries_blocked(paid)
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.guard_key_tier(
                    paid, tier="free",
                    limits={"paid_key_sha256": config.key_fingerprint(paid)})

    def test_guard_key_tier_rejects_unknown_tier_and_blocks_paid_on_free_lane(self):
        paid = "paid-key-1"
        self._write_policy(pin_key=paid)
        with self._env(GEMINI_PAID_API_KEY=paid):
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.guard_key_tier(paid, tier="free")
            self.assertEqual(
                request_ledger.guard_key_tier("free-key-1", tier="free"),
                "gemini")
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.guard_key_tier(paid, tier="paid")
        with self.assertRaises(ValueError):
            request_ledger.guard_key_tier("k", tier="gold")

    # -- check c/d: free-first pacing vs strictly gated spillover -----
    def test_short_rpm_429_waits_and_retries_free_never_paid(self):
        free_key = "free-key-1"
        paid = "paid-key-1"
        self._write_policy(pin_key=paid, paid_enabled=True)
        ok_body = {
            "candidates": [{"content": {"parts": [{"text": "free_ok"}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10,
                              "candidatesTokenCount": 5,
                              "totalTokenCount": 15},
        }
        calls, sleeps = [], []

        def fake_post(url, headers=None, **kw):
            key = (headers or {}).get("x-goog-api-key")
            calls.append(key)
            if len(calls) == 1:
                return _resp(429, {"error": {
                    "status": "RESOURCE_EXHAUSTED",
                    "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                 "retryDelay": "5s"}]}})
            return _resp(200, ok_body)

        def fake_sleep(seconds):
            sleeps.append(seconds)
            Path(self.cooldowns).write_text("{}")  # time passes

        with self._env(GEMINI_PAID_API_KEY=paid):
            with patch.object(gemini_client, "_get_keys", return_value=[free_key]):
                with patch.object(gemini_client.requests, "post",
                                  side_effect=fake_post):
                    with patch.object(gemini_client.time, "sleep",
                                      side_effect=fake_sleep):
                        res = gemini_client.native_text_call_detailed("hi")
        self.assertEqual(res["provider"], "gemini")
        self.assertEqual(res["text"], "free_ok")
        self.assertEqual(calls, [free_key, free_key])
        self.assertNotIn(paid, calls)
        self.assertTrue(sleeps and sleeps[0] >= 5.0)

    def test_paid_spillover_requires_enabled_dated_daily_exhausted_free(self):
        free_key = "free-key-1"
        paid = "paid-key-1"
        self._write_policy(pin_key=paid, paid_enabled=True,
                           paid_not_before="2020-01-01")
        ok_body = {
            "candidates": [{"content": {"parts": [{"text": "paid_ok"}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10,
                              "candidatesTokenCount": 5,
                              "totalTokenCount": 15},
        }
        calls = []

        def fake_post(url, headers=None, **kw):
            key = (headers or {}).get("x-goog-api-key")
            calls.append(key)
            if key == paid:
                return _resp(200, ok_body)
            return _resp(429, {"error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "GenerateRequestsPerDay exceeded"}},
                text="GenerateRequestsPerDay exceeded")

        with self._env(GEMINI_PAID_API_KEY=paid):
            with patch.object(gemini_client, "_get_keys", return_value=[free_key]):
                with patch.object(gemini_client.requests, "post",
                                  side_effect=fake_post):
                    with patch.object(gemini_client.time, "sleep"):
                        res = gemini_client.native_text_call_detailed("hi")
        self.assertEqual(res["provider"], "gemini_paid")
        self.assertEqual(res["text"], "paid_ok")
        self.assertEqual(calls, [free_key, paid])

    # -- check e: audit output is strictly redacted -------------------
    def test_classify_configured_keys_is_strictly_redacted(self):
        paid = "paid-key-1"
        keys_file = Path(self.tmp.name) / "gemini-keys.txt"
        keys_file.write_text("free-key-1\nfree-key-2\n")
        self._write_policy(pin_key=paid, paid_enabled=True)
        with patch.object(config, "EXTRA_GEMINI_KEYS_FILES", (str(keys_file),)):
            with self._env(GEMINI_PAID_API_KEY=paid,
                           REQUEST_BUDGET_PATH=self.policy):
                info = config.classify_configured_keys(budget_path=self.policy)
        dumped = json.dumps(info, sort_keys=True)
        self.assertEqual(info["free_count"], 2)
        self.assertTrue(info["paid_configured"])
        self.assertTrue(info["paid_matches_pin"])
        self.assertEqual(info["overlap"], [])
        self.assertEqual(info["pinned_paid_sha256_12"],
                         config.key_fingerprint(paid)[:12])
        self.assertEqual(info["paid_label"], config.key_label(paid, "paid"))
        self.assertTrue(info["paid_allowed"])
        for raw in ("free-key-1", "free-key-2", paid):
            self.assertNotIn(raw, dumped)

    def test_thinking_split_and_inr850_budget_defaults(self):
        self.assertEqual(config.ROLE_CONFIG["author_heavy"]["gemini_thinking"], "MEDIUM")
        self.assertEqual(config.ROLE_CONFIG["plan_deep"]["gemini_thinking"], "HIGH")
        self.assertEqual(config.AI_PAID_DAILY_BUDGET_USD, 0.50)
        self.assertEqual(config.AI_PAID_MONTHLY_BUDGET_USD, 8.50)
        self.assertEqual(config.AI_PAID_MONTHLY_BUDGET_INR, 800.0)
        self.assertFalse(config.AI_PAID_DEFAULT_ENABLED)

    def test_audit_reports_zero_inr_cap_instead_of_the_default(self):
        self._write_policy(max_paid_inr_month=0.0)
        Path(self.ledger).touch()
        report = config.audit_keys()
        self.assertEqual(report["paid_spend_inr"]["cap_inr"], 0.0)
        self.assertEqual(report["budget"]["max_paid_inr_month"], 0.0)

    def test_pace_free_key_never_drifts_the_global_target(self):
        gemini_client._LAST_KEY_USE.clear()
        gemini_client._KEY_USE_COUNT.clear()
        gemini_client._LAST_GLOBAL_FREE_USE = 0.0
        now = 1_000_000.0
        ceiling = now + max(0.5, 0.1) + 0.5
        sleeps: list[float] = []
        with patch.object(config, "AI_FREE_MIN_GAP_S", 0.5), \
             patch.object(config, "AI_GLOBAL_MIN_GAP_S", 0.1), \
             patch.object(gemini_client.time, "time", return_value=now), \
             patch.object(gemini_client.time, "sleep", side_effect=sleeps.append):
            for _ in range(20):
                gemini_client._pace_free_key("free-key-1", config.GEMINI_MODEL)
                self.assertLessEqual(gemini_client._LAST_GLOBAL_FREE_USE, ceiling)
        self.assertTrue(sleeps)
        self.assertLessEqual(max(sleeps), max(0.5, 0.1) + 0.5)

    def test_sticky_key_index_points_at_raw_keys_not_sorted_order(self):
        model = config.GEMINI_MODEL
        gemini_client._LAST_KEY_USE.clear()
        gemini_client._KEY_USE_COUNT.clear()
        gemini_client._KEY_429_STREAK.clear()
        gemini_client._sticky_key_idx = 0
        keys = ["free-a", "free-b", "free-c"]
        # free-c is least used, so the sorted rotation tries it first even
        # though its raw index in `keys` is 2
        gemini_client._KEY_USE_COUNT[gemini_client._key_id("free-a", model)] = 3
        gemini_client._KEY_USE_COUNT[gemini_client._key_id("free-b", model)] = 3
        ok_body = {
            "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2},
        }
        with patch.object(gemini_client.requests, "post", return_value=_resp(200, ok_body)):
            gemini_client._try_model(model, keys, {"contents": []}, 5, role="text")
        self.assertEqual(gemini_client._sticky_key_idx, keys.index("free-c"))
        self.assertEqual(keys[gemini_client._sticky_key_idx], "free-c")

    def test_lru_round_robin_spreads_load_across_free_keys(self):
        gemini_client._LAST_KEY_USE.clear()
        gemini_client._KEY_USE_COUNT.clear()
        gemini_client._KEY_429_STREAK.clear()
        keys = ["free-a", "free-b", "free-c"]
        seen = []

        def fake_native(**kwargs):
            seen.append(kwargs["api_key"])
            return {"status_code": 200, "status": "stop", "text": "ok",
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "retry_after": None}

        with patch.object(gemini_client, "_get_keys", return_value=keys), \
             patch.object(config, "AI_FREE_MIN_GAP_S", 0.5), \
             patch.object(config, "AI_GLOBAL_MIN_GAP_S", 0.0), \
             patch.object(gemini_client.time, "sleep"), \
             patch.object(gemini_client, "native_chat_detailed", side_effect=fake_native):
            for _ in range(3):
                gemini_client.native_text_call_detailed("hi")
        self.assertEqual(seen, ["free-a", "free-b", "free-c"])

    def test_402_on_free_key_cools_24h_and_rotates_and_paid_402_auto_disables(self):
        gemini_client._LAST_KEY_USE.clear()
        gemini_client._KEY_USE_COUNT.clear()
        gemini_client._KEY_429_STREAK.clear()
        paid = "paid-key-1"
        self._write_policy(pin_key=paid, paid_enabled=True, paid_not_before="2020-01-01")
        calls = []

        def fake_post(url, headers=None, **kw):
            key = (headers or {}).get("x-goog-api-key")
            calls.append(key)
            if key == "free-dead-402":
                return _resp(402, {"error": {"message": "prepayment depleted"}})
            if key == paid:
                return _resp(402, {"error": {"message": "prepayment depleted"}})
            return _resp(200, {
                "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2, "totalTokenCount": 7},
            })

        # Free key 402 cools 24h and rotates cleanly to next free key
        with patch.object(gemini_client, "_get_keys", return_value=["free-dead-402", "free-ok"]), \
             patch.object(gemini_client.requests, "post", side_effect=fake_post):
            res = gemini_client.native_text_call_detailed("hi")
        self.assertEqual(res["text"], "ok")
        self.assertEqual(calls, ["free-dead-402", "free-ok"])
        self.assertGreater(gemini_client._cooldown_remaining("free-dead-402", config.GEMINI_MODEL), 80000.0)

        # Paid key 402 auto-latches paid_enabled=False so Rs 800 depleted key is locked
        calls.clear()
        with self._env(GEMINI_PAID_API_KEY=paid, REQUEST_BUDGET_PATH=self.policy), \
             patch.object(gemini_client, "_get_keys", return_value=["free-429"]), \
             patch.object(gemini_client.requests, "post",
                          side_effect=lambda url, headers=None, **kw: _resp(402, {"error": {"message": "prepayment depleted"}})
                          if (headers or {}).get("x-goog-api-key") == paid
                          else _resp(429, {"error": {"message": "GenerateRequestsPerDay exceeded"}}, text="GenerateRequestsPerDay exceeded")), \
             patch.object(gemini_client.time, "sleep"):
            with self.assertRaises(gemini_client.ProviderExhaustedError):
                gemini_client.native_text_call_detailed("hi")
        policy_after = json.loads(Path(self.policy).read_text())
        self.assertFalse(policy_after["paid_enabled"])
        self.assertIn("402", policy_after["paid_status_note"])

    def test_vision_roles_never_spill_to_paid_key(self):
        import providers
        seen = {}

        def fake_native(*a, **kw):
            seen["allow_paid"] = kw.get("allow_paid_spillover")
            return {"text": "{}", "status_code": 200, "provider": "gemini"}

        with patch.object(config, "ROLE_CONFIG", {
                "vision_assess": {"chain": ("gemini",), "gemini_model": "m", "gemini_thinking": "LOW",
                                  "opencode_thinking": "low", "max_tokens": 100, "gemini_max_tokens": 100,
                                  "temperature": 0.1, "json_mode": True}}), \
             patch.object(gemini_client, "native_text_call_detailed", side_effect=fake_native):
            providers.call_detailed("vision_assess", "hi")
        self.assertFalse(seen["allow_paid"])


if __name__ == "__main__":
    unittest.main()
