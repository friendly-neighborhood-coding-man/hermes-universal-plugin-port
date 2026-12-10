"""Hermes Universal Plugin Port: explicit URL slash-command and tool surface."""
import json
from .port_core import analyze, stage, fetch_github, local_source_path, parse_github_url, PortError
from .uvp_storage import StorageError, plugin_subdir


def _tool_output(subdirectory: str) -> str:
    try:
        return str(plugin_subdir(subdirectory))
    except (ImportError, OSError, StorageError) as exc:
        raise PortError('Tool output must stay inside Universal Plugin Port data storage') from exc


def register(ctx):
    def require_choice(question, approve_label, error):
        try:
            choice = ctx.ask_choice(question, [
                {'value': 'deny', 'label': 'Cancel'},
                {'value': 'approve', 'label': approve_label},
            ])
        except Exception:
            choice = None
        if choice != 'approve':
            raise PortError(error)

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
        source = args.get('source', '')
        local_source_path(source)
        require_choice(
            'Inspect this local plugin and return its metadata to the model? Source: ' + json.dumps(source),
            'Inspect local source',
            'Probe requires fresh interactive approval. Use an interactive approval surface or the standalone guided workflow.',
        )
        return analyze(source)

    @response
    def fetch(args):
        if 'output_dir' in args:
            raise PortError('port_fetch uses the active profile’s plugin data directory')
        url = args.get('url', '')
        parse_github_url(url)
        require_choice(
            'Allow Universal Plugin Port to download this public GitHub source into plugin storage? '
            'The source will be pinned to a commit. Requested URL: ' + json.dumps(url),
            'Download source',
            'Fetch requires interactive approval. If unavailable, use the local operator command.',
        )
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
        local_source_path(source)
        if type(allow_partial) is not bool:
            raise PortError('Provide a boolean allow_partial value')
        approval_error = 'Stage requires fresh interactive approval. Use the guided operator workflow if unavailable.'
        require_choice('Inspect this local source before asking whether to stage it? Source: ' + json.dumps(source),
                       'Inspect local source', approval_error)
        plan = analyze(source)
        if plan['blockers']:
            raise PortError('Static blockers: ' + '; '.join(plan['blockers']))
        if plan['profile'] == 'openclaw':
            raise PortError('Foreign JavaScript inspection requires the /universal-port inspect-openclaw command')
        if plan['issues'] and not allow_partial:
            raise PortError('Review the unsupported components before requesting a partial stage')
        question = (
            'Stage this local source into the active profile’s plugin data without installing it? '
            'Source: ' + json.dumps(plan['source']) + ' | SHA-256: ' + plan['fingerprint_sha256']
        )
        if allow_partial:
            question += ' | Allow partial staging. Unsupported components: ' + json.dumps(plan['issues'])
        require_choice(question, 'Stage package', approval_error)
        return stage(plan['source'], _tool_output('staged'), approved=True, allow_partial=allow_partial,
                     expected_source_sha256=plan['fingerprint_sha256'])

    from .port_flow import command as run_slash_command

    def universal_port(raw, *, platform=None, source=None):
        # Declaring platform/source opts in to the calling-session context Hermes passes.
        return run_slash_command(ctx, raw, host={'platform': platform, 'source': source})

    ctx.register_command(
        'universal-port',
        handler=universal_port,
        description='Fetch, model-adapt and verify a user-specified GitHub plugin for Hermes',
        args_hint='<GitHub URL>',
    )

    ctx.register_tool(name='port_probe', toolset='universal_port', schema={
        'name':'port_probe',
        'description':'Ask the operator before inspecting a local plugin and returning its metadata. The probe-local command is unavailable in the Hermes 1.0.0 classic CLI.',
        'parameters':{'type':'object','properties':{
            'source':{'type':'string','description':'Absolute path to user-named local plugin directory'}},'required':['source'],'additionalProperties':False}}, handler=probe)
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
