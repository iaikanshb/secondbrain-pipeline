"""Offline tests: the retired publish_approved_prose one-off fails closed.

Fresh temporary fixtures only; network is blocked for the duration of each
test; spies prove ZERO stage/init/config-mutation/provider/write/unlink
effects from both the function and the runpy CLI path (default invocation
and caller-supplied temp paths).
"""
import contextlib
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import moc
import practice
import publish_approved_prose as pap
import vault_staging as vs


def _effect_spies():
    """Spies on every helper the historical body could reach."""
    return [
        mock.patch.object(vs, "initialize_stage"),
        mock.patch.object(vs, "prepare_promotion"),
        mock.patch.object(vs, "publish_existing"),
        mock.patch.object(vs, "publish_new"),
        mock.patch.object(moc, "stage_lecture_moc"),
        mock.patch.object(moc, "stage_course_moc"),
        mock.patch.object(practice, "stage_practice"),
        mock.patch.object(os, "makedirs"),
        mock.patch.object(os, "unlink"),
        mock.patch.object(os, "remove"),
    ]


def _deny(*_args, **_kwargs):
    raise AssertionError("network denied in offline test")


def _config_snapshot():
    return {name: getattr(config, name)
            for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}


class RetiredOneOffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # network blocked for every test
        for target in ("socket.socket.connect", "socket.create_connection"):
            patcher = mock.patch(target, side_effect=_deny)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _assert_zero_effects(self, mocks, config_before):
        for one in mocks:
            one.assert_not_called()
        self.assertEqual(_config_snapshot(), config_before)

    def test_default_invocation_refuses_with_zero_effects(self):
        config_before = _config_snapshot()
        with contextlib.ExitStack() as stack:
            mocks = [stack.enter_context(patcher)
                     for patcher in _effect_spies()]
            with self.assertRaisesRegex(RuntimeError, "RETIRED"):
                pap.run()
        self._assert_zero_effects(mocks, config_before)

    def test_caller_supplied_temp_paths_refuse_and_write_nothing(self):
        config_before = _config_snapshot()
        vault_dir = self.tmp / "v"
        stage_dir = self.tmp / "s"
        area_dir = self.tmp / "a"
        vault_dir.mkdir()
        with contextlib.ExitStack() as stack:
            mocks = [stack.enter_context(patcher)
                     for patcher in _effect_spies()]
            with self.assertRaisesRegex(RuntimeError, "RETIRED"):
                pap.run(live_vault=str(vault_dir), live_stage=str(stage_dir),
                        area=str(area_dir))
        self._assert_zero_effects(mocks, config_before)
        # nothing was staged, initialized, published or receipted anywhere
        self.assertFalse(stage_dir.exists())
        self.assertFalse((area_dir / "approved-publication.json").exists())
        self.assertEqual([p.name for p in vault_dir.iterdir()], [])
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()),
                         ["v"])

    def test_cli_fails_closed_with_no_effects(self):
        config_before = _config_snapshot()
        with contextlib.ExitStack() as stack:
            mocks = [stack.enter_context(patcher)
                     for patcher in _effect_spies()]
            with self.assertRaises(SystemExit) as caught:
                runpy.run_path(pap.__file__, run_name="__main__")
        self.assertEqual(caught.exception.code, 2)
        self._assert_zero_effects(mocks, config_before)

    def test_refusal_names_the_verified_promotion_path(self):
        with self.assertRaisesRegex(RuntimeError, "reviewed .*primitives"):
            pap.run(area=str(self.tmp / "unused"))


if __name__ == "__main__":
    unittest.main()
