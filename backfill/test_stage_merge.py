"""Offline tests for the staged-proposal conflict merge step (backfill).

Temporary stage fixtures built through the real vault_staging API; mocked
nothing else. No model call, no network, no live-vault or live-stage
writes, no install, no commit. merge_stage_conflicts must only touch the
temp stage root it is given.
"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
# The script's own directory holds backfill.py; drop it so that
# ``backfill.backfill`` resolves as the repository's module (and so pyright
# sees the same target).
sys.path[:] = [entry for entry in sys.path
               if not entry or Path(entry).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parent))

import backfill.backfill as driver  # noqa: E402
import vault_staging as vs  # noqa: E402

NOTE_REL = "01-Notes/The Sequencing and Timing Problem.md"
NOTE_BASE = "Shared base paragraph about sequencing and timing.\n"
IDS = ("doc-CMM_L3.pdf-002", "doc-CMM_L4.pdf-002")
L3_LINES = ["Alpha: spoonerisms swap sounds between words."]
L4_LINES = ["Beta: motor buffers assemble sequences in advance."]


def _proposal_bytes(sources, added_lines):
    front = ["---", "title: The Sequencing and Timing Problem",
             "type: note", "source:"]
    front += [f"- {s}" for s in sources]
    front += ["status: clean", "---", ""]
    body = "Shared base paragraph about sequencing and timing.\n\n"
    body += "\n".join(added_lines) + "\n"
    return ("\n".join(front) + body).encode("utf-8")


def _stage_proposal(stage, rel_path, proposal_id, added_lines, sources):
    vs.stage_proposal(
        str(stage.parent / "vault"), str(stage), rel_path,
        _proposal_bytes(sources, added_lines), proposal_id)


def _build_conflict_stage(root: Path) -> Path:
    """Fresh initialized stage holding the CMM_L3 vs CMM_L4 conflict."""
    vault = root / "vault"
    for sub in ("01-Notes", "04-Practice", "05-MOCs"):
        (vault / sub).mkdir(parents=True)
    (vault / "01-Notes" / "The Sequencing and Timing Problem.md").write_text(
        NOTE_BASE, encoding="utf-8")
    stage = root / "stage"
    stage.mkdir()
    vs.initialize_stage(str(vault), str(stage))
    _stage_proposal(stage, NOTE_REL, IDS[0], L3_LINES, ["CMM_L3.pdf"])
    _stage_proposal(stage, NOTE_REL, IDS[1], L4_LINES, ["CMM_L4.pdf"])
    return stage


def _tree_digest(root: Path) -> dict:
    digest = {}
    for path in sorted(root.rglob("*")):
        key = path.relative_to(root).as_posix()
        if path.is_file():
            digest[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            digest[key] = "<dir>"
    return digest


class StageMergeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        vault = self.tree / "vault"
        for sub in ("01-Notes", "04-Practice", "05-MOCs"):
            (vault / sub).mkdir(parents=True)
        (vault / "01-Notes" / "The Sequencing and Timing Problem.md").write_text(
            NOTE_BASE, encoding="utf-8")
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(vault), str(self.stage))

    def _stage_conflict(self):
        _stage_proposal(self.stage, NOTE_REL, IDS[0], L3_LINES, ["CMM_L3.pdf"])
        _stage_proposal(self.stage, NOTE_REL, IDS[1], L4_LINES, ["CMM_L4.pdf"])

    def _merged_set_dirs(self):
        return [p for p in (self.stage / "proposals").iterdir()
                if p.name.startswith("merged-")]

    def test_no_conflicts_leaves_stage_byte_identical(self):
        (self.tree / "vault" / "01-Notes" / "Another Note.md").write_text(
            "Another base.\n", encoding="utf-8")
        _stage_proposal(self.stage, NOTE_REL, IDS[0], L3_LINES, ["CMM_L3.pdf"])
        _stage_proposal(self.stage, "01-Notes/Another Note.md",
                        "doc-Other.pdf-001", ["Other added line."],
                        ["Other.pdf"])
        before = _tree_digest(self.stage)
        result = driver.merge_stage_conflicts(str(self.stage))
        self.assertEqual(result["conflicts_found"], 0)
        self.assertEqual(result["merged"], [])
        self.assertEqual(_tree_digest(self.stage), before)

    def test_conflict_replaces_originals_with_one_merged_set(self):
        self._stage_conflict()
        result = driver.merge_stage_conflicts(str(self.stage))
        self.assertEqual(result["conflicts_found"], 1)
        record = result["merged"][0]
        proposals_dir = self.stage / "proposals"
        for pid in IDS:
            self.assertFalse((proposals_dir / pid).exists())
        merged_dir = proposals_dir / record["target"]
        self.assertTrue(merged_dir.is_dir())
        self.assertEqual(record["supersedes"], sorted(IDS))
        self.assertEqual(record["mode"], "fallback")
        self.assertTrue(record["target"].startswith("merged-"))

        manifest = json.loads(
            (merged_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "phase0-staging-manifest/1")
        self.assertEqual(manifest["proposal_id"], record["target"])
        self.assertEqual(manifest["supersedes"], sorted(IDS))
        self.assertEqual(manifest["merge_mode"], "fallback")
        self.assertEqual(manifest["relative_path"], NOTE_REL)
        self.assertEqual(manifest["base"]["sha256"],
                         hashlib.sha256(NOTE_BASE.encode("utf-8")).hexdigest())
        merged_bytes = (merged_dir / "proposal.md").read_bytes()
        self.assertEqual(manifest["proposal"]["sha256"],
                         hashlib.sha256(merged_bytes).hexdigest())
        self.assertEqual(manifest["proposal"]["size"], len(merged_bytes))

        self.assertEqual(
            (merged_dir / "base.md").read_bytes(),
            NOTE_BASE.encode("utf-8"))
        intent = json.loads(
            (merged_dir / "intent.json").read_text(encoding="utf-8"))
        self.assertEqual(intent["merged_from"], sorted(IDS))
        self.assertEqual(intent["proposal_id"], record["target"])

        merged_text = merged_bytes.decode("utf-8")
        for line in (L3_LINES[0], L4_LINES[0],
                     "Shared base paragraph about sequencing and timing."):
            self.assertIn(line, merged_text)
        self.assertIn("## From CMM_L3.pdf", merged_text)
        self.assertIn("## From CMM_L4.pdf", merged_text)
        self.assertIn("- CMM_L3.pdf", merged_text)
        self.assertIn("- CMM_L4.pdf", merged_text)
        self.assertEqual(result["stage_root"], str(self.stage))

    def test_merged_set_survives_rerun_untouched(self):
        self._stage_conflict()
        first = driver.merge_stage_conflicts(str(self.stage))
        before = _tree_digest(self.stage)
        second = driver.merge_stage_conflicts(str(self.stage))
        self.assertEqual(second["conflicts_found"], 0)
        self.assertEqual(second["merged"], [])
        self.assertEqual(_tree_digest(self.stage), before)
        self.assertEqual(first["merged"][0]["target"],
                         self._merged_set_dirs()[0].name)

    def test_differing_base_sha_raises_and_stage_untouched(self):
        self._stage_conflict()
        tampered = self.stage / "proposals" / IDS[1] / "manifest.json"
        manifest = json.loads(tampered.read_text(encoding="utf-8"))
        manifest["base"]["sha256"] = "f" * 64
        tampered.write_text(
            json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
        before = _tree_digest(self.stage)
        with self.assertRaises(RuntimeError):
            driver.merge_stage_conflicts(str(self.stage))
        self.assertEqual(_tree_digest(self.stage), before)

    def test_injected_fake_merge_fn_records_semantic_mode(self):
        self._stage_conflict()
        result = driver.merge_stage_conflicts(
            str(self.stage), merge_fn=lambda a, b: a + "\n" + b)
        self.assertEqual(result["merged"][0]["mode"], "semantic")
        merged_dir = self.stage / "proposals" / result["merged"][0]["target"]
        manifest = json.loads(
            (merged_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["merge_mode"], "semantic")
        merged_text = (merged_dir / "proposal.md").read_text(encoding="utf-8")
        for line in (L3_LINES[0], L4_LINES[0]):
            self.assertIn(line, merged_text)
        self.assertNotIn("## From ", merged_text)

    def test_determinism_across_identical_stages(self):
        tmp_a = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_a.cleanup)
        tmp_b = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_b.cleanup)
        stage_a = _build_conflict_stage(Path(tmp_a.name))
        stage_b = _build_conflict_stage(Path(tmp_b.name))
        result_a = driver.merge_stage_conflicts(str(stage_a))
        result_b = driver.merge_stage_conflicts(str(stage_b))
        self.assertEqual(result_a["merged"], result_b["merged"])
        text_a = (stage_a / "proposals" / result_a["merged"][0]["target"]
                  / "proposal.md").read_bytes()
        text_b = (stage_b / "proposals" / result_b["merged"][0]["target"]
                  / "proposal.md").read_bytes()
        self.assertEqual(text_a, text_b)


if __name__ == "__main__":
    unittest.main()
