"""Hermes Universal Plugin Port: explicit URL slash-command and tool surface."""
import json
from pathlib import Path

from .port_core import analyze, stage, fetch_github, parse_github_url, PortError
from .uvp_storage import StorageError, plugin_subdir


def _tool_output(subdirectory: str) -> str:
    try:
        return str(plugin_subdir(subdirectory))
    except (ImportError, OSError, StorageError) as exc:
        raise PortError('Tool output must stay inside Universal Plugin Port data storage') from exc


def register(ctx):
    def response(fn):
        def wrap(args: dict, **kwargs):
            try:
                return json.dumps(fn(args or {}), ensure_ascii=False)
            except PortError as exc:
                return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
            except Exception:
                return json.dumps({"ok":False, "error":"Port failed unexpectedly; no installation was performed"})
        return wrap

    @response
    def probe(args):
        return analyze(args.get('source', ''))

    @response
    def fetch(args):
        if 'output_dir' in args:
            raise PortError('port_fetch uses the active profile’s plugin data directory')
        url = args.get('url', '')
        parse_github_url(url)
        try:
            choice = ctx.ask_choice(
                'Allow Universal Plugin Port to download this public GitHub source into plugin storage? '
                'The source will be pinned to a commit. Requested URL: ' + json.dumps(url),
                [{'value': 'deny', 'label': 'Do not download'},
                 {'value': 'approve', 'label': 'Download source'}],
            )
        except Exception:
            choice = None
        if choice != 'approve':
            raise PortError('Fetch requires interactive approval. If unavailable, run /universal-port <GitHub URL> yourself.')
        return fetch_github(url, _tool_output('sources'), approved=True)

    @response
    def build(args):
        if 'output_dir' in args:
            raise PortError('port_stage uses the active profile’s plugin data directory')
        if 'run_foreign_code' in args:
            raise PortError('Foreign JavaScript inspection requires the /universal-port inspect-openclaw command')
        if 'approved' in args:
            raise PortError('Staging approval must come from Hermes operator interaction')
        source = args.get('source')
        allow_partial = args.get('allow_partial', False)
        if (not isinstance(source, str) or source.startswith(('//', '\\\\'))
                or not Path(source).is_absolute() or type(allow_partial) is not bool):
            raise PortError('Provide an absolute local source path and a boolean allow_partial value')
        plan = analyze(source)
        if plan['blockers']:
            raise PortError('Static blockers: ' + '; '.join(plan['blockers']))
        if plan['profile'] == 'openclaw':
            raise PortError('Foreign JavaScript inspection requires the /universal-port inspect-openclaw command')
        if plan['issues'] and not allow_partial:
            raise PortError('Review the unsupported components before requesting a partial stage')
        question = (
            'Stage this local source into the active profile’s plugin data without installing it? '
            'Source: ' + json.dumps(plan['source'])
        )
        if allow_partial:
            question += ' | Allow partial staging. Unsupported components: ' + json.dumps(plan['issues'])
        try:
            choice = ctx.ask_choice(question, [
                {'value': 'deny', 'label': 'Do not stage'},
                {'value': 'approve', 'label': 'Stage package'},
            ])
        except Exception:
            choice = None
        if choice != 'approve':
            raise PortError('Stage requires fresh interactive approval. Use the operator workflow if unavailable.')
        return stage(plan['source'], _tool_output('staged'), approved=True, allow_partial=allow_partial,
                     expected_source_sha256=plan['fingerprint_sha256'])

    from .port_flow import command as run_slash_command
    ctx.register_command(
        'universal-port',
        handler=lambda raw: run_slash_command(ctx, raw),
        description='Fetch, model-adapt and verify a user-specified GitHub plugin for Hermes',
        args_hint='<GitHub URL>',
    )

    ctx.register_tool(name='port_probe', toolset='universal_port', schema={
        'name':'port_probe',
        'description':'Analyze a local Codex, Claude Code or OpenClaw plugin without running its code or installing anything. User must provide source folder; results are untrusted and require review.',
        'parameters':{'type':'object','properties':{
            'source':{'type':'string','description':'Absolute path to user-named local plugin directory'}},'required':['source']}}, handler=probe)
    ctx.register_tool(name='port_fetch', toolset='universal_port', schema={
        'name':'port_fetch',
        'description':'Ask the user through Hermes before downloading a public GitHub source at a pinned commit into the active profile’s plugin data. Requires an interactive approval surface.',
        'parameters':{'type':'object','properties':{
            'url':{'type':'string','description':'Public github.com repository URL or exact /tree/<SHA>/path'}},
            'required':['url'],'additionalProperties':False}}, handler=fetch)
    ctx.register_tool(name='port_stage', toolset='universal_port', schema={
        'name':'port_stage',
        'description':'Request fresh Hermes operator approval to stage a portable package in the active profile’s plugin data. This tool cannot execute foreign JavaScript, install, or enable a package.',
        'parameters':{'type':'object','properties':{
            'source':{'type':'string','description':'Local plugin root already analyzed by port_probe'},
            'allow_partial':{'type':'boolean','description':'Request approval for a partial port with unsupported components disclosed'}},
            'required':['source'],'additionalProperties':False}}, handler=build)

    # Route and candidate discovery remain preview-only. P5 exposes one
    # explicitly operator-approved, default-disabled Hermes CLI arXiv action.
    from .uvp_plugin_router import register_router
    register_router(ctx)
