"""Migration Doctor engine (ported from v0.7.0 tests/test_p616_repair.py): outcome model, Doctor -> Planner ->
Candidate -> Apply -> Rollback, and the negative corpus. Offline and synthetic; no Hermes, no network."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import migration_repair as MR  # noqa: E402

SKILL_MD = "---\nname: synth\ndescription: x\n---\n\n> see [the guide](../../GUIDE.md).\n\n/synth $ARGUMENTS\n"
LINK = "../../GUIDE.md"


def rt(skills, links_ok=False, located=True):
    return {"status": MR.PASS if located else MR.FAIL, "verifier": MR.VERIFIER_VERSION, "skills": {
        s: {"located": located, "in_catalog": located, "links": {LINK: {"opens": links_ok,
            "error": None if links_ok else "Hermes refuses this path: Skill name cannot contain '..' path traversal components."}}}
        for s in skills}}


class GateTests(unittest.TestCase):
    def test_broken_resource_fails_functional_even_when_install_and_runtime_pass(self):
        v = MR.evaluate_gates(install_ok=True, install_detail={}, runtime=rt(["synth"]), static={"synth": {}})
        self.assertEqual(v["gates"]["INSTALL_INTEGRITY"], "PASS")
        self.assertEqual(v["gates"]["RUNTIME_VERIFICATION"], "PASS")
        self.assertEqual(v["gates"]["FUNCTIONAL_COMPATIBILITY"], "FAIL")
        self.assertEqual(v["final_gate"], "HOLD")

    def test_missing_or_failed_runtime_verification_holds(self):
        for runtime in ({"status": "NOT_VERIFIED", "reason": "Hermes Python interpreter unavailable"},
                        {"status": "FAIL", "reason": "verifier exited 1"},
                        {"status": "FAIL", "reason": "malformed verifier output"}):
            v = MR.evaluate_gates(install_ok=True, install_detail={}, runtime=runtime, static={"synth": {}})
            self.assertEqual(v["final_gate"], "HOLD", runtime)
            self.assertEqual(v["gates"]["FUNCTIONAL_COMPATIBILITY"], "NOT_VERIFIED")

    def test_runner_reports_not_verified_or_fail_without_hermes(self):
        r = MR.run_hermes_verifier(Path("."), {"synth": []}, None, None)
        self.assertEqual(r["status"], "NOT_VERIFIED")
        r = MR.run_hermes_verifier(Path("."), {"synth": []}, sys.executable, str(ROOT))  # no Hermes modules there
        self.assertEqual(r["status"], "FAIL")

    def test_declared_dependencies_are_not_verified_not_pass(self):
        ok = rt(["pdf"], links_ok=True)
        ok["skills"]["pdf"]["links"] = {}
        v = MR.evaluate_gates(install_ok=True, install_detail={}, runtime=ok,
                              static={"pdf": {"python_packages_declared": ["pypdf"]}})
        self.assertEqual(v["gates"]["FUNCTIONAL_COMPATIBILITY"], "NOT_VERIFIED")
        self.assertEqual(v["final_gate"], "HOLD")

    def test_all_pass_only_when_everything_passes(self):
        ok = rt(["s"], links_ok=True)
        self.assertEqual(MR.evaluate_gates(install_ok=True, install_detail={}, runtime=ok, static={"s": {}})["final_gate"], "PASS")
        self.assertEqual(MR.evaluate_gates(install_ok=False, install_detail={}, runtime=ok, static={"s": {}})["final_gate"], "HOLD")

    def test_verifier_uses_only_documented_public_hermes_names(self):
        imports = re.findall(r"^from (\S+) import (.+)$", MR.HERMES_VERIFIER, flags=re.M)
        hermes = {(m, n.strip()) for m, names in imports if m not in ("pathlib",) for n in names.split(",")}
        self.assertEqual(hermes, {("tools.skills_tool", "find_all_skills"), ("tools.skills_tool", "locate_skill"),
                                  ("tools.skills_tool", "skill_lookup_path_error"), ("tools.skills_tool", "skill_search_dirs"),
                                  ("agent.file_safety", "get_read_block_error")})
        self.assertNotIn("skill_view(", MR.HERMES_VERIFIER)
        self.assertNotIn("skill_commands", MR.HERMES_VERIFIER)

    def test_host_argument_token_is_report_only(self):
        f = MR.doctor_findings({"status": "PASS", "skills": {}}, {"s": {"host_argument_tokens": ["$ARGUMENTS"]}})
        self.assertEqual(f[0]["slash_key_resolves"], "NOT_VERIFIED")


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name).resolve()
        self.t = t
        self.home = t / "home"
        self.skill = self.home / "skills" / "claude-code-imports" / "synth"
        self.skill.mkdir(parents=True)
        (self.skill / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
        (self.home / ".uvp-disposable").write_text("x", encoding="utf-8")
        other = self.home / "skills" / "claude-code-imports" / "other"
        other.mkdir()
        (other / "SKILL.md").write_text("---\nname: other\n---\nok\n", encoding="utf-8")
        self.origin = t / "origin"
        (self.origin / "pack" / "skills" / "synth").mkdir(parents=True)
        (self.origin / "pack" / "GUIDE.md").write_text("# Guide\nSynthetic help text.\n", encoding="utf-8")
        self.origins = {"synth": {"root": str(self.origin), "skill_rel": "pack/skills/synth", "commit": "abc"}}
        self.work = t / "work"
        self.work.mkdir()
        self.findings = MR.doctor_findings(rt(["synth"]), {"synth": {"host_argument_tokens": ["$ARGUMENTS"]}})
        self.plan = MR.plan_repairs(self.findings, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        self.fid = next(f["finding_id"] for f in self.findings if f["kind"] == "BROKEN_RELATIVE_RESOURCE")

    def build(self, name="cand", plan=None):
        return MR.build_candidate(plan or self.plan, self.fid, home=self.home, origins=self.origins, out_dir=self.work / name)

    def apply(self, cand, digest=None, tag="a", plan=None):
        return MR.apply_candidate(home=self.home, plan=plan or self.plan, candidate=cand,
                                  approved_digest=digest or cand["candidate_digest"], ledger=self.work / "ledger.json",
                                  backup_dir=self.work / ("backup-" + tag), journal=self.work / ("journal-%s.json" % tag))

    def rollback(self, journal=None, tag="a"):
        return MR.rollback_candidate(home=self.home, journal=journal or self.work / ("journal-%s.json" % tag),
                                     expected_skill_dir=self.skill, expected_backup=self.work / ("backup-" + tag) / "synth")

    def test_planner_classifies_each_finding(self):
        by = {p["finding_id"]: p["classification"] for p in self.plan["proposals"]}
        self.assertEqual(by[self.fid], "DETERMINISTIC_REPAIR_AVAILABLE")
        self.assertEqual(by["F-ARG-synth"], "INSUFFICIENT_EVIDENCE")
        prop = next(p for p in self.plan["proposals"] if p["finding_id"] == self.fid)
        self.assertEqual((prop["rule_id"], prop["rule_version"]), ("RES-LOCAL-1", 1))
        self.assertEqual([f["path"] for f in prop["files"]], ["SKILL.md", "GUIDE.md"])
        self.assertTrue(prop["acceptance_tests"] and prop["rollback"] and prop["human_approval_required"])
        self.assertEqual(set(MR.RULES), {"RES-LOCAL-1"})

    def test_dependency_finding_is_never_auto_repaired(self):
        f = MR.doctor_findings({"status": "PASS", "skills": {}}, {"pdf": {"python_packages_declared": ["pypdf"]}})
        plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins={})
        self.assertEqual(plan["proposals"][0]["classification"], "DEPENDENCY_ACTION_REQUIRED")
        with self.assertRaises(MR.RepairError):
            MR.build_candidate(plan, f[0]["finding_id"], home=self.home, origins={}, out_dir=self.work / "x")

    def test_unmatched_rule_gives_no_patch(self):
        (self.origin / "pack" / "GUIDE.md").unlink()
        plan = MR.plan_repairs(self.findings, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        prop = next(p for p in plan["proposals"] if p["finding_id"] == self.fid)
        self.assertNotEqual(prop["classification"], "DETERMINISTIC_REPAIR_AVAILABLE")
        with self.assertRaises(MR.RepairError):
            MR.build_candidate(plan, self.fid, home=self.home, origins=self.origins, out_dir=self.work / "x")

    def test_no_origin_or_absolute_link_gives_no_patch(self):
        plan = MR.plan_repairs(self.findings, home=self.home, agent_category="claude-code-imports", origins={})
        self.assertEqual(next(p for p in plan["proposals"] if p["finding_id"] == self.fid)["classification"], "INSUFFICIENT_EVIDENCE")
        for link in ("C:/x/GUIDE.md", "/etc/GUIDE.md", "https://e.x/GUIDE.md", "..\\..\\GUIDE.md", "docs/GUIDE.md"):
            f = [{"finding_id": "F", "kind": "BROKEN_RELATIVE_RESOURCE", "skill": "synth", "link": link, "reproduction": ""}]
            plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins=self.origins)
            self.assertEqual(plan["proposals"][0]["classification"], "UNSUPPORTED", link)

    def test_origin_escape_is_unsupported(self):
        (self.t / "secret.md").write_text("outside", encoding="utf-8")
        (self.skill / "SKILL.md").write_text("[x](../../../../secret.md)\n", encoding="utf-8")
        f = [{"finding_id": "F", "kind": "BROKEN_RELATIVE_RESOURCE", "skill": "synth", "link": "../../../../secret.md",
              "reproduction": ""}]
        plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        self.assertEqual(plan["proposals"][0]["classification"], "UNSUPPORTED")

    def test_candidate_is_isolated_and_bounded(self):
        before = MR.dir_digest(self.skill)
        cand = self.build()
        self.assertEqual(MR.dir_digest(self.skill), before)
        self.assertEqual(cand["changed_files"], ["GUIDE.md", "SKILL.md"])
        text = (Path(cand["candidate_dir"]) / "GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("RES-LOCAL-1", text)
        self.assertTrue(text.endswith("# Guide\nSynthetic help text.\n"))
        self.assertTrue(any("](GUIDE.md)" in l for l in cand["diff"]))
        with self.assertRaises(MR.RepairError):
            self.build()  # never overwrites a candidate directory

    def test_happy_apply_then_rollback_is_byte_identical(self):
        orig = MR.dir_files(self.skill)
        cand = self.build()
        r = self.apply(cand)
        self.assertEqual(r["state"], "COMMITTED")
        self.assertEqual(MR.dir_digest(self.skill), cand["candidate_digest"])
        rb = self.rollback()
        self.assertEqual(rb["classification"], "ROLLED_BACK")
        self.assertTrue(rb["whole_skill_byte_identical"])
        self.assertEqual(MR.dir_files(self.skill), orig)
        self.assertEqual(rb["affected_files"]["SKILL.md"]["byte_identical"], True)
        self.assertEqual(rb["affected_files"]["GUIDE.md"], {"before": None, "after_rollback": None, "byte_identical": True})
        with self.assertRaises(MR.RepairError):  # one rollback per journal
            self.rollback()

    def test_rollback_refuses_a_skill_changed_after_apply(self):
        cand = self.build()
        self.apply(cand)
        (self.skill / "notes.md").write_text("user edit", encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.rollback()
        self.assertTrue((self.skill / "notes.md").is_file())

    def test_rollback_refuses_a_tampered_backup(self):
        cand = self.build()
        self.apply(cand)
        (self.work / "backup-a" / "synth" / "SKILL.md").write_text("tampered", encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.rollback()

    def test_wrong_digest_holds(self):
        cand = self.build()
        with self.assertRaises(MR.RepairError):
            self.apply(cand, digest="0" * 64)
        self.assertFalse((self.skill / "GUIDE.md").exists())

    def test_changed_candidate_holds(self):
        cand = self.build()
        (Path(cand["candidate_dir"]) / "extra.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.apply(cand)
        self.assertFalse((self.skill / "GUIDE.md").exists())

    def test_edited_candidate_file_holds(self):
        cand = self.build()
        (Path(cand["candidate_dir"]) / "GUIDE.md").write_text("different help", encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.apply(cand)
        self.assertFalse((self.skill / "GUIDE.md").exists())

    def test_approval_for_one_candidate_does_not_authorize_a_changed_candidate(self):
        first = self.build("cand1")
        (self.origin / "pack" / "GUIDE.md").write_text("# Guide\nChanged upstream text.\n", encoding="utf-8")
        plan2 = MR.plan_repairs(self.findings, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        second = self.build("cand2", plan=plan2)
        self.assertNotEqual(first["candidate_digest"], second["candidate_digest"])
        with self.assertRaises(MR.RepairError):
            self.apply(second, digest=first["candidate_digest"], plan=plan2)
        with self.assertRaises(MR.RepairError):  # the first candidate's own plan no longer matches the origin
            self.build("cand3")
        self.assertFalse((self.skill / "GUIDE.md").exists())

    def test_changed_target_holds(self):
        cand = self.build()
        (self.skill / "SKILL.md").write_text(SKILL_MD + "\nedited\n", encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.apply(cand)

    def test_changed_source_origin_holds_at_build(self):
        (self.origin / "pack" / "GUIDE.md").write_text("# changed\n", encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.build()

    def test_tampered_plan_holds(self):
        cand = self.build()
        self.plan["proposals"][0]["files"][0]["new"] = "](../../../etc/passwd)"
        with self.assertRaises(MR.RepairError):
            self.apply(cand)
        with self.assertRaises(MR.RepairError):
            self.build("cand2")

    def test_approval_replay_is_rejected(self):
        cand = self.build()
        self.apply(cand)
        self.rollback()
        with self.assertRaises(MR.RepairError) as cm:
            self.apply(cand, tag="b")
        self.assertIn("replay", str(cm.exception))

    def test_unexpected_change_in_candidate_is_refused_at_build(self):
        real = MR._plan_res_local

        def widened(*a, **k):
            p = real(*a, **k)
            p._new["evil.sh"] = b"echo widened"
            return p
        MR._plan_res_local = widened
        try:
            with self.assertRaises(MR.RepairError):
                self.build()
        finally:
            MR._plan_res_local = real

    def test_interrupted_apply_is_not_called_rolled_back(self):
        j = self.work / "journal-x.json"
        j.write_text(json.dumps({"state": "STARTED", "skill_dir": str(self.skill)}), encoding="utf-8")
        r = self.rollback(j)
        self.assertEqual(r["classification"], "INTERRUPTED_RECOVERY_NOT_VERIFIED")

    def test_broken_resource_after_repair_fails_functional(self):
        still_broken = rt(["synth"])
        still_broken["skills"]["synth"]["links"] = {"GUIDE.md": {"opens": False, "error": "missing"}}
        v = MR.evaluate_gates(install_ok=True, install_detail={}, runtime=still_broken, static={"synth": {}},
                              repair={"status": "FAIL"})
        self.assertEqual(v["gates"]["FUNCTIONAL_COMPATIBILITY"], "FAIL")
        self.assertEqual(v["final_gate"], "HOLD")

    def test_paths_inside_target_are_refused(self):
        cand = self.build()
        with self.assertRaises(MR.RepairError):
            MR.apply_candidate(home=self.home, plan=self.plan, candidate=cand, approved_digest=cand["candidate_digest"],
                               ledger=self.home / "ledger.json", backup_dir=self.work / "b", journal=self.work / "j.json")

    def test_non_disposable_home_is_refused(self):
        cand = self.build()
        (self.home / ".uvp-disposable").unlink()
        with self.assertRaises(MR.RepairError):
            self.apply(cand)
        self.assertFalse((self.skill / "GUIDE.md").exists())

    def test_hard_link_in_skill_is_refused(self):
        (self.t / "outside.md").write_text("outside", encoding="utf-8")
        os.link(self.t / "outside.md", self.skill / "hl.md")
        with self.assertRaises(MR.RepairError):
            MR.dir_digest(self.skill)
        plan = MR.plan_repairs  # planning hashes the tree, so it refuses too
        with self.assertRaises(MR.RepairError):
            plan(self.findings, home=self.home, agent_category="claude-code-imports", origins=self.origins)

    def test_hard_linked_origin_file_is_unsupported(self):
        os.link(self.origin / "pack" / "GUIDE.md", self.t / "elsewhere.md")
        plan = MR.plan_repairs(self.findings, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        self.assertEqual(next(p for p in plan["proposals"] if p["finding_id"] == self.fid)["classification"], "UNSUPPORTED")

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_junction_in_skill_or_home_path_is_refused(self):
        outside = self.t / "outside"
        outside.mkdir()
        (outside / "x.md").write_text("x", encoding="utf-8")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.skill / "j"), str(outside)], check=True, capture_output=True)
        with self.assertRaises(MR.RepairError):
            MR.dir_digest(self.skill)
        os.rmdir(self.skill / "j")
        link_home = self.t / "linkhome"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link_home), str(self.home)], check=True, capture_output=True)
        cand = self.build()
        with self.assertRaises(MR.RepairError):
            MR.apply_candidate(home=link_home, plan=self.plan, candidate=cand, approved_digest=cand["candidate_digest"],
                               ledger=self.work / "l.json", backup_dir=self.work / "b", journal=self.work / "j.json")
        self.assertFalse((self.skill / "GUIDE.md").exists())

    def test_static_scan_reports_links_and_dependencies(self):
        s = MR.static_scan(self.skill)
        self.assertEqual(s["links"], [LINK])
        self.assertEqual(s["host_argument_tokens"], ["$ARGUMENTS"])

    # --- Mythos re-audit findings E-01..E-08 -----------------------------------------------------------

    def test_e01_rollback_refuses_a_journal_naming_other_paths(self):
        cand = self.build()
        self.apply(cand)
        j = self.work / "journal-a.json"
        data = json.loads(j.read_text(encoding="utf-8"))
        victim = self.home / "installs" / "v1" / "data"
        victim.mkdir(parents=True)
        (victim / "keep.txt").write_text("keep", encoding="utf-8")
        for bad in (str(victim), str(self.home / "skills" / "claude-code-imports" / "..")):
            j.write_text(json.dumps(dict(data, skill_dir=bad)), encoding="utf-8")
            with self.assertRaises(MR.RepairError):
                self.rollback()
        j.write_text(json.dumps(dict(data, backup=str(victim))), encoding="utf-8")
        with self.assertRaises(MR.RepairError):
            self.rollback()
        self.assertTrue((victim / "keep.txt").is_file())
        self.assertTrue((self.home / "skills" / "claude-code-imports" / "other" / "SKILL.md").is_file())
        j.write_text(json.dumps(data), encoding="utf-8")
        (self.home / ".uvp-disposable").unlink()
        with self.assertRaises(MR.RepairError):
            self.rollback()
        self.assertEqual(MR.dir_digest(self.skill), cand["candidate_digest"])

    def test_e02_failed_second_rename_restores_the_skill_and_allows_retry(self):
        orig = MR.dir_files(self.skill)
        cand = self.build()
        real, calls = os.replace, []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) == 2:
                raise PermissionError("file in use")
            return real(src, dst)
        with mock.patch.object(MR.os, "replace", flaky):
            with self.assertRaises(MR.RepairError) as cm:
                self.apply(cand)
        self.assertIn("you can retry", str(cm.exception))
        self.assertEqual(MR.dir_files(self.skill), orig)
        cat = self.skill.parent
        self.assertEqual(sorted(p.name for p in cat.iterdir()), ["other", "synth"])
        self.assertEqual(json.loads((self.work / "journal-a.json").read_text())["state"], "FAILED_RESTORED")
        r = self.apply(cand)  # retry with the same work paths
        self.assertEqual(r["state"], "COMMITTED")
        self.assertTrue((self.work / "journal-a.failed-1.json").is_file())

    def test_e02_staged_copy_failure_leaves_no_visible_folder(self):
        cand = self.build()
        with mock.patch.object(MR, "dir_digest", side_effect=lambda p, real=MR.dir_digest: (
                (_ for _ in ()).throw(MR.RepairError("link inside")) if str(p).endswith(".uvp-new") else real(p))):
            with self.assertRaises(MR.RepairError):
                self.apply(cand)
        self.assertEqual(sorted(p.name for p in self.skill.parent.iterdir()), ["other", "synth"])

    def test_e02_leftover_staging_folder_blocks_apply(self):
        cand = self.build()
        (self.skill.parent / "synth.uvp-old").mkdir()
        with self.assertRaises(MR.RepairError):
            self.apply(cand)

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_e03_linked_folders_inside_the_home_are_refused(self):
        cand = self.build()
        real_skills = self.t / "real-skills"
        os.replace(self.home / "skills", real_skills)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.home / "skills"), str(real_skills)], check=True,
                       capture_output=True)
        with self.assertRaises(MR.RepairError):
            self.apply(cand)
        self.assertFalse((real_skills / "claude-code-imports" / "synth" / "GUIDE.md").exists())
        os.rmdir(self.home / "skills")
        os.replace(real_skills, self.home / "skills")
        real_cat = self.t / "real-cat"
        os.replace(self.home / "skills" / "claude-code-imports", real_cat)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.home / "skills" / "claude-code-imports"), str(real_cat)],
                       check=True, capture_output=True)
        with self.assertRaises(MR.RepairError):
            self.apply(cand)
        self.assertFalse((real_cat / "synth" / "GUIDE.md").exists())

    def test_e04_secret_like_origin_files_are_not_copied(self):
        for rel in (".env", ".git/config.md", "id_rsa", "keys/server.pem", "token.json", "notes/.env.local"):
            target = self.origin / "pack" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("SECRET=1\n", encoding="utf-8")
            link = "../../" + rel
            (self.skill / "SKILL.md").write_text("[x](%s)\n" % link, encoding="utf-8")
            f = [{"finding_id": "F", "kind": "BROKEN_RELATIVE_RESOURCE", "skill": "synth", "link": link, "reproduction": ""}]
            plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins=self.origins)
            self.assertEqual(plan["proposals"][0]["classification"], "REQUIRES_USER_DECISION", rel)

    def test_e04_candidate_review_shows_the_added_file(self):
        cand = self.build()
        self.assertIn("Synthetic help text.", cand["added_files"]["GUIDE.md"])
        self.assertIn("RES-LOCAL-1", cand["added_files"]["GUIDE.md"])

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_e05_linked_folder_inside_the_origin_is_not_followed(self):
        docs = self.origin / "real-docs"
        docs.mkdir()
        (docs / "HELP.md").write_text("help", encoding="utf-8")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.origin / "pack" / "docs"), str(docs)], check=True,
                       capture_output=True)
        (self.skill / "SKILL.md").write_text("[x](../../docs/HELP.md)\n", encoding="utf-8")
        f = [{"finding_id": "F", "kind": "BROKEN_RELATIVE_RESOURCE", "skill": "synth", "link": "../../docs/HELP.md",
              "reproduction": ""}]
        plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        self.assertEqual(plan["proposals"][0]["classification"], "UNSUPPORTED")

    def test_e06_skill_resolved_to_another_folder_fails_the_runtime_check(self):
        out = {"verifier": MR.VERIFIER_VERSION, "skills": {"synth": {"in_catalog": True, "located": True,
               "skill_dir": str(self.t / "project" / "synth"), "error": None,
               "links": {LINK: {"opens": True, "error": None}}}}}
        fake = mock.Mock(returncode=0, stdout=json.dumps(out), stderr="")
        with mock.patch.object(MR.subprocess, "run", return_value=fake):
            r = MR.run_hermes_verifier(self.home, {"synth": [LINK]}, sys.executable, str(ROOT),
                                       skills_root=self.home / "skills" / "claude-code-imports")
        self.assertEqual(r["status"], "FAIL")
        self.assertFalse(r["skills"]["synth"]["links"][LINK]["opens"])
        out["skills"]["synth"]["skill_dir"] = str(self.skill)
        fake.stdout = json.dumps(out)
        with mock.patch.object(MR.subprocess, "run", return_value=fake):
            r = MR.run_hermes_verifier(self.home, {"synth": [LINK]}, sys.executable, str(ROOT),
                                       skills_root=self.home / "skills" / "claude-code-imports")
        self.assertEqual(r["status"], "PASS")

    def test_e07_non_document_targets_need_a_user_decision(self):
        (self.origin / "pack" / "schema.json").write_text("{}", encoding="utf-8")
        (self.skill / "SKILL.md").write_text("[x](../../schema.json)\n", encoding="utf-8")
        f = [{"finding_id": "F", "kind": "BROKEN_RELATIVE_RESOURCE", "skill": "synth", "link": "../../schema.json",
              "reproduction": ""}]
        plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        self.assertEqual(plan["proposals"][0]["classification"], "REQUIRES_USER_DECISION")

    def test_e08_titled_and_anchored_links_are_found_and_rewritten(self):
        body = '[a](../../GUIDE.md "Guide") and [b](../../GUIDE.md#part)\n'
        self.assertEqual(MR.local_links(body), [LINK])
        (self.skill / "SKILL.md").write_text(body, encoding="utf-8")
        f = [{"finding_id": "F", "kind": "BROKEN_RELATIVE_RESOURCE", "skill": "synth", "link": LINK, "reproduction": ""}]
        plan = MR.plan_repairs(f, home=self.home, agent_category="claude-code-imports", origins=self.origins)
        self.assertEqual(plan["proposals"][0]["classification"], "DETERMINISTIC_REPAIR_AVAILABLE")
        cand = MR.build_candidate(plan, "F", home=self.home, origins=self.origins, out_dir=self.work / "c")
        text = (Path(cand["candidate_dir"]) / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(text, '[a](GUIDE.md "Guide") and [b](GUIDE.md#part)\n')

    def test_e10_install_integrity_is_not_verified_and_not_required(self):
        v = MR.evaluate_gates(install_ok=None, install_detail={}, runtime=rt(["s"], links_ok=True), static={"s": {}})
        self.assertEqual(v["gates"]["INSTALL_INTEGRITY"], "NOT_VERIFIED")
        self.assertNotIn("INSTALL_INTEGRITY", v["required"])
        self.assertEqual(v["final_gate"], "PASS")


if __name__ == "__main__":
    unittest.main()
