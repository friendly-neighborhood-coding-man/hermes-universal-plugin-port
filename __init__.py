"""Hermes Universal Plugin Port: explicit URL slash-command and tool surface."""
import json
from pathlib import Path

from .port_core import analyze, stage, fetch_github, parse_github_url, PortError


def _tool_output(subdirectory: str) -> str:
    from plugins.plugin_storage import plugin_data_dir

    root = Path(plugin_data_dir('universal-plugin-port'))
    resolved_root = root.resolve()
    # Resolve the profile itself, while requiring its storage folders to stay in place.
    expected_root = root.parent.parent.resolve() / root.parent.name / root.name
    output = (root / subdirectory).resolve()
    if resolved_root != expected_root or not output.is_relative_to(resolved_root) or output == resolved_root:
        raise PortError('Tool output must stay inside Universal Plugin Port data storage')
    return str(output)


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
        return stage(args.get('source', ''), _tool_output('staged'),
                     approved=args.get('approved', False),
                     allow_partial=args.get('allow_partial', False))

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
        'description':'Stage a portable package in the active profile’s plugin data after the user requests porting. This tool cannot execute foreign JavaScript or install or enable the package. Ask the user to review unsupported components before accepting a partial port.',
        'parameters':{'type':'object','properties':{
            'source':{'type':'string','description':'Local plugin root already analyzed by port_probe'},
            'approved':{'type':'boolean','description':'True only if user requested this particular plugin be ported'},
            'allow_partial':{'type':'boolean','description':'User accepted explicitly listed unsupported original capabilities'}},
            'required':['source','approved'],'additionalProperties':False}}, handler=build)

    # Route and candidate discovery remain preview-only. P5 exposes one
    # explicitly operator-approved, default-disabled Hermes CLI arXiv action.
    from .uvp_plugin_router import register_router
    register_router(ctx)
