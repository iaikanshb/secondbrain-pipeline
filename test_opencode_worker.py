"""Tests for the native OpenCode worker adapter.

The native CLI is mocked entirely (``subprocess.run`` is replaced), so no
session is created and no inference request is ever sent.
"""

import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

import opencode_worker as ow

SESSION_ID = "ses_test0000000000000000"
CWD = "/home/iaikansh/Work/SecondBrainPipelineV2"
REASONING_TEXT = "SECRET-REASONING-TEXT"
PROVIDER_BODY = "SECRET-PROVIDER-BODY"


def session_payload(**overrides):
    data = {
        "id": SESSION_ID,
        "projectID": "proj",
        "agent": "sb-worker",
        "model": {
            "id": "minimax-m3.1-flash-free",
            "providerID": "opencode",
            "variant": "xhigh",
        },
        "cost": 0,
        "tokens": {
            "input": 120,
            "output": 40,
            "reasoning": 10,
            "cache": {"read": 0, "write": 0},
        },
        "time": {"created": 1710000000000, "updated": 1710000001000},
        "title": "SecondBrain bounded MiniMax worker",
        "location": {"directory": CWD},
    }
    data.update(overrides)
    return {"data": data}


def agent_payload(**overrides):
    data = {
        "id": "sb-worker",
        "name": "sb-worker",
        "model": {"id": "minimax-m3.1-flash-free", "providerID": "opencode"},
        "steps": 12,
        "mode": "all",
    }
    data.update(overrides)
    return {"location": {"directory": CWD}, "data": data}


_UNSET = object()


def model_payload(cost=_UNSET, **overrides):
    entry = {
        "id": "minimax-m3.1-flash-free",
        "modelID": "minimax-m3.1-flash-free",
        "providerID": "opencode",
        "cost": cost
        if cost is not _UNSET
        else [{"input": 0, "output": 0, "cache": {"read": 0, "write": 0}}],
        "status": "active",
        "enabled": True,
    }
    entry.update(overrides)
    return {"location": {"directory": CWD}, "data": [entry]}


def assistant_message(created=1710000000000, retry=None, error=None):
    message = {
        "type": "assistant",
        "time": {"created": created},
        "model": {"id": "minimax-m3.1-flash-free", "providerID": "opencode"},
        "content": [{"type": "text", "text": REASONING_TEXT}],
    }
    if retry is not None:
        message["retry"] = retry
    if error is not None:
        message["error"] = error
    return message


def idle_message(outcome="succeeded", created=1710000000000, error=None):
    message = {"type": "idle", "outcome": outcome, "time": {"created": created}}
    if error is not None:
        message["error"] = error
    return message


def message_payload(messages):
    return {"data": list(messages), "cursor": "opaque-native-cursor"}


def active_payload(running=True):
    if not running:
        return {"data": {}}
    return {"data": {SESSION_ID: {"type": "running"}}}


class FakeCLI:
    """Minimal stand-in for ``subprocess.run`` speaking the opencode CLI."""

    def __init__(self, payloads=None, failures=None):
        self.payloads = payloads or {}
        self.failures = failures or {}
        self.calls = []

    def __call__(self, command, cwd=None, timeout=None, capture_output=None, text=None, **kw):
        op = command[2]
        self.calls.append({"op": op, "command": list(command), "cwd": cwd, "timeout": timeout})
        failure = self.failures.get(op)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd=command, timeout=timeout or 20)
        if failure == "malformed":
            return SimpleNamespace(returncode=0, stdout="<<not json>>", stderr="")
        if failure == "nonzero":
            return SimpleNamespace(
                returncode=1,
                stdout="stdout-secret-token",
                stderr="stderr-secret-token",
            )
        payload = self.payloads.get(op)
        if payload is None:
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")


