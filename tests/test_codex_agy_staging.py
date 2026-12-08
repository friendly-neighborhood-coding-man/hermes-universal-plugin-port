"""Offline Codex and Antigravity format smoke tests through the operator CLI."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class SkillsOnlyCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.src, self.out = base / "source", base / "out"
        self.src.mkdir()

    def add(self, path, content):
        file = self.src / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return file

    def manifest(self, path, **fields):
        return self.add(path, json.dumps({"name": "sample-kit", **fields}))

    def skill(self, folder):
        name = folder.rsplit("/", 1)[-1]
        return self.add(folder + "/SKILL.md",
                        f"---\r\nname: {name}\r\ndescription: Fixture\r\n---\r\nRead the notes.\r\n")

    def cli(self, profile, *flags):
        p = subprocess.run([sys.executable, str(REPO / "port_cli.py"), "stage-skills",
                            str(self.src), str(self.out), "--source-format", profile,
                            "--commit", "a" * 40, *flags],
                           capture_output=True, text=True, check=False)
        return p.returncode, json.loads(p.stdout)

    def report(self, result):
        target = Path(result["staged_path"])
        return target, json.loads((target / "PORTING_REPORT.json").read_text(encoding="utf-8"))

    def test_codex_explicit_profile_and_mcp_hook_exclusions(self):
        self.manifest(".codex-plugin/plugin.json", skills="./custom", mcpServers="./unread.json")
        self.manifest(".claude-plugin/plugin.json", name="not-codex")
        source = self.skill("custom/summarize")
        self.add("hooks/hooks.json", '{"hooks":{}}')
        self.add(".mcp.json", '{"mcpServers":{"test":{"command":"do-not-run"}}}')
        before = source.read_bytes()
        self.assertEqual(self.cli("codex")[0], 1)
        self.assertEqual(self.cli("codex", "--approve")[0], 1)
        self.assertFalse(self.out.exists())
        rc, result = self.cli("codex", "--approve", "--allow-partial")
        self.assertEqual(rc, 0, result)
        target, report = self.report(result)
        self.assertEqual(report["source_profile"], "codex")
        self.assertEqual(report["registered_skill_names"], ["summarize"])
        self.assertEqual(report["unported_connector_names"], ["test"])
        self.assertTrue(any("hooks" in i for i in report["unsupported_source_components"]))
        self.assertFalse(report["installation_performed"])
        self.assertFalse(report["runtime_execution_performed"])
        for f in [target / "mcp.json", target / "hooks", target / "mcp_config.json"]:
            self.assertFalse(f.exists())
        for f in [source, target / "skills/summarize/SKILL.md",
                  target / "original/custom/summarize/SKILL.md"]:
            self.assertEqual(f.read_bytes(), before)

    def test_agy_hidden_manifest_precedes_root_and_extras_are_additive(self):
        self.manifest("plugin.json", name="shadowed", skills="other")
        self.manifest(".antigravity-plugin/plugin.json", skills=["./extra", "./skills"])
        self.skill("skills/main-doc")
        self.skill("extra/extra-doc")
        self.skill("other/not-selected")
        self.add("hooks.json", '{"hooks":{}}')
        self.add("mcp_config.json", '{"mcpServers":{"accounts":{"command":"do-not-run"}}}')
        self.add("rules/example.md", "Unported rule")
        rc, result = self.cli("antigravity", "--approve", "--allow-partial")
        self.assertEqual(rc, 0, result)
        target, report = self.report(result)
        self.assertEqual(report["source_name"], "sample-kit")
        self.assertEqual(report["registered_skill_names"], ["main-doc", "extra-doc"])
        self.assertEqual(report["unported_connector_names"], ["accounts"])
        self.assertFalse((target / "rules").exists())
        self.assertFalse((target / "hooks.json").exists())

    def test_agy_root_manifest_standalone(self):
        self.manifest("plugin.json")
        self.skill("skills/hello")
        rc, result = self.cli("antigravity", "--approve")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["status"], "STAGED_UNVERIFIED")
        self.assertEqual(self.cli("antigravity", "--approve")[0], 1)

    def test_manifest_and_duplicate_skill_guards(self):
        self.manifest(".claude-plugin/plugin.json")
        self.skill("skills/hello")
        self.assertEqual(self.cli("codex", "--approve")[0], 1)
        self.assertEqual(self.cli("antigravity", "--approve")[0], 1)
        self.manifest("plugin.json", skills="./extra")
        self.skill("extra/hello")
        rc, result = self.cli("antigravity", "--approve")
        self.assertEqual(rc, 1)
        self.assertIn("Duplicate", result["error"])
        self.assertFalse(self.out.exists())
