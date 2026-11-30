"""Regression coverage for filesystem boundaries shared by the profile features."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("uvp_storage_test", ROOT / "uvp_storage.py")
STORAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STORAGE)


class TestProfileStorage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "active"
        self.home.mkdir()
        self.outside = self.home.with_name("other-profile")
        self.outside.mkdir()

        def plugin_data_dir(name):
            path = self.home / "plugin-data" / name
            path.mkdir(parents=True, exist_ok=True)
            return path

        self.storage_api = Mock(side_effect=plugin_data_dir)
        modules = patch.dict(sys.modules, {
            "hermes_constants": SimpleNamespace(get_hermes_home=lambda: self.home),
            "plugins.plugin_storage": SimpleNamespace(plugin_data_dir=self.storage_api),
        })
        modules.start()
        self.addCleanup(modules.stop)

    def test_untrusted_paths_are_rejected_before_creating_storage(self):
        for name in ("..", "../outside", r"..\outside", "/absolute", "D:drive"):
            with self.subTest(name=name), self.assertRaises(STORAGE.StorageError):
                STORAGE.plugin_subdir(name)
        self.storage_api.assert_not_called()

    def test_plugin_data_symlink_is_rejected_before_api_can_follow_it(self):
        link = self.home / "plugin-data"
        try:
            link.symlink_to(self.outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Directory symlinks unavailable")
        with self.assertRaises(STORAGE.StorageError):
            STORAGE.plugin_subdir("uvp-data")
        self.storage_api.assert_not_called()
        self.assertEqual(list(self.outside.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows junctions only")
    def test_plugin_data_junction_is_rejected_before_api_can_follow_it(self):
        link = self.home / "plugin-data"
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(self.outside)],
            capture_output=True, check=False,
        )
        if result.returncode:
            self.skipTest(f"Directory junction creation unavailable ({result.returncode})")
        self.addCleanup(os.rmdir, link)
        with self.assertRaises(STORAGE.StorageError):
            STORAGE.plugin_subdir("uvp-evidence")
        self.storage_api.assert_not_called()
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_profile_switch_selects_separate_storage_without_caching(self):
        first = STORAGE.plugin_subdir("uvp-data")
        self.home = self.outside
        second = STORAGE.plugin_subdir("uvp-data")
        self.assertNotEqual(first, second)
        self.assertTrue(second.is_relative_to(self.outside))
        self.assertEqual(self.storage_api.call_count, 2)