def base_payloads(**overrides):
    payloads = {
        "session.get": session_payload(),
        "agent.get": agent_payload(),
        "model.list": model_payload(),
        "session.active": active_payload(),
        "session.message.list": message_payload([]),
    }
    payloads.update(overrides)
    return payloads


def run_with(payloads, failures=None, function=None, call_args=None):
    fake = FakeCLI(payloads, failures)
    with mock.patch.object(ow.subprocess, "run", fake):
        if function is None:
            function = ow.validate
            call_args = (SESSION_ID, CWD)
        result = function(*(call_args or ()))
    return result, fake


class ApiTests(unittest.TestCase):
    def test_command_is_bounded_and_json_decoded(self):
        fake = FakeCLI({"session.get": session_payload()})
        with mock.patch.object(ow.subprocess, "run", fake):
            payload = ow.api(
                "session.get", {"sessionID": SESSION_ID}, {"k": "v"}, cwd=CWD
            )
        self.assertEqual(payload["data"]["id"], SESSION_ID)
        command = fake.calls[0]["command"]
        self.assertEqual(command[:3], ["opencode", "api", "session.get"])
        self.assertIn("--param", command)
        self.assertIn("sessionID={0}".format(SESSION_ID), command)
        self.assertIn("--data", command)
        self.assertEqual(fake.calls[0]["cwd"], CWD)
        self.assertEqual(fake.calls[0]["timeout"], 20)

    def test_nonzero_exit_fails_closed_without_leaking_output(self):
        fake = FakeCLI({}, {"session.get": "nonzero"})
        with mock.patch.object(ow.subprocess, "run", fake):
            with self.assertRaises(ow.ApiError) as ctx:
                ow.api("session.get", {"sessionID": SESSION_ID})
        message = str(ctx.exception)
        self.assertNotIn("stdout-secret-token", message)
        self.assertNotIn("stderr-secret-token", message)

    def test_malformed_json_fails_closed(self):
        fake = FakeCLI({}, {"session.get": "malformed"})
        with mock.patch.object(ow.subprocess, "run", fake):
            with self.assertRaises(ow.ApiError):
                ow.api("session.get", {"sessionID": SESSION_ID})

    def test_timeout_fails_closed(self):
        fake = FakeCLI({}, {"session.get": "timeout"})
        with mock.patch.object(ow.subprocess, "run", fake):
            with self.assertRaises(ow.ApiError):
                ow.api("session.get", {"sessionID": SESSION_ID})

    def test_missing_data_fails_closed(self):
        with self.assertRaises(ow.ValidationError):
            run_with({"session.get": {"nope": 1}})


