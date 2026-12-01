"""Regression coverage for Hermes model tools and operator-only JS inspection."""
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'uvp_model_tools_test_pkg', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)],
)
PKG = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = PKG
SPEC.loader.exec_module(PKG)
from uvp_model_tools_test_pkg import port_core as CORE, port_flow as FLOW


class Host:
    def __init__(self):
        self.tools = {}
        self.commands = {}
        self.ask_choice = Mock(return_value=None)

    def register_tool(self, name, **tool):
        self.tools[name] = tool

    def session_surface(self):
        return 'cli'

    def register_command(self, name, **command):
        self.commands[name] = command['handler']

    def call_tool(self, name, **args):
        return json.loads(self.tools[name]['handler'](args))


class ModelToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.storage = self.home / 'plugin-data' / 'universal-plugin-port'
        self.storage.mkdir(parents=True)
        self.plugin_data_dir = Mock(return_value=self.storage)
        modules = patch.dict(sys.modules, {
            'hermes_constants': SimpleNamespace(get_hermes_home=lambda: self.home),
            'plugins.plugin_storage': SimpleNamespace(plugin_data_dir=self.plugin_data_dir),
        })
        modules.start()
        self.addCleanup(modules.stop)
        self.host = Host()
        PKG.register(self.host)
        self.url = 'https://github.com/example/plugin/tree/' + 'a' * 40

    def test_fetch_cannot_use_model_flag_instead_of_approval(self):
        with patch.object(PKG, 'fetch_github') as fetch:
            for choice in (None, 'deny', True, 'anything else'):
                with self.subTest(choice=choice):
                    self.host.ask_choice.return_value = choice
                    self.assertFalse(self.host.call_tool('port_fetch', url=self.url, approved=True)['ok'])
            self.host.ask_choice.side_effect = RuntimeError('No approval transport')
            self.assertFalse(self.host.call_tool('port_fetch', url=self.url, approved=True)['ok'])
            del self.host.ask_choice
            self.assertFalse(self.host.call_tool('port_fetch', url=self.url, approved=True)['ok'])
        fetch.assert_not_called()
        self.plugin_data_dir.assert_not_called()

    def test_fetch_asks_about_exact_url_before_calling_fetch(self):
        self.host.ask_choice.return_value = 'approve'

        def fetch(url, output, *, approved):
            self.host.ask_choice.assert_called_once()
            self.assertIn(self.url, self.host.ask_choice.call_args.args[0])
            self.assertEqual(url, self.url)
            self.assertEqual(Path(output), self.storage / 'sources')
            self.assertIs(approved, True)
            return {'ok': True}

        with patch.object(PKG, 'fetch_github', side_effect=fetch):
            self.assertTrue(self.host.call_tool('port_fetch', url=self.url)['ok'])
        self.plugin_data_dir.assert_called_once_with('universal-plugin-port')

    def test_invalid_url_never_reaches_approval_or_network(self):
        with patch.object(PKG, 'fetch_github') as fetch:
            result = self.host.call_tool('port_fetch', url=self.url + '\napprove')
        self.assertFalse(result['ok'])
        self.host.ask_choice.assert_not_called()
        fetch.assert_not_called()

    def test_tools_reject_caller_selected_install_path(self):
        plugin_root = str(self.home / 'plugins')
        self.host.ask_choice.return_value = 'approve'
        with patch.object(PKG, 'fetch_github') as fetch, patch.object(PKG, 'stage') as stage:
            self.assertFalse(self.host.call_tool('port_fetch', url=self.url, output_dir=plugin_root)['ok'])
            self.assertFalse(self.host.call_tool(
                'port_stage', source=str(ROOT / 'examples' / 'codex-sample'),
                output_dir=plugin_root,
            )['ok'])
        fetch.assert_not_called()
        stage.assert_not_called()
        self.host.ask_choice.assert_not_called()

    def test_linked_storage_cannot_redirect_writes_to_plugin_install_dir(self):
        outside = self.home / 'plugins'
        outside.mkdir()
        try:
            for name in ('sources', 'staged'):
                (self.storage / name).symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Directory symlinks unavailable')
        self.host.ask_choice.return_value = 'approve'
        with patch.object(PKG, 'fetch_github') as fetch, patch.object(PKG, 'stage') as stage:
            self.assertFalse(self.host.call_tool('port_fetch', url=self.url)['ok'])
            self.assertFalse(self.host.call_tool(
                'port_stage', source=str(ROOT / 'examples' / 'codex-sample'), allow_partial=True,
            )['ok'])
        fetch.assert_not_called()
        stage.assert_not_called()
        self.plugin_data_dir.return_value = self.storage / 'sources'
        with patch.object(PKG, 'fetch_github') as fetch:
            self.assertFalse(self.host.call_tool('port_fetch', url=self.url)['ok'])
        fetch.assert_not_called()

    def test_portable_stage_remains_available_only_in_profile_storage(self):
        self.host.ask_choice.return_value = 'approve'
        result = self.host.call_tool('port_stage', source=str(ROOT / 'examples' / 'codex-sample'),
                                     allow_partial=True)
        self.assertTrue(result['ok'], result)
        self.assertEqual(Path(result['staged_path']).parent, self.storage / 'staged')
        self.assertFalse((self.home / 'plugins').exists())
        self.assertEqual(self.host.ask_choice.call_count, 2)
        question = self.host.ask_choice.call_args.args[0]
        self.assertIn(json.dumps(str(ROOT / 'examples' / 'codex-sample')), question)
        self.assertIn('Unsupported components:', question)

    def test_stage_model_cannot_authorize_its_own_request(self):
        args = {'source': str(ROOT / 'examples' / 'codex-sample'), 'allow_partial': True}
        with patch.object(PKG, 'stage') as stage:
            self.host.ask_choice.return_value = 'approve'
            self.assertFalse(self.host.call_tool('port_stage', approved=True, **args)['ok'])
            self.host.ask_choice.assert_not_called()
            for response in (None, 'deny', '', 'cancel', True, {'choice': 'approve'}):
                with self.subTest(response=response):
                    self.host.ask_choice.return_value = response
                    self.assertFalse(self.host.call_tool('port_stage', **args)['ok'])
            self.host.ask_choice.side_effect = TimeoutError()
            self.assertFalse(self.host.call_tool('port_stage', **args)['ok'])
            del self.host.ask_choice
            self.assertFalse(self.host.call_tool('port_stage', **args)['ok'])
            stage.assert_not_called()
        self.plugin_data_dir.assert_not_called()
        self.assertFalse((self.storage / 'staged').exists())

    def test_source_changed_while_asking_for_approval_is_not_staged(self):
        source = self.home / 'portable-source'
        shutil.copytree(ROOT / 'examples' / 'codex-sample', source)

        def approve(question, _choices):
            if 'SHA-256' in question:
                (source / 'after-approval-prompt.txt').write_text('new source content', encoding='utf-8')
            return 'approve'

        self.host.ask_choice.side_effect = approve
        result = self.host.call_tool('port_stage', source=str(source), allow_partial=True)
        self.assertFalse(result['ok'], result)
        self.assertIn('source changed', result['error'])
        self.assertFalse((self.storage / 'staged').exists())

    def test_network_share_source_is_refused_before_probe_or_approval(self):
        with patch.object(PKG, 'analyze') as analyze:
            for source in (r'\\\\example.invalid\share\plugin', '//example.invalid/share/plugin'):
                self.assertFalse(self.host.call_tool('port_stage', source=source)['ok'])
            analyze.assert_not_called()
        self.host.ask_choice.assert_not_called()

    def test_both_source_tools_reject_unsafe_spellings_before_filesystem_access(self):
        invalid = ("relative", r"C:relative", r"\\example.invalid\share\plugin",
                   r"\\?\C:\folder\plugin", r"\\.\C:\folder", "//example.invalid/share/plugin",
                   str(self.home / "unrelated" / ".." / "source"))
        with patch.object(PKG, 'analyze') as analyze, patch.object(Path, 'lstat') as lstat, \
                patch.object(Path, 'resolve') as resolve:
            for tool in ('port_probe', 'port_stage'):
                for source in invalid:
                    with self.subTest(tool=tool, source=source):
                        self.assertFalse(self.host.call_tool(tool, source=source)['ok'])
        self.host.ask_choice.assert_not_called()
        analyze.assert_not_called()
        lstat.assert_not_called()
        resolve.assert_not_called()

    def test_unanswered_inspection_approval_denies_before_fs_and_model_metadata(self):
        source = str(self.home / 'unrelated')
        with patch.object(PKG, 'analyze') as analyze, patch.object(Path, 'lstat') as lstat:
            for tool in ('port_probe', 'port_stage'):
                with self.subTest(tool=tool):
                    result = self.host.call_tool(tool, source=source)
                    self.assertFalse(result['ok'])
                    self.assertNotIn('skills', result)
        analyze.assert_not_called()
        lstat.assert_not_called()
        self.assertEqual(self.host.ask_choice.call_count, 2)

    def test_approved_probe_and_local_operator_command_preserve_static_inspection(self):
        source = str(ROOT / 'examples' / 'codex-sample')
        self.host.ask_choice.return_value = 'approve'
        result = self.host.call_tool('port_probe', source=source)
        self.assertEqual(result['profile'], 'codex')
        self.assertIn(json.dumps(source), self.host.ask_choice.call_args.args[0])
        self.host.ask_choice.reset_mock()
        result = json.loads(self.host.commands['universal-port']('probe-local ' + source))
        self.assertEqual(result['profile'], 'codex')
        self.host.ask_choice.assert_not_called()

    def test_openclaw_never_reaches_node_through_model_tool(self):
        source = str(ROOT / 'examples' / 'openclaw-sample')
        self.host.ask_choice.return_value = 'approve'
        with patch.object(CORE, 'invoke_node') as node:
            for args in ({}, {'run_foreign_code': True}):
                with self.subTest(args=args):
                    result = self.host.call_tool('port_stage', source=source,
                                                 allow_partial=True, **args)
                    self.assertFalse(result['ok'])
        node.assert_not_called()
        self.host.ask_choice.assert_called_once()
        self.assertFalse((self.storage / 'staged').exists())
        fetch_fields = self.host.tools['port_fetch']['schema']['parameters']['properties']
        stage_fields = self.host.tools['port_stage']['schema']['parameters']['properties']
        self.assertEqual(set(fetch_fields), {'url'})
        self.assertEqual(set(stage_fields), {'source', 'allow_partial'})

    def test_slash_inspection_requires_fresh_choice_bound_to_pinned_source(self):
        root = self.storage / 'runs'
        run_id = '0123456789ab'
        source = root / run_id / 'sources' / 'openclaw-sample'

        def fetch(*args, **kwargs):
            shutil.copytree(ROOT / 'examples' / 'openclaw-sample', source)
            return {'source_path': str(source), 'commit_sha': 'a' * 40}

        command = self.host.commands['universal-port']
        with patch.object(FLOW, '_work_root', return_value=root), patch.object(CORE, 'invoke_node') as node:
            with patch.object(FLOW, 'fetch_github', side_effect=fetch):
                result = FLOW.run_url(self.host, self.url, run_id=run_id)
            self.assertEqual(result['status'], 'FOREIGN_RUNTIME_APPROVAL_REQUIRED')
            self.host.ask_choice.assert_not_called()
            node.assert_not_called()
            self.assertIn('requires fresh interactive approval', command('inspect-openclaw ' + run_id))
            node.assert_not_called()

            self.host.ask_choice.return_value = 'approve'
            node.return_value = {
                'tools': [{'name': 'sample', 'parameters': {'type': 'object'}}],
            }
            report = json.loads(command('inspect-openclaw ' + run_id))
            self.assertTrue(report['ok'])
            self.assertTrue(Path(report['staged_path']).is_relative_to(root))
            self.assertFalse((self.home / 'plugins').exists())
            question = self.host.ask_choice.call_args.args[0]
            self.assertIn('example/plugin', question)
            self.assertIn('a' * 40, question)
            self.assertIn(CORE.openclaw_entry(source).name, question)
            fingerprint = CORE.analyze(str(source))['fingerprint_sha256']
            self.assertIn(fingerprint, question)
            self.assertNotEqual(node.call_args.args[2], CORE.openclaw_entry(source))
            provenance = json.loads(Path(report['report_path']).read_text(encoding='utf-8'))
            self.assertEqual(provenance['source_sha256'], fingerprint)
            self.assertEqual(provenance['source'], str(source))
            node.assert_called_once()

    def test_high_risk_commands_refuse_unknown_or_remote_sessions_before_work(self):
        command = self.host.commands['universal-port']
        self.host.ask_choice.return_value = 'approve'
        with patch.object(FLOW, '_checked_run_source') as openclaw, \
                patch.object(FLOW, 'install_validated') as install, \
                patch.object(FLOW, 'run_url') as launch, patch.object(FLOW, '_work_root') as storage:
            for surface in ('telegram', 'local', '', None):
                self.host.session_surface = lambda: surface
                for request in ('inspect-openclaw ' + 'a' * 12, 'install ' + 'a' * 12 + ' --confirm',
                                self.url, 'resume ' + 'a' * 12):
                    self.assertIn('local Hermes', command(request))
        for side_effect in (openclaw, install, launch, storage, self.host.ask_choice):
            side_effect.assert_not_called()
