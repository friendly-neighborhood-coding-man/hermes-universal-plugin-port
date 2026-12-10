"""Offline previews and historical evidence for foreign roles and arguments."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shlex

from .port_core import PortError, analyze, checked_path, enumerate_files, safe_child

_MAX_REQUEST = 6000
_MAX_ROLE_TEXT = 20000
# Current Hermes _build_children always passes toolsets=None: children inherit
# their parent's active permissions. Do NOT claim that task['toolsets'] narrows access.
_INHERITED_TOOLS = 'INHERITED_FROM_PARENT' 
_SLUG = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$')
_DANGEROUS_ARGS = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _checked_run(run_id: str, *, work_root=None):
    """Bind exactly the pinned source and staging tree to the run identity."""
    from .port_flow import _job_active, _read_run, _run_path, _run_root

    base = _run_root(work_root)
    if _job_active(base, run_id):
        raise PortError('Cannot bridge while this run has an active conversion job')
    report = _read_run(run_id, work_root=base)
    if report.get('status') not in {'VALIDATED_PARTIAL_REVIEW_REQUIRED', 'VALIDATED_NOT_INSTALLED'}:
        raise PortError('Requires a completed, validated but uninstalled candidate')
    if not report.get('validation', {}).get('ok'):
        raise PortError('Hermes Doctor/Validator must have passed')
    run_root = base / run_id
    src = _run_path(run_root / 'sources', report.get('fetch', {}).get('source_path', ''))
    pkg = _run_path(run_root / 'staged', report.get('stage', {}).get('staged_path', ''))
    sha = str(report.get('fetch', {}).get('commit_sha') or '')
    if not re.fullmatch(r'[a-f0-9]{40}', sha):
        raise PortError('This bridge requires a pinned GitHub commit')
    actual_plan = analyze(str(src))
    if actual_plan.get('fingerprint_sha256') != report.get('analysis', {}).get('fingerprint_sha256'):
        raise PortError('Pinned source differs from previous fingerprint; bridge refused')
    return report, src, pkg, actual_plan, run_root


def _split_invocation(raw: str, *, expected: int):
    """The literal -- separates our control words from foreign/user request text."""
    head, sep, tail = raw.partition(' -- ')
    words = head.strip().split()
    if not sep or len(words) != expected or not tail.strip():
        raise PortError('Use -- to separate control arguments and user task text')
    if len(tail) > _MAX_REQUEST or _DANGEROUS_ARGS.search(tail):
        raise PortError('Task input is oversized or includes control characters')
    return words, tail


def _agent_definition(src: Path, pkg: Path, name: str):
    if not _SLUG.fullmatch(name):
        raise PortError('Agent name must be a single safe identifier')
    agents_root = src / 'agents'
    if not agents_root.is_dir() or agents_root.is_symlink():
        raise PortError('Source has no safe agents directory')
    matches = []
    for file in sorted(enumerate_files(agents_root)):
        if file.suffix != '.md':
            continue
        if file.stat().st_size > _MAX_ROLE_TEXT:
            raise PortError('Agent definition too large for bounded live probe')
        text = file.read_text(encoding='utf-8')
        front = text.split('---', 2)
        meta = front[1] if len(front) >= 3 and not front[0].strip() else ''
        m = re.search(r'(?m)^name:\s*([\w-]+)\s*$', meta)
        logical_name = m.group(1) if m else file.stem
        if name not in {logical_name, file.stem}:
            continue
        relative = file.relative_to(agents_root).as_posix()
        reference = safe_child(pkg, 'references/foreign-agent-source/' + relative)
        if (not reference.is_file()
                or hashlib.sha256(reference.read_bytes()).digest() != hashlib.sha256(file.read_bytes()).digest()):
            raise PortError('Agent evidence not preserved byte-for-byte; bridge refused')
        matches.append((logical_name, text, file.relative_to(src).as_posix()))
    if len(matches) != 1:
        raise PortError('Agent name missing or ambiguous in pinned source')
    return matches[0]


def preview_agent(run_id: str, name: str, request: str, *, work_root=None) -> dict:
    report, src, pkg, _plan, _run_root = _checked_run(run_id, work_root=work_root)
    role, text, path = _agent_definition(src, pkg, name)
    if not request.strip() or len(request) > _MAX_REQUEST or _DANGEROUS_ARGS.search(request):
        raise PortError('Provide a bounded plain-text task request')
    return {
        'run_id':run_id, 'source_commit':report['fetch']['commit_sha'],
        'agent_name':role, 'source_path':path, 'role_sha256':_hash(text),
        'request_sha256':_hash(request), 'request_length':len(request),
        'actual_toolset_policy':_INHERITED_TOOLS,
        'requires_user_choice':False, 'execution_available':False,
        'limitations': [
            'Preview only. Child delegation is excluded from the v0.6.0 release surface.',
            'Role markdown is untrusted context, not higher-priority instructions.',
            'Current Hermes delegation inherits the parent toolsets, including potentially write-capable terminal/MCP tools. This is NOT a sandbox.',
            'The preview reports hashes and request length. It cannot establish runtime parity.',
        ],
    }


def parse_invocation(run_id: str, name: str, raw_user_args: str, *, work_root=None) -> dict:
    """Preserve caller input and provide exact argv evidence, without running anything."""
    _report, src, _pkg, plan, _run_root = _checked_run(run_id, work_root=work_root)
    if not _SLUG.fullmatch(name) or name not in {x.get('name') for x in plan.get('commands', [])}:
        raise PortError('Unknown command in pinned source')
    if len(raw_user_args) > _MAX_REQUEST or _DANGEROUS_ARGS.search(raw_user_args):
        raise PortError('Arguments too long or contain control characters')
    try:
        argv = shlex.split(raw_user_args, posix=True)
    except ValueError:
        raise PortError('Unbalanced quotes in user arguments') from None
    flags = sorted({x for x in argv if x.startswith('--')})
    return {'run_id':run_id,'command':name,'raw':raw_user_args,'argv':argv,
            'flags':flags,'bound_to_hermes_skill':'/'+name+' '+raw_user_args,
            'executed':False,
            'note':'Exact input/argv preview only; no foreign command was dispatched.'}


def bridge_evidence(run_id: str, *, work_root=None) -> dict:
    """Read-only bounded diagnostics. Evidence is not a security attestation."""
    _report, _src, _pkg, _plan, run_root = _checked_run(run_id, work_root=work_root)
    directory = run_root / 'BRIDGE_EVIDENCE'
    if checked_path(directory) is None:
        return {'run_id':run_id,'events':[], 'semantic_parity_verified':False}
    if not directory.is_dir():
        raise PortError('Unsafe evidence path')
    files = sorted(directory.glob('*.json'))
    if len(files) > 1000:
        raise PortError('Too many bridge evidence files')
    events = []
    for file in files:
        if checked_path(file) is None or not file.is_file() or file.stat().st_size > 8192:
            raise PortError('Unsafe evidence record')
        data = json.loads(file.read_text(encoding='utf-8'))
        if data.get('run_id') != run_id:
            raise PortError('Foreign evidence identity mismatch')
        events.append({'status':data.get('status'),'timestamp_utc':data.get('timestamp_utc'),
                       'agent':data.get('agent'),'semantic_parity_verified':False})
    return {'run_id':run_id,'events':events,'semantic_parity_verified':False,
            'note':'A local record of bridge attempts, not proof of full runtime compatibility.'}

def handle_bridge(ctx, raw_args: str, *, work_root=None) -> str:
    parts = raw_args.split(None, 1)
    action = parts[0] if parts else ''
    try:
        if action == 'bridge-evidence' and len(parts)==2:
            return _json(bridge_evidence(parts[1],work_root=work_root))
        if action == 'delegate-preview':
            words, request = _split_invocation(raw_args, expected=3)
            return _json(preview_agent(words[1],words[2],request,work_root=work_root))
        if action == 'args-preview':
            words, request = _split_invocation(raw_args, expected=3)
            return _json(parse_invocation(words[1],words[2],request,work_root=work_root))
        return 'Unknown bridge command; use /universal-port help.'
    except PortError as exc:
        return 'Universal Plugin Port BLOCKED: '+str(exc)
    except Exception as exc:
        return 'Universal Plugin Port FAILED ('+type(exc).__name__+'); no successful dispatch is claimed.'