class ValidateTests(unittest.TestCase):
    def test_returns_selected_metadata_only(self):
        result, _ = run_with(base_payloads())
        self.assertEqual(
            set(result),
            {"id", "model", "agent", "location", "cost", "outcome", "time"},
        )
        self.assertEqual(result["id"], SESSION_ID)
        self.assertEqual(
            result["model"], {"id": "minimax-m3.1-flash-free", "providerID": "opencode"}
        )
        self.assertEqual(result["agent"], "sb-worker")
        self.assertEqual(result["location"], {"directory": CWD})
        self.assertEqual(result["cost"], 0)
        self.assertIsNone(result["outcome"])
        self.assertEqual(
            result["time"], {"created": 1710000000000, "updated": 1710000001000}
        )

    def test_rejects_wrong_session_id(self):
        payloads = base_payloads(**{"session.get": session_payload(id="ses_other")})
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_rejects_wrong_model_id(self):
        payloads = base_payloads(
            **{
                "session.get": session_payload(
                    model={"id": "some-paid-model", "providerID": "opencode"}
                )
            }
        )
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_rejects_wrong_provider(self):
        payloads = base_payloads(
            **{
                "session.get": session_payload(
                    model={"id": "minimax-m3.1-flash-free", "providerID": "anthropic"}
                )
            }
        )
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_rejects_wrong_directory(self):
        payloads = base_payloads(
            **{"session.get": session_payload(location={"directory": "/tmp/elsewhere"})}
        )
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_rejects_wrong_agent(self):
        payloads = base_payloads(**{"session.get": session_payload(agent="build")})
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_rejects_agent_model_mismatch(self):
        payloads = base_payloads(
            **{
                "agent.get": agent_payload(
                    model={"id": "minimax-m3.1-flash-free", "providerID": "other"}
                )
            }
        )
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_rejects_agent_id_mismatch(self):
        payloads = base_payloads(**{"agent.get": agent_payload(id="build")})
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_steps_must_be_positive_and_bounded(self):
        for steps in (12, 1):
            payloads = base_payloads(**{"agent.get": agent_payload(steps=steps)})
            result, _ = run_with(payloads)
            self.assertEqual(result["id"], SESSION_ID)
        for steps in (0, -1, 13, 100, True, "12", None):
            payloads = base_payloads(**{"agent.get": agent_payload(steps=steps)})
            with self.assertRaises(ow.ValidationError):
                run_with(payloads)

    def test_price_variants_fail_closed(self):
        bad_costs = [
            [{"input": 1, "output": 0, "cache": {"read": 0, "write": 0}}],
            [{"input": 0, "output": 2, "cache": {"read": 0, "write": 0}}],
            [{"input": 0, "output": 0, "cache": {"read": 3, "write": 0}}],
            [{"input": 0, "output": 0, "cache": {"read": 0, "write": 4}}],
            [{"input": 0, "output": 0}],
            [{"input": 0, "output": 0, "cache": {"read": 0}}],
            [{"input": True, "output": 0, "cache": {"read": 0, "write": 0}}],
            [{"input": "0", "output": 0, "cache": {"read": 0, "write": 0}}],
            [{"input": 0, "output": 0, "cache": {"read": False, "write": 0}}],
            [{"input": 0, "output": 0, "cache": {"read": 0, "write": 0}},
             {"input": 5, "output": 0, "cache": {"read": 0, "write": 0}}],
            [],
            None,
        ]
        for cost in bad_costs:
            payloads = base_payloads(**{"model.list": model_payload(cost=cost)})
            with self.assertRaises(ow.ValidationError):
                run_with(payloads)

    def test_missing_price_fails_closed(self):
        entry = model_payload()["data"][0]
        del entry["cost"]
        payloads = base_payloads(**{"model.list": {"location": {"directory": CWD}, "data": [entry]}})
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_missing_target_model_fails_closed(self):
        other = model_payload()["data"][0]
        other["id"] = "some-other-model"
        payloads = base_payloads(
            **{"model.list": {"location": {"directory": CWD}, "data": [other]}}
        )
        with self.assertRaises(ow.ValidationError):
            run_with(payloads)

    def test_disabled_or_inactive_model_fails_closed(self):
        for overrides in ({"enabled": False}, {"status": "deprecated"}, {"enabled": "yes"}):
            payloads = base_payloads(**{"model.list": model_payload(**overrides)})
            with self.assertRaises(ow.ValidationError):
                run_with(payloads)

    def test_session_cost_must_be_numeric(self):
        for cost in (None, "0", True, {}, -1, 0.01):
            payloads = base_payloads(**{"session.get": session_payload(cost=cost)})
            with self.assertRaises(ow.ValidationError):
                run_with(payloads)

    def test_session_timestamps_must_be_valid(self):
        for timing in ({"created": 1710000000000}, {"created": 0, "updated": 0}, {}):
            payloads = base_payloads(**{"session.get": session_payload(time=timing)})
            with self.assertRaises(ow.ValidationError):
                run_with(payloads)


