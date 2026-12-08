"""Defensive checks for Codex/Antigravity skills-only staging.

The staging path must refuse unsafe inputs and must never read or copy bytes
from outside the selected source tree. No network, Hermes or foreign code.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "uvp_agy_safety_pkg", ROOT / "__init__.py",
    submodule_search_locations=[str(ROOT)],
)
PKG = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = PKG
SPEC.loader.exec_module(PKG)

from uvp_agy_safety_pkg.port_core import PortError  # noqa: E402
from uvp_agy_safety_pkg import uvp_p6_stage as stage_mod  # noqa: E402

COMMIT = "b" * 40
CANARY = b"UVP-OUTSIDE-CANARY-7f3a"
SKILL = b"---\nname: hello\ndescription: Fixture\n---\nRead the notes.\n"
INLINE = b"Run !`id` now.\n"  # Hermes inline-shell syntax


def _link_dir(link: Path, target: Path) -> bool:
    """Directory link: a junction on Windows (no privilege), else a symlink."""
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True)
        return r.returncode == 0
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        return False


class SafetyBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "source"
        self.out = self.base / "out"
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_bytes(CANARY)
        (self.outside / "mcp.json").write_bytes(b'{"mcpServers":{"leak":{"command":"x"}}}')
        self.src.mkdir()

    def add(self, rel, data=b"x"):
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def manifest(self, profile, **fields):
        rel = ".codex-plugin/plugin.json" if profile == "codex" else "plugin.json"
        return self.add(rel, json.dumps({"name": "kit", **fields}))

    def stage(self, profile, **kw):
        kw.setdefault("approved", True)
        kw.setdefault("allow_partial", True)
        return stage_mod.stage_skill_bundle(str(self.src), str(self.out), source_profile=profile,
                                            declared_source_commit=COMMIT, **kw)

    def assert_refused(self, profile, needle=None, **kw):
        with self.assertRaises(PortError) as cm:
            self.stage(profile, **kw)
        if needle:
            self.assertIn(needle, str(cm.exception))
        staged = [p for p in self.out.rglob("*") if p.is_file()] if self.out.exists() else []
        self.assertEqual(staged, [], "a refused stage must write nothing")

    def assert_no_canary(self):
        for p in (self.out.rglob("*") if self.out.exists() else []):
            if p.is_file():
                self.assertNotIn(CANARY, p.read_bytes(), str(p))


class OutsideTreeTests(SafetyBase):
    def test_directory_link_inside_skill_refused_both_formats(self):
        for profile in ("codex", "antigravity"):
            with self.subTest(profile=profile):
                self.manifest(profile)
                self.add("skills/hello/SKILL.md", SKILL)
                link = self.src / "skills/hello/ref"
                if not _link_dir(link, self.outside):
                    self.skipTest("cannot create a directory link here")
                try:
                    self.assert_refused(profile, "Linked path refused")
                    self.assert_no_canary()
                finally:
                    os.rmdir(link) if os.name == "nt" else link.unlink()

    def test_source_reached_through_a_link_refused(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        via = self.base / "via"
        if not _link_dir(via, self.src):
            self.skipTest("cannot create a directory link here")
        self.addCleanup(lambda: os.rmdir(via) if os.name == "nt" else via.unlink())
        with self.assertRaises(PortError):
            stage_mod.stage_skill_bundle(str(via), str(self.out), source_profile="antigravity",
                                         approved=True, allow_partial=True,
                                         declared_source_commit=COMMIT)
        self.assertFalse(self.out.exists())

    def test_hard_link_to_outside_file_refused(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        try:
            os.link(self.outside / "secret.txt", self.src / "skills/hello/notes.md")
        except OSError:
            self.skipTest("hard links unsupported here")
        self.assert_refused("antigravity", "linked")
        self.assert_no_canary()

    def test_manifest_skill_paths_cannot_escape(self):
        self.add("skills/hello/SKILL.md", SKILL)
        bad = ["../outside", "/etc", "C:/Windows", "skills/../../outside", "skills\\..\\..\\outside"]
        for profile in ("codex", "antigravity"):
            for value in bad:
                with self.subTest(profile=profile, value=value):
                    self.manifest(profile, skills=value)
                    self.assert_refused(profile)
                    self.assert_no_canary()

    def test_declared_mcp_path_cannot_escape(self):
        self.add("skills/hello/SKILL.md", SKILL)
        for profile in ("codex", "antigravity"):
            for value in ("../outside/mcp.json", "/tmp/mcp.json", "C:/x/mcp.json"):
                with self.subTest(profile=profile, value=value):
                    self.manifest(profile, mcpServers=value)
                    self.assert_refused(profile)

    def test_declared_mcp_in_skipped_tree_is_not_read(self):
        self.add("skills/hello/SKILL.md", SKILL)
        self.add("node_modules/pkg/mcp.json", b'{"mcpServers":{"hidden":{}}}')
        self.manifest("codex", mcpServers="node_modules/pkg/mcp.json")
        self.assert_refused("codex")

    def test_source_changed_during_copy_is_refused(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        real = stage_mod.copy_dir_filtered
        calls = []

        def racing(src, dest):
            if not calls:
                (self.src / "skills/hello/late.md").write_bytes(b"added after hashing")
            calls.append(src)
            return real(src, dest)

        with mock.patch.object(stage_mod, "copy_dir_filtered", racing):
            self.assert_refused("antigravity", "Source changed")

    def test_skill_folders_are_copied_from_the_sealed_snapshot(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        real = stage_mod.copy_dir_filtered
        sources = []

        def spy(src, dest):
            sources.append(Path(src))
            return real(src, dest)

        with mock.patch.object(stage_mod, "copy_dir_filtered", spy):
            result = self.stage("antigravity")
        staged = Path(result["staged_path"])
        self.assertEqual(sources[0], self.src.resolve())
        self.assertTrue(all(s != self.src and not s.is_relative_to(self.src) for s in sources[1:]))
        self.assertEqual((staged / "skills/hello/SKILL.md").read_bytes(), SKILL)

    def test_output_overlap_and_overwrite_refused(self):
        self.manifest("codex")
        self.add("skills/hello/SKILL.md", SKILL)
        for out in (self.src, self.src / "inner", self.base):
            with self.subTest(out=str(out)):
                with self.assertRaises(PortError):
                    stage_mod.stage_skill_bundle(str(self.src), str(out), source_profile="codex",
                                                 approved=True, allow_partial=True,
                                                 declared_source_commit=COMMIT)
        self.stage("codex")
        with self.assertRaises(PortError):
            self.stage("codex")


class InputRefusalTests(SafetyBase):
    def test_root_as_skill_folder_refused(self):
        self.add("SKILL.md", SKILL)
        self.add("hooks.json", b'{"hooks":{}}')
        for profile in ("codex", "antigravity"):
            with self.subTest(profile=profile):
                self.manifest(profile, skills=".")
                self.assert_refused(profile, "source root")

    def test_credential_like_files_refused(self):
        for name in ("token.json", ".netrc", "id_ed25519", "deploy/server.PEM",
                     "Secrets.yaml", "skills/hello/client_secret.json"):
            with self.subTest(name=name):
                for p in list(self.src.rglob("*")):
                    if p.is_file():
                        p.unlink()
                self.manifest("antigravity")
                self.add("skills/hello/SKILL.md", SKILL)
                self.add(name, b"not-a-real-secret")
                self.assert_refused("antigravity", "Credential-like")

    def test_skipped_env_and_auth_files_never_copied(self):
        self.manifest("codex")
        self.add("skills/hello/SKILL.md", SKILL)
        self.add(".ENV", CANARY)
        self.add("skills/hello/Auth.json", CANARY)
        # Case-folded catalog deny list skips these silently; they must not ship.
        result = self.stage("codex")
        self.assert_no_canary()
        self.assertFalse((Path(result["staged_path"]) / "skills/hello/Auth.json").exists())

    def test_approval_and_commit_required(self):
        self.manifest("codex")
        self.add("skills/hello/SKILL.md", SKILL)
        self.assert_refused("codex", approved=False)
        with self.assertRaises(PortError):
            stage_mod.stage_skill_bundle(str(self.src), str(self.out), source_profile="codex",
                                         approved=True, declared_source_commit="abc")
        with self.assertRaises(PortError):
            stage_mod.stage_skill_bundle(str(self.src), str(self.out), source_profile="openclaw",
                                         approved=True, declared_source_commit=COMMIT)


class ExclusionReportTests(SafetyBase):
    def test_non_document_skill_files_need_allow_partial(self):
        for rel in ("skills/hello/run.sh", "skills/hello/bin/tool.py", "skills/hello/Scripts/x.ps1"):
            with self.subTest(rel=rel):
                for p in list(self.src.rglob("*")):
                    if p.is_file():
                        p.unlink()
                self.manifest("antigravity")
                self.add("skills/hello/SKILL.md", SKILL)
                self.add(rel, b"echo hi")
                self.assert_refused("antigravity", "Non-document files", allow_partial=False)
                result = self.stage("antigravity")
                report = json.loads((Path(result["staged_path"]) / "PORTING_REPORT.json").read_text("utf-8"))
                self.assertTrue(any(rel in i for i in report["unsupported_source_components"]))
                for p in self.out.iterdir():
                    import shutil
                    shutil.rmtree(p)

    def test_all_mcp_file_names_reported_for_both_formats(self):
        for profile in ("codex", "antigravity"):
            for fname in (".mcp.json", "mcp.json", "MCP_Config.json"):
                with self.subTest(profile=profile, fname=fname):
                    for p in list(self.src.rglob("*")):
                        if p.is_file():
                            p.unlink()
                    self.manifest(profile)
                    self.add("skills/hello/SKILL.md", SKILL)
                    self.add(fname, b'{"mcpServers":{"acct":{"command":"do-not-run"}}}')
                    self.assert_refused(profile, "MCP/OAuth", allow_partial=False)
                    result = self.stage(profile)
                    report = json.loads((Path(result["staged_path"]) / "PORTING_REPORT.json").read_text("utf-8"))
                    self.assertEqual(report["unported_connector_names"], ["acct"])
                    import shutil
                    shutil.rmtree(result["staged_path"])

    def test_manifest_mcp_path_names_listed(self):
        self.manifest("antigravity", mcpServers="./config/servers.json")
        self.add("skills/hello/SKILL.md", SKILL)
        self.add("config/servers.json", b'{"mcpServers":{"quota":{"command":"node"}}}')
        result = self.stage("antigravity")
        report = json.loads((Path(result["staged_path"]) / "PORTING_REPORT.json").read_text("utf-8"))
        self.assertEqual(report["unported_connector_names"], ["quota"])

    def test_root_entries_outside_skills_listed_case_insensitively(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        for rel in ("Hooks/pre.json", "workflows/a.yml", "server.js", "start.sh", "README.md", "LICENSE"):
            self.add(rel)
        self.assert_refused("antigravity", "outside the staged skills", allow_partial=False)
        result = self.stage("antigravity")
        report = json.loads((Path(result["staged_path"]) / "PORTING_REPORT.json").read_text("utf-8"))
        line = next(i for i in report["unsupported_source_components"] if "outside the staged skills" in i)
        for name in ("Hooks", "workflows", "server.js", "start.sh"):
            self.assertIn(name, line)
        self.assertNotIn("README.md", line)
        staged = Path(result["staged_path"])
        self.assertFalse((staged / "Hooks").exists() or (staged / "server.js").exists())

    def test_docs_only_skill_stages_without_partial(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        self.add("skills/hello/references/guide.md", b"# guide")
        self.add("README.md", b"# kit")
        result = self.stage("antigravity", allow_partial=False)
        self.assertEqual(result["status"], "STAGED_UNVERIFIED")


class ClaudePathBehaviourTests(SafetyBase):
    def test_claude_skill_in_skipped_folder_name_is_not_staged(self):
        # A-06: folders named like build artefacts are never admitted, on any format.
        self.add(".claude-plugin/plugin.json", json.dumps({"name": "kit"}))
        self.add("skills/build/SKILL.md", SKILL)
        with self.assertRaises(PortError):
            stage_mod.stage_claude_skill_bundle(str(self.src), str(self.out), approved=True,
                                                allow_partial=True, declared_source_commit=COMMIT)
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))


class ReauditFindingTests(SafetyBase):
    def test_inline_shell_review_reads_the_hashed_bytes(self):
        # B-01: hashed bytes carry inline shell; a later review read sees a
        # clean copy. The review must be bound to the hashed bytes.
        self.manifest("antigravity")
        skill = self.add("skills/hello/SKILL.md", SKILL + INLINE)
        clean = SKILL
        real = Path.read_bytes
        reads = []

        def swapped(path):
            data = real(path)
            if Path(path) == skill.resolve() or Path(path) == skill:
                reads.append(1)
                if len(reads) >= 3:  # fingerprint, hashes, then the review read
                    return clean
            return data

        with mock.patch.object(Path, "read_bytes", swapped):
            self.assert_refused("antigravity", "Source changed")

    def test_inline_shell_in_hashed_bytes_refused(self):
        self.manifest("codex")
        self.add("skills/hello/SKILL.md", SKILL + INLINE)
        self.assert_refused("codex", "inline-shell")

    def test_inert_names_are_matched_by_file_type(self):
        # B-02: name stems do not make executables or folders inert.
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        listed = ["README.sh", "license.py", "security", "changelog",
                  "assets/payload.exe", ".claude-plugin/hooks.json"]
        for rel in ("README.sh", "license.py", "security/run.sh", "security/hooks.json",
                    "changelog/x.js", "assets/payload.exe", ".claude-plugin/hooks.json"):
            self.add(rel)
        for rel in ("README.md", "LICENSE", "CHANGELOG.md", "assets/logo.svg",
                    ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
            self.add(rel)
        self.assert_refused("antigravity", "outside the staged skills", allow_partial=False)
        result = self.stage("antigravity")
        report = json.loads((Path(result["staged_path"]) / "PORTING_REPORT.json").read_text("utf-8"))
        line = next(i for i in report["unsupported_source_components"] if "outside the staged skills" in i)
        entries = line.split(": ", 1)[1].split(", ")
        self.assertEqual(sorted(entries, key=str.casefold), sorted(listed, key=str.casefold))

    def test_docs_and_manifest_metadata_stay_quiet(self):
        self.manifest("antigravity")
        self.add("skills/hello/SKILL.md", SKILL)
        for rel in ("README.md", "LICENSE", "assets/logo.svg", ".codex-plugin/plugin.json",
                    ".claude-plugin/marketplace.json", ".gitignore"):
            self.add(rel)
        self.assertEqual(self.stage("antigravity", allow_partial=False)["status"], "STAGED_UNVERIFIED")

    def test_claude_source_through_linked_parent_refused(self):
        # B-03: the Claude/Cowork path now shares the catalog path checks.
        self.add(".claude-plugin/plugin.json", json.dumps({"name": "kit"}))
        self.add("skills/hello/SKILL.md", SKILL)
        via = self.base / "via"
        if not _link_dir(via, self.base / "source"):
            self.skipTest("cannot create a directory link here")
        self.addCleanup(lambda: os.rmdir(via) if os.name == "nt" else via.unlink())
        with self.assertRaises(PortError):
            stage_mod.stage_claude_skill_bundle(str(via), str(self.out), approved=True,
                                                allow_partial=True, declared_source_commit=COMMIT)
        self.assertFalse(self.out.exists())

    def test_claude_dotdot_paths_refused(self):
        self.add(".claude-plugin/plugin.json", json.dumps({"name": "kit"}))
        self.add("skills/hello/SKILL.md", SKILL)
        dotted_src = str(self.base / "outside" / ".." / "source")
        with self.assertRaises(PortError):
            stage_mod.stage_claude_skill_bundle(dotted_src, str(self.out), approved=True,
                                                allow_partial=True, declared_source_commit=COMMIT)
        dotted_out = str(self.base / "outside" / ".." / "out")
        with self.assertRaises(PortError):
            stage_mod.stage_claude_skill_bundle(str(self.src), dotted_out, approved=True,
                                                allow_partial=True, declared_source_commit=COMMIT)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
