"""Offline tests for the uvp_repair.py consent gates (no Hermes, no network). Ported from v0.7.0; the hidden
--test-driver flag was removed, so typed confirmation in an interactive terminal is the only way to apply."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uvp_repair as U  # noqa: E402


class RepairCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.root = root
        self.home, self.work = root / "home", root / "work"
        (self.home / "skills" / "claude-code-imports").mkdir(parents=True)
        (self.home / ".uvp-disposable").write_text("x")
        self.work.mkdir()
        U.save(self.work, {"schema": "uvp.repair/1", "home": str(self.home), "agent": "claude-code",
                           "category": "claude-code-imports", "origins": {}, "work": str(self.work), "steps": {}})
        (self.work / "REPAIR_PLAN.json").write_text(json.dumps({"plan_sha256": "p" * 64, "proposals": []}))
        (self.work / "candidate-F1").mkdir()
        (self.work / "candidate-F1" / "CANDIDATE.json").write_text(json.dumps({"candidate_digest": "c" * 64, "skill": "s"}))

    def main(self, *argv):
        err = io.StringIO()
        with patch("sys.stderr", err), patch("sys.stdout", io.StringIO()) as out, patch("sys.stdin", io.StringIO()):
            try:
                rc = U.main(list(argv))
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def args(self, **kw):
        base = {"work": str(self.work), "finding": "F1", "approve_digest": "c" * 64}
        return type("A", (), {**base, **kw})

    def test_apply_wrong_digest_never_reaches_apply(self):
        with patch.object(U.MR, "apply_candidate") as ap:
            rc, _, err = self.main("apply", "--work", str(self.work), "--finding", "F1", "--approve-digest", "0" * 64)
            ap.assert_not_called()
        self.assertEqual(rc, 2)
        self.assertIn("does not match", err)

    def test_apply_requires_interactive_operator_terminal(self):
        with patch.object(U.MR, "apply_candidate") as ap:
            rc, _, err = self.main("apply", "--work", str(self.work), "--finding", "F1", "--approve-digest", "c" * 64)
            ap.assert_not_called()
        self.assertEqual(rc, 2)
        self.assertIn("interactive terminal", err)

    def test_there_is_no_flag_that_skips_confirmation(self):
        with patch.object(U.MR, "apply_candidate") as ap:
            rc, _, _ = self.main("apply", "--work", str(self.work), "--finding", "F1", "--approve-digest", "c" * 64,
                                 "--test-driver")
            ap.assert_not_called()
        self.assertEqual(rc, 2)  # argparse rejects the unknown flag

    def test_typed_confirmation_must_match(self):
        with patch.object(U.sys.stdin, "isatty", return_value=True, create=True), \
                patch.object(U.sys.stdout, "isatty", return_value=True, create=True), \
                patch("builtins.input", return_value="APPLY wrong"), patch.object(U.MR, "apply_candidate") as ap:
            with self.assertRaises(U.CliError):
                U.cmd_apply(self.args())
            ap.assert_not_called()

    def test_matching_typed_confirmation_reaches_engine_and_engine_hold_is_reported(self):
        with patch.object(U.sys.stdin, "isatty", return_value=True, create=True), \
                patch.object(U.sys.stdout, "isatty", return_value=True, create=True), \
                patch("builtins.input", return_value="APPLY " + "c" * 12), \
                patch.object(U.MR, "apply_candidate", side_effect=U.MR.RepairError("replay refused")) as ap:
            with self.assertRaises(U.CliError) as cm:
                U.cmd_apply(self.args())
            ap.assert_called_once()
        self.assertIn("replay refused", str(cm.exception))

    def test_doctor_refuses_work_dir_inside_home_empty_import_and_non_disposable_home(self):
        rc, _, err = self.main("doctor", "--home", str(self.home), "--work", str(self.home / "w"))
        self.assertEqual(rc, 2)
        self.assertIn("outside the Hermes home", err)
        rc, _, err = self.main("doctor", "--home", str(self.home), "--work", str(self.root / "w2"))
        self.assertEqual(rc, 2)
        self.assertIn("official Hermes importer", err)
        (self.home / ".uvp-disposable").unlink()
        rc, _, err = self.main("doctor", "--home", str(self.home), "--work", str(self.root / "w3"))
        self.assertEqual(rc, 2)
        self.assertIn("disposable", err)

    def test_origin_spec_is_validated(self):
        with self.assertRaises(U.CliError):
            U.parse_origin("no-equals-sign")
        with self.assertRaises(U.CliError):
            U.parse_origin("s=%s::missing/skill" % self.tmp.name)
        with self.assertRaises(U.CliError):
            U.parse_origin("s=%s::../home" % self.tmp.name)

    def test_finding_ids_cannot_name_paths(self):
        with self.assertRaises(U.CliError):
            U._candidate(self.work, "../F1")

    def test_steps_need_doctor_first(self):
        rc, _, err = self.main("plan", "--work", str(self.root / "fresh"))
        self.assertEqual(rc, 2)
        self.assertIn("run `doctor` first", err)

    def test_rollback_that_did_nothing_is_not_recorded_as_rolled_back(self):
        (self.home / "skills" / "claude-code-imports" / "s").mkdir()
        (self.work / "journal-F1.json").write_text(json.dumps({"state": "STARTED"}))
        rc, out, _ = self.main("rollback", "--work", str(self.work), "--finding", "F1")
        self.assertEqual(rc, 0)
        self.assertIn("INTERRUPTED_RECOVERY_NOT_VERIFIED", out)
        st = U.load(self.work)
        self.assertNotIn("rolled_back", st["steps"])
        self.assertEqual(len(st["steps"]["rollback_attempts"]), 1)

    def test_skills_in_refuses_a_linked_category_folder(self):
        import os
        import subprocess
        if os.name != "nt":
            self.skipTest("Windows junction")
        real = self.root / "real"
        (real / "x").mkdir(parents=True)
        (real / "x" / "SKILL.md").write_text("x")
        os.rmdir(self.home / "skills" / "claude-code-imports")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.home / "skills" / "claude-code-imports"), str(real)],
                       check=True, capture_output=True)
        with self.assertRaises(U.CliError):
            U.skills_in(self.home, "claude-code-imports")


if __name__ == "__main__":
    unittest.main()