class InspectTests(unittest.TestCase):
    def inspect(self, payloads, failures=None, after: object=0):
        result, fake = run_with(
            payloads,
            failures,
            function=ow.inspect,
            call_args=(SESSION_ID, CWD, after),
        )
        return result, fake

    def test_server_restart_with_unfinished_turn_is_error(self):
        payloads=base_payloads(**{"session.get":session_payload(outcome="succeeded"),
            "session.active":active_payload(False),
            "session.message.list":message_payload([assistant_message(created=1710000005000),idle_message()])})
        result,_=self.inspect(payloads)
        self.assertEqual(result["state"],"error")
    def test_current_work_ignores_prior_failed_session_outcome(self):
        payloads=base_payloads(**{"session.get":session_payload(outcome="failed"),
            "session.message.list":message_payload([assistant_message(created=1710000005000), idle_message("failed")])})
        result,_=self.inspect(payloads)
        self.assertEqual(result["state"],"working")
    def test_unknown_active_state_is_closed(self):
        payloads=base_payloads(**{"session.active":{"data":{SESSION_ID:{"type":"surprise"}}}})
        with self.assertRaises(ow.ValidationError): self.inspect(payloads)
    def test_non_object_session_payload_is_closed(self):
        for value in (None, [], "invalid"):
            payloads=base_payloads(**{"session.get":value})
            with self.assertRaises(ow.ValidationError): self.inspect(payloads)
    def test_model_route_is_pinned(self):
        payloads=base_payloads(**{"model.list":model_payload(modelID="paid-model")})
        with self.assertRaises(ow.ValidationError): self.inspect(payloads)
    def test_returns_exact_shape(self):
        result, _ = self.inspect(base_payloads())
        self.assertEqual(set(result), {"state", "cursor", "retry_at", "error", "metadata"})
        self.assertEqual(
            set(result["metadata"]),
            {"id", "model", "agent", "location", "cost", "outcome", "time"},
        )

    def test_native_429_retry_reports_backoff(self):
        retry = {
            "attempt": 2,
            "at": 1710000000000,
            "error": {
                "type": "ProviderError",
                "message": "rate limited",
                "status": 429,
                "response": {"body": PROVIDER_BODY},
            },
        }
        payloads = base_payloads(
            **{
                "session.message.list": message_payload(
                    [assistant_message(retry=retry), idle_message("succeeded")]
                )
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "retry")
        self.assertEqual(result["retry_at"], 1710000000)
        self.assertEqual(result["error"], "provider status 429")

    def test_retry_without_status_is_generic(self):
        retry = {
            "attempt": 1,
            "at": 1710000000000,
            "error": {"type": "ProviderError", "message": "boom"},
        }
        payloads = base_payloads(
            **{
                "session.message.list": message_payload(
                    [assistant_message(retry=retry)]
                )
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "retry")
        self.assertEqual(result["error"], "native failure")

    def test_historical_retry_before_idle_is_ignored(self):
        retry = {
            "attempt": 1,
            "at": 1710000000000,
            "error": {"type": "ProviderError", "message": "boom", "status": 429},
        }
        payloads = base_payloads(
            **{
                "session.message.list": message_payload(
                    [
                        idle_message("succeeded", created=1710000005000),
                        assistant_message(created=1710000000000, retry=retry),
                    ]
                )
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "working")
        self.assertIsNone(result["retry_at"])
        self.assertIsNone(result["error"])

    def test_ordinary_working_session(self):
        payloads = base_payloads(
            **{
                "session.message.list": message_payload(
                    [assistant_message(), idle_message("succeeded")]
                )
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "working")
        self.assertIsNone(result["retry_at"])
        self.assertIsNone(result["error"])

    def test_fresh_session_is_idle(self):
        fresh = session_payload(
            tokens={"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        )
        payloads = base_payloads(
            **{"session.get": fresh, "session.active": active_payload(running=False)}
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "idle")
        self.assertIsNone(result["retry_at"])

    def test_inconsistent_inactive_session_fails_closed(self):
        payloads = base_payloads(
            **{"session.get": session_payload(), "session.active": active_payload(running=False)}
        )
        with self.assertRaises(ow.ValidationError):
            self.inspect(payloads)

    def test_failed_session_is_error(self):
        payloads = base_payloads(
            **{
                "session.get": session_payload(outcome="failed"),
                "session.active": active_payload(running=False),
                "session.message.list": message_payload(
                    [
                        idle_message(
                            "failed",
                            error={
                                "type": "ProviderError",
                                "message": "boom",
                                "status": 500,
                                "response": {"body": PROVIDER_BODY},
                            },
                        )
                    ]
                ),
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "error")
        self.assertEqual(result["error"], "provider status 500")
        self.assertIsNone(result["retry_at"])

    def test_interrupted_session_is_idle_and_distinct_from_success(self):
        payloads = base_payloads(
            **{
                "session.get": session_payload(outcome="interrupted"),
                "session.active": active_payload(running=False),
                "session.message.list": message_payload([idle_message("interrupted")]),
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["metadata"]["outcome"], "interrupted")
        self.assertNotEqual(result["metadata"]["outcome"], "succeeded")

    def test_succeeded_session_is_idle(self):
        payloads = base_payloads(
            **{
                "session.get": session_payload(outcome="succeeded"),
                "session.active": active_payload(running=False),
                "session.message.list": message_payload([idle_message("succeeded")]),
            }
        )
        result, _ = self.inspect(payloads)
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["metadata"]["outcome"], "succeeded")

    def test_cli_error_fails_closed(self):
        with self.assertRaises(ow.ApiError):
            self.inspect(base_payloads(), failures={"session.active": "nonzero"})

    def test_malformed_json_fails_closed(self):
        with self.assertRaises(ow.ApiError):
            self.inspect(base_payloads(), failures={"session.message.list": "malformed"})

    def test_message_without_type_fails_closed(self):
        payloads = base_payloads(
            **{
                "session.message.list": message_payload(
                    [{"time": {"created": 1710000000000}}]
                )
            }
        )
        with self.assertRaises(ow.ValidationError):
            self.inspect(payloads)

    def test_invalid_retry_payload_fails_closed(self):
        for retry in (
            {"attempt": 0, "at": 1710000000000},
            {"attempt": 1, "at": 0},
            {"attempt": 1},
            "not-an-object",
        ):
            payloads = base_payloads(
                **{
                    "session.message.list": message_payload(
                        [assistant_message(retry=retry)]
                    )
                }
            )
            with self.assertRaises(ow.ValidationError):
                self.inspect(payloads)

    def test_output_excludes_reasoning_and_provider_body(self):
        retry = {
            "attempt": 3,
            "at": 1710000000000,
            "error": {
                "type": "ProviderError",
                "message": "rate limited " + PROVIDER_BODY,
                "status": 429,
                "response": {"body": PROVIDER_BODY},
            },
        }
        payloads = base_payloads(
            **{
                "session.message.list": message_payload(
                    [assistant_message(retry=retry), idle_message("succeeded")]
                )
            }
        )
        result, _ = self.inspect(payloads)
        blob = json.dumps(result)
        self.assertNotIn(REASONING_TEXT, blob)
        self.assertNotIn(PROVIDER_BODY, blob)
        self.assertNotIn("content", blob)
        self.assertNotIn("rate limited", blob)

    def test_cursor_is_echoed_back(self):
        result, _ = self.inspect(base_payloads(), after=1710000000000)
        self.assertEqual(result["cursor"], 1710000000000)
        result, _ = self.inspect(base_payloads(), after=0)
        self.assertEqual(result["cursor"], 0)

    def test_invalid_cursor_fails_closed(self):
        with self.assertRaises(ow.ValidationError):
            self.inspect(base_payloads(), after=-1)
        with self.assertRaises(ow.ValidationError):
            self.inspect(base_payloads(), after=None)


if __name__ == "__main__":
    unittest.main()
