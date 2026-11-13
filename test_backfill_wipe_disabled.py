"""op-9950: destructive wipe must be hard-disabled.

Offline, no-side-effect tests against the ACTUAL backfill.backfill module:
direct wipe() and real main() with --wipe must raise RuntimeError BEFORE any
Git query, os.remove, model warmup, _run or file mutation. Historical legacy
venv, bytecode disabled, no real Git, no network.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import subprocess
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

REPO = "/home/iaikansh/Work/SecondBrainPipelineV2"
sys.path.insert(0, os.path.join(REPO, "backfill"))
sys.path.insert(0, REPO)


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class WipeDisabledTest(unittest.TestCase):
    def setUp(self):
        # configured temporary VAULT: backfill reads config.VAULT
        temporary = tempfile.TemporaryDirectory(prefix="wipe-disabled-vault-")
        self.addCleanup(temporary.cleanup)
        self.vault = temporary.name
        # tracked-like + untracked notes and a cache file whose bytes must
        # remain identical after every denied attempt
        self.probe_files = []
        for rel in ("01-Notes/note.md", "01-Notes/untracked.md"):
            p = os.path.join(self.vault, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(f"do not delete {rel}")
            self.probe_files.append(p)
        db = os.path.join(self.vault, ".embeddings.db")
        with open(db, "wb") as f:
            f.write(b"sqlite-bytes-must-survive")
        self.probe_files.append(db)
        self.before = {p: _sha(p) for p in self.probe_files}
        import config
        self._old_vault = config.VAULT
        config.VAULT = self.vault
        self.config = config
        backfill = importlib.import_module("backfill")
        if getattr(backfill, "__file__", None) is None:
            # A dotted import (backfill.test_*) earlier in a shared unittest
            # process binds the name to the namespace package directory
            # (__file__ is None).  Load the actual driver module by file so
            # the wipe guard is still tested against the real repo module,
            # without evicting the shared namespace binding other suites use.
            spec = importlib.util.spec_from_file_location(
                "backfill_driver_wipe_test",
                os.path.join(REPO, "backfill", "backfill.py"))
            assert spec is not None and spec.loader is not None
            backfill = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(backfill)
        module_file = backfill.__file__
        assert module_file is not None
        assert os.path.realpath(module_file) == os.path.join(REPO, "backfill", "backfill.py")
        self.backfill = backfill
        self.addCleanup(self._restore)

    def _restore(self):
        self.config.VAULT = self._old_vault

    def _deny_hardeners(self, counters):
        """Counting hard deniers: any subprocess/os.remove/warm path that
        runs before the guard would FAIL the test."""
        def _no_subprocess(*a, **k):
            counters["subprocess"] += 1
            raise AssertionError("subprocess.run reached before wipe guard")
        def _no_remove(*a, **k):
            counters["remove"] += 1
            raise AssertionError("os.remove reached before wipe guard")
        def _no_warmup(*a, **k):
            counters["warmup"] += 1
            raise AssertionError("model warmup reached before wipe guard")
        def _no_run(*a, **k):
            counters["run"] += 1
            raise AssertionError("_run reached before wipe guard")
        return (mock.patch.object(subprocess, "run", _no_subprocess),
                mock.patch.object(self.backfill.os, "remove", _no_remove),
                mock.patch.object(self.backfill.glm_ocr, "warmup", _no_warmup),
                mock.patch.object(self.backfill, "_run", _no_run))

    def test_direct_wipe_raises_and_touches_nothing(self):
        counters = {"subprocess": 0, "remove": 0, "warmup": 0, "run": 0}
        patches = [p for p in self._deny_hardeners(counters) if p]
        with self.assertRaises(RuntimeError) as cm:
            for p in patches:
                p.start()
            try:
                self.backfill.wipe()
            finally:
                for p in patches:
                    p.stop()
        self.assertIn("DISABLED", str(cm.exception))
        self.assertEqual(counters, {"subprocess": 0, "remove": 0,
                                    "warmup": 0, "run": 0})
        for p, want in self.before.items():
            self.assertEqual(_sha(p), want, f"{p} mutated")

    def test_main_wipe_flag_hard_fails_before_warmup_and_run(self):
        counters = {"subprocess": 0, "remove": 0, "warmup": 0, "run": 0}
        patches = [p for p in self._deny_hardeners(counters) if p]
        argv = [self.backfill.__file__ if hasattr(self.backfill, "__file__") else
                os.path.join(REPO, "backfill", "backfill.py"), "--wipe"]
        with mock.patch.object(self.backfill.sys, "argv", argv), \
             self.assertRaisesRegex(RuntimeError, "destructive wipe.*DISABLED"):
            for p in patches:
                p.start()
            try:
                self.backfill.main()
            finally:
                for p in patches:
                    p.stop()
        self.assertEqual(counters["warmup"], 0)
        self.assertEqual(counters["subprocess"], 0)
        self.assertEqual(counters["remove"], 0)
        self.assertEqual(counters["run"], 0)
        for p, want in self.before.items():
            self.assertEqual(_sha(p), want, f"{p} mutated")

    def test_main_smoke_wipe_mixed_still_guarded(self):
        counters = {"subprocess": 0, "remove": 0, "warmup": 0, "run": 0}
        patches = [p for p in self._deny_hardeners(counters) if p]
        argv = ["backfill.py", "--smoke", "--wipe"]
        with mock.patch.object(self.backfill.sys, "argv", argv), \
             self.assertRaisesRegex(RuntimeError, "destructive wipe.*DISABLED"):
            for p in patches:
                p.start()
            try:
                self.backfill.main()
            finally:
                for p in patches:
                    p.stop()
        self.assertEqual(counters["warmup"], 0)
        for p, want in self.before.items():
            self.assertEqual(_sha(p), want)


if __name__ == "__main__":
    unittest.main()
