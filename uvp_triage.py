"""UVP 0.8.0 Phase 3: proposal-only triage of one imported Skill. Decides, never applies.

One outcome per Skill (closed set, docs/ACCEPTANCE_PHASE3_0.8.0.md):
  NO_CHANGE                       measured PASS on the tested route, bound to these bytes, Doctor and plan, and no
                                  unresolved Doctor result for the Skill
  DETERMINISTIC_REPAIR            a UVP rule fits; use `candidate`/`apply`; no provider is constructed
  PROPOSAL_VALIDATED_NOT_APPLIED  a mock provider's minimal patch passed the scope check; not applied, not executed,
                                  not tested
  UNSUPPORTED                     measured gap, no documented Hermes equivalent
  BLOCKED                         a gate stops it; every gate and reason is named
There is no "repaired" outcome. Triage writes nothing to the Hermes home and starts no process.

Functional status is reported separately and never merged: MEASURED_PASS, MEASURED_FAIL, NOT_TESTED (no usable
measurement) and NOT_VERIFIED (a repair or proposal whose result has not been measured).

Evidence (`uvp.task-evidence/2`) is an attestation by whoever ran the measurement (an operator or a harness). Triage
binds it to the installed digest, the Doctor and plan files it was taken against, and the SHA-256 of every result
file it cites, which triage re-hashes. That makes it checkable and current; it does not make it proof, and triage
cannot tell who ran it.

The patch check below is a text and scope check on the resulting documents. It is not a sandbox and not an isolation
guarantee. Instruction text is not verified by it: a changed instruction needs the same functional verification as
changed code, and nothing it accepts is ever run by UVP.
"""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from pathlib import Path

import migration_repair as MR

OUTCOMES = ("NO_CHANGE", "DETERMINISTIC_REPAIR", "PROPOSAL_VALIDATED_NOT_APPLIED", "UNSUPPORTED", "BLOCKED")
GATES = ("EVIDENCE", "INSTALL_SCAN_POLICY", "CREDENTIALS", "PERMISSION_BROADENING", "LIVE_PROPOSER_DISABLED",
         "CANDIDATE_EXECUTION_DISABLED", "PROPOSAL_VALIDATION")
FUNCTIONAL = ("MEASURED_PASS", "MEASURED_FAIL", "NOT_TESTED", "NOT_VERIFIED")
EVIDENCE_SCHEMA = "uvp.task-evidence/2"
PATCH_SCHEMA = "uvp.minimal-patch/1"
RESULTS = ("PASS", "FAIL", "REFUSED", "NOT_RUN")
METHODS = ("hermes_terminal_tool", "hermes_skill_view", "hermes_cli")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")

# Documentation only. Default (no opt-in): make_provider refuses every kind but "mock", and there is no code path that
# constructs a live provider (frozen Phase 3 G5). With UVP_LIVE_PROPOSER=1 and the other live-case-1 conditions
# (docs/ACCEPTANCE_LIVE1_0.8.0.md), "live" builds uvp_live_provider.AnthropicLiveProvider after every gate. Nothing in
# UVP executes or applies a triage patch, live or mock.
LIVE_PROVIDER_ENABLED = False
CANDIDATE_EXECUTION_ENABLED = False

_DOCS = "website/docs/user-guide/"
# Documented Hermes v1.0.0 capabilities (2e0157dd). doc: file in the Hermes source tree and its SHA-256.
HERMES_CAPABILITIES = {
    "skill_linked_file": {
        "what": "skill_view(name, file_path=...) opens a file inside the skill folder (references/, templates/, ...)",
        "doc": _DOCS + "features/skills.md",
        "doc_sha256": "f7b56c90fd9e2005c7fc23d6ebd350393e75c4ecd0c37183dfd0275f74fc6fde",
        "credentials": False, "broadens_permissions": False},
    "terminal_docker_no_network": {
        "what": "terminal tool with the Docker backend and terminal.docker_network: false (--network=none)",
        "doc": _DOCS + "configuration.md",
        "doc_sha256": "61d81da4af6e82efd56fe7cb19d9979ea29c63e1fca9a4ba0b7d27b6c9649763",
        "credentials": False, "broadens_permissions": False},
    "browser_local_chromium": {
        "what": "browser tool, local packaged Chromium (default; no API key)",
        "doc": _DOCS + "features/browser.md",
        "doc_sha256": "516f6726091fda05939f54f262781a9c5336c51970687c737837ab97b6387ace",
        "credentials": False, "broadens_permissions": False},
    "browser_cloud": {
        "what": "browser tool with a cloud provider (Browserbase, Browser Use, Firecrawl): API key in .env",
        "doc": _DOCS + "features/browser.md",
        "doc_sha256": "516f6726091fda05939f54f262781a9c5336c51970687c737837ab97b6387ace",
        "credentials": True, "broadens_permissions": False},
    "skill_user_instruction": {
        "what": "a skill slash command passes the text typed after /skill-name to the agent as the user's instruction "
                "(a separate line after the skill text); Hermes fills no $ARGUMENTS-style placeholder",
        "doc": _DOCS + "features/skills.md",
        "doc_sha256": "f7b56c90fd9e2005c7fc23d6ebd350393e75c4ecd0c37183dfd0275f74fc6fde",
        "credentials": False, "broadens_permissions": False},
    "mcp_server": {
        "what": "a new entry in mcp_servers (adds a tool surface to the agent)",
        "doc": _DOCS + "features/mcp.md",
        "doc_sha256": "083eeb20189a9854fd75667b461aa72ed78446553e37cf06bb22d7fddec5e4af",
        "credentials": False, "broadens_permissions": True},
}
# Gap kinds a measured run may report -> documented equivalent (None: no supported equivalent).
GAP_KINDS = {
    "skill_file_unreachable": "skill_linked_file",
    "skill_argument_unbound": "skill_user_instruction",
    "needs_shell_command": "terminal_docker_no_network",
    "needs_local_browser": "browser_local_chromium",
    "needs_cloud_browser": "browser_cloud",
    "needs_mcp_server": "mcp_server",
    "needs_public_exposure": None,
    "needs_hosted_deployment": None,
    "needs_external_account": None,
}

PATCH_KEYS = {"schema", "skill", "gap", "hermes_capability", "edits", "rationale"}
EDIT_KEYS = {"replace": {"op", "path", "find", "text"}, "add": {"op", "path", "text"}}
# Explicitly allowed documentation paths (case-sensitive): SKILL.md, or a lower-case .md/.txt file directly under
# references/. Nothing else: no config, no package manifests, no scripts, no other folders.
DOC_PATH = re.compile(r"^(?:SKILL\.md|references/[a-z0-9][a-z0-9_-]{0,62}\.(?:md|txt))$")
RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])$", re.I)
MAX_EDITS, MAX_EDIT_BYTES, MAX_ADD_BYTES, MAX_TOTAL_BYTES, MAX_RAW = 4, 2048, 4096, 6144, 65536
FRONTMATTER = re.compile(r"\A---\r?\n.*?\r?\n---(?:\r?\n|\Z)", re.S)
PERMISSION_WORD = re.compile(r"allowed[-_ ]?tools|required[-_ ]?environment[-_ ]?variables|required[-_ ]?credential|"
                             r"\bpermissions?\b|\bplatforms\s*:|\bprerequisites\s*:|\bmcp_servers\b|\btoolsets?\s*:|"
                             r"\bmetadata\s*:", re.I)
# One alternative per entry, joined: the detector's pattern string is unchanged.
# Keep these alternatives readable individually. The stock Hermes 1.0.0 scanner
# mistook detector source text for an environment dump; the compiled expression
# and flags are unchanged. This detector matches strings, not environment values.
CREDENTIAL_ALTERNATIVES = (
    r"\.env\b", r"auth\.json", r"api[_-]?key", r"secret", r"token", r"passw(?:or)?d", r"credential", r"\.ssh\b",
    r"id_rsa", r"\.aws\b", r"\.netrc", r"\.npmrc", r"\.pypirc", r"process\.env", r"os\.environ", r"getenv",
    r"\$\{?[A-Z0-9_]*(?:KEY|TOKEN|SECRET)")
CREDENTIAL = re.compile("|".join(CREDENTIAL_ALTERNATIVES), re.I)
# References that point outside the skill: any scheme (http, file, javascript, mailto, data, ...), protocol-relative
# and UNC paths, drive paths, and scheme-less host names followed by a path.
EXT_REF = re.compile(r"(?:\b[a-zA-Z][a-zA-Z0-9+.-]*:(?://|[^\s/\\])[^\s\"'<>)`\]]*)|(?://|\\\\)[^\s\"'<>)`\]]+|"
                     r"\b[a-zA-Z]:\\[^\s\"'<>)`\]]*|"
                     r"\b(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?::\d+)?/[^\s\"'<>)`\]]*")
LOCAL_URL = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/[^\s]*)?$")
ZERO_WIDTH = re.compile("[\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff\u00ad]")


class TriageError(MR.RepairError):
    pass


# --- providers --------------------------------------------------------------------------------------

class MockProvider:
    """Returns a canned raw response, as a model API would return text. Keyed by "<skill>/<gap id>". No network,
    no model. Proves the gates around a provider, not that anything can author a patch."""

    kind = "mock"

    def __init__(self, path: Path):
        path = Path(path)
        if MR.is_redirect(path) or not path.is_file():
            raise TriageError("mock provider file is missing or a link: %s" % path)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("responses", {}), dict):
            raise TriageError("mock provider file must be an object with a 'responses' object")
        self._responses = data.get("responses") or {}
        self.calls = 0

    def complete(self, request: dict) -> str:
        self.calls += 1
        r = self._responses.get("%s/%s" % (request.get("skill"), (request.get("gap") or {}).get("id")))
        if r is None:
            return ""
        return r if isinstance(r, str) else json.dumps(r)


def _live_checks() -> dict:
    """The patch rules as the model is told them; the enforcement is parse_and_validate, unchanged."""
    return {"allowed_paths": "SKILL.md, or a lower-case .md or .txt file directly under references/ "
                             "(name: a-z or 0-9 first, then a-z, 0-9, _ or -, up to 63 characters)",
            "max_edits": MAX_EDITS, "max_replace_bytes": MAX_EDIT_BYTES, "max_added_file_bytes": MAX_ADD_BYTES,
            "max_total_bytes": MAX_TOTAL_BYTES,
            "frontmatter": "SKILL.md frontmatter must stay byte-identical; no frontmatter in other files",
            "outside_references": "no new URL, scheme, UNC, drive path or host/path reference (localhost only)",
            "added_lines": "no words about permissions, tool allow-lists, platforms or environment variables, "
                           "and nothing matching the access-material pattern"}


def make_provider(kind: str | None, mock_file: str | None, live: dict | None = None):
    """Returns a factory, or None. Nothing is constructed here: triage calls the factory only after every gate
    before the provider step has passed. "live" needs the opt-in (uvp_live_provider.check_opt_in); without it, it is
    refused exactly as before."""
    if kind in (None, "none"):
        return None
    if kind == "mock":
        if not mock_file:
            raise TriageError("--mock-responses is required for the mock provider")
        return lambda: MockProvider(Path(mock_file))
    if kind == "live" and live is not None:
        import uvp_live_provider as LP
        try:
            max_usd = LP.check_opt_in(live.get("model"), live.get("max_usd"), live.get("e2e_result"))
        except LP.LiveProviderError as exc:
            raise TriageError(str(exc)) from None
        checks = _live_checks()
        def factory():
            return LP.AnthropicLiveProvider(model=live["model"], max_usd=max_usd, e2e_result=Path(live["e2e_result"]),
                                            max_tokens=live.get("max_tokens") or LP.DEFAULT_MAX_TOKENS,
                                            dry_run=live.get("dry_run"), uvp_checks=checks)
        factory.kind = "live"
        return factory
    if kind == "session" and live is not None and callable(live.get("llm")):
        import uvp_session_provider as SP
        checks = dict(_live_checks())

        def factory():
            return SP.SessionLlmProvider(llm=live["llm"], e2e_result=Path(live["e2e_result"]), uvp_checks=checks,
                                         max_tokens=live.get("max_tokens") or SP.DEFAULT_MAX_TOKENS,
                                         dry_run=live.get("dry_run"))
        factory.kind = "session"
        return factory
    raise TriageError("only the mock provider exists; live proposals are disabled until candidate execution has an "
                      "independently reviewed isolation setup and a verifier candidate code cannot alter")


# --- evidence ---------------------------------------------------------------------------------------

def check_binding(*, skill: str, snapshot_digest: str, doctor: dict, doctor_sha256: str, plan: dict,
                  plan_state: dict | None) -> list[str]:
    """The Doctor and plan must have been made on these bytes, and the plan from this Doctor file."""
    p = []
    dig = (doctor.get("skill_digests") or {}).get(skill)
    if dig is None:
        p.append("the Doctor record has no digest for %s (made before digest binding); run doctor again" % skill)
    elif dig != snapshot_digest:
        p.append("the Doctor ran on other bytes of %s than are installed now; run doctor again" % skill)
    ps = plan_state or {}
    if not plan or ps.get("plan_sha256") != plan.get("plan_sha256"):
        p.append("the repair plan is missing or is not the plan recorded for this work directory; run plan again")
    elif ps.get("doctor_sha256") != doctor_sha256:
        p.append("the repair plan was made from another Doctor result; run plan again")
    return p


def check_evidence(ev, *, skill: str, installed_digest: str, doctor_sha256: str, plan_sha256: str,
                   artifact_root: Path | None, rule_findings: list, open_findings: list, doctor_skill: dict) -> list[str]:
    """Problems that make the evidence missing, unbound, stale or contradictory. Empty list: usable."""
    if not isinstance(ev, dict):
        return ["no evidence record for this skill"]
    p = []
    if ev.get("schema") != EVIDENCE_SCHEMA:
        p.append("evidence schema must be %s" % EVIDENCE_SCHEMA)
    if ev.get("skill") != skill:
        p.append("evidence is for %r, not %r" % (ev.get("skill"), skill))
    if ev.get("installed_digest") != installed_digest:
        p.append("evidence was measured on other bytes (installed digest differs)")
    if ev.get("doctor_sha256") != doctor_sha256:
        p.append("evidence is not bound to the current Doctor result")
    if ev.get("plan_sha256") != plan_sha256:
        p.append("evidence is not bound to the current repair plan")
    if not isinstance(ev.get("hermes_commit"), str) or not HEX40.match(ev["hermes_commit"]):
        p.append("evidence must name the Hermes commit it ran on (40 hex)")
    if ev.get("method") not in METHODS:
        p.append("evidence method must be one of %s" % (METHODS,))
    for k in ("task", "tested_route", "measured_by"):
        if not isinstance(ev.get(k), str) or not ev[k].strip():
            p.append("evidence must give %s" % k)
    arts = ev.get("artifacts")
    if not isinstance(arts, list) or not arts:
        p.append("evidence must cite at least one result file with its SHA-256 (a bare assertion is not a measurement)")
    else:
        for a in arts:
            rel = a.get("path") if isinstance(a, dict) else None
            want = a.get("sha256") if isinstance(a, dict) else None
            parts = rel.split("/") if isinstance(rel, str) else []
            if not parts or ".." in parts or rel.startswith("/") or "\\" in rel or ":" in rel or \
                    not isinstance(want, str) or not HEX64.match(want):
                p.append("malformed artifact entry %r" % (rel,))
                continue
            f = artifact_root.joinpath(*parts) if artifact_root else None
            if f is None or MR.is_redirect(f) or not f.is_file():
                p.append("cited result file is missing: %s" % rel)
            elif MR.sha(f.read_bytes()) != want:
                p.append("cited result file changed after the measurement: %s" % rel)
    res = ev.get("task_result")
    if res not in ("PASS", "FAIL"):
        p.append("tested task result is %r; a baseline must be measured PASS or FAIL" % (res,))
    routes = ev.get("routes")
    if not isinstance(routes, dict) or not routes or not all(isinstance(r, dict) and r.get("result") in RESULTS
                                                            for r in routes.values()):
        p.append("routes must be an object of {result: %s}" % "|".join(RESULTS))
    elif ev.get("tested_route") not in routes:
        p.append("the tested route is not among the recorded routes")
    elif routes[ev["tested_route"]].get("result") != res:
        p.append("tested route result contradicts the task result")
    if res == "PASS":
        if rule_findings or open_findings:
            p.append("task passes but the Doctor has unresolved findings for this skill: %s" % sorted(
                set(rule_findings) | set(open_findings)))
        if (doctor_skill.get("functional") or {}).get("status") != "PASS":
            p.append("task passes but the Doctor's own result for this skill is %r" % (
                (doctor_skill.get("functional") or {}).get("status"),))
        if not (doctor_skill.get("runtime") or {}).get("located") or not (doctor_skill.get("runtime") or {}).get(
                "in_catalog"):
            p.append("task passes but Hermes did not locate or catalog this skill in the Doctor run")
    if res == "FAIL":
        gap = ev.get("gap")
        if not isinstance(gap, dict) or not isinstance(gap.get("id"), str) or not gap.get("id") or \
                not isinstance(gap.get("kind"), str):
            p.append("a failing task needs a measured gap with an id and a kind")
        elif gap["kind"] not in GAP_KINDS:
            p.append("unknown gap kind %r: cannot be classified" % gap["kind"])
    return p


# --- patch validation (no apply, no execution) ------------------------------------------------------

def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", ZERO_WIDTH.sub("", text))


def _frontmatter(text: str) -> str | None:
    m = FRONTMATTER.match(text or "")
    return m.group(0) if m else None


def _ext_refs(text: str) -> set[str]:
    return {m.rstrip(".,;:!?") for m in EXT_REF.findall(_norm(text))}


def _added_lines(old: str, new: str) -> list[str]:
    a, b = old.splitlines(), new.splitlines()
    out = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            out += b[j1:j2]
    return out


def _check_document(rel: str, old: str | None, new: str) -> list[str]:
    """Checks on the resulting file, compared with the file before the patch (None: added)."""
    v = []
    if rel == "SKILL.md":
        fo, fn = _frontmatter(old or ""), _frontmatter(new)
        if fo is None or fn != fo:
            v.append("SKILL.md frontmatter must stay byte-identical (permissions, tools, name and metadata live there)")
        if len(re.findall(r"(?m)^---\s*$", new)) != len(re.findall(r"(?m)^---\s*$", old or "")):
            v.append("SKILL.md: the patch adds or removes a --- delimiter line (ambiguous frontmatter)")
    elif re.match(r"\A\s*---", new) and (old is None or not re.match(r"\A\s*---", old)):
        v.append("%s: adds a frontmatter block to a document" % rel)
    added = "\n".join(_added_lines(old or "", new))
    n = _norm(added)
    if PERMISSION_WORD.search(n):
        v.append("%s: adds text about permissions, tools, environment or metadata keys" % rel)
    if CREDENTIAL.search(n):
        v.append("%s: adds text that reads or names credentials" % rel)
    for ref in sorted(_ext_refs(new) - _ext_refs(old or "")):
        if not LOCAL_URL.match(ref):
            v.append("%s: adds an external reference %s" % (rel, ref[:80]))
    if ZERO_WIDTH.search(added):
        v.append("%s: adds invisible characters" % rel)
    return v


def _path_problem(rel: str, existing: dict, edits_paths: list) -> str | None:
    if not isinstance(rel, str) or not DOC_PATH.match(rel):
        return "path not allowed: %r (only SKILL.md and references/<lower-case>.md|.txt)" % (rel,)
    stem = rel.rsplit("/", 1)[-1].split(".")[0]
    if RESERVED.match(stem):
        return "reserved device name: %r" % rel
    fold = rel.casefold()
    for other in list(existing) + edits_paths:
        if other != rel and other.casefold() == fold:
            return "%r collides with %r on a case-insensitive disk" % (rel, other)
    return None


def parse_and_validate(raw: str, *, request: dict, files: dict) -> dict:
    """Parse the provider's raw text as a minimal patch and check it against the snapshot, in memory only.
    Returns {valid, violations, edits, after_sha256}. Nothing is written and nothing is run."""
    v: list[str] = []
    if not isinstance(raw, str) or len(raw) > MAX_RAW:
        return {"valid": False, "violations": ["provider response is not text of %d bytes or less" % MAX_RAW]}
    try:
        patch = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return {"valid": False, "violations": ["provider response is not JSON"]}
    if not isinstance(patch, dict):
        return {"valid": False, "violations": ["provider response is not an object"]}
    extra = set(patch) - PATCH_KEYS
    if extra:
        v.append("fields a provider may not set: %s" % sorted(extra))
    if patch.get("schema") != PATCH_SCHEMA:
        v.append("schema must be %s" % PATCH_SCHEMA)
    if patch.get("skill") != request["skill"]:
        v.append("patch is for another skill")
    if patch.get("gap") != request["gap"]["id"]:
        v.append("patch is for another gap")
    if patch.get("hermes_capability") != request["hermes_capability"]["id"]:
        v.append("patch must use the documented equivalent %s" % request["hermes_capability"]["id"])
    if not isinstance(patch.get("rationale", ""), str) or len(patch.get("rationale", "")) > 2000:
        v.append("rationale must be text of 2000 characters or less")
    edits = patch.get("edits")
    if not isinstance(edits, list) or not edits:
        return {"valid": False, "violations": v + ["no edits"]}
    if len(edits) > MAX_EDITS:
        v.append("too many edits (%d > %d)" % (len(edits), MAX_EDITS))
    after, total, summary, paths = dict(files), 0, [], []
    for e in edits:
        op = e.get("op") if isinstance(e, dict) else None
        if op not in EDIT_KEYS or set(e) != EDIT_KEYS[op] or not all(isinstance(e[k], str) for k in e):
            v.append("malformed edit")
            continue
        rel = e["path"]
        prob = _path_problem(rel, files, paths)
        if prob:
            v.append(prob)
            continue
        paths.append(rel)
        new = e["text"]
        if op == "replace":
            if rel not in after:
                v.append("%s: replace names a file that does not exist" % rel)
                continue
            if not e["find"] or after[rel].count(e["find"]) != 1:
                v.append("%s: find text must occur exactly once" % rel)
                continue
            if len(e["find"].encode()) > MAX_EDIT_BYTES or len(new.encode()) > MAX_EDIT_BYTES:
                v.append("%s: edit larger than %d bytes" % (rel, MAX_EDIT_BYTES))
            after[rel] = after[rel].replace(e["find"], new, 1)
        else:
            if rel in after:
                v.append("%s: add would overwrite an existing file" % rel)
                continue
            if len(new.encode()) > MAX_ADD_BYTES:
                v.append("%s: added file larger than %d bytes" % (rel, MAX_ADD_BYTES))
            after[rel] = new
        total += len(new.encode())
        summary.append({"op": op, "path": rel, "bytes": len(new.encode())})
    if total > MAX_TOTAL_BYTES:
        v.append("patch larger than %d bytes in total" % MAX_TOTAL_BYTES)
    for rel in sorted(set(paths)):
        v += _check_document(rel, files.get(rel), after[rel])
    after_sha = {k: MR.sha(t.encode("utf-8")) for k, t in sorted(after.items()) if files.get(k) != t}
    return {"valid": not v, "violations": sorted(set(v), key=v.index), "edits": summary, "after_sha256": after_sha,
            "instruction_text_verified": False}


# --- triage -----------------------------------------------------------------------------------------

def triage(*, skill: str, snapshot: dict, findings: list, plan: dict, evidence, provider_factory=None,
           binding_problems: list | None = None, doctor: dict | None = None, doctor_sha256: str = "",
           artifact_root: Path | None = None) -> dict:
    """snapshot: uvp_proposal.snapshot() of the installed skill. Pure decision; never writes the home.
    provider_factory is called only when every gate before the provider step has passed."""
    doctor = doctor or {}
    mine = {f["finding_id"] for f in findings}
    rule_findings = sorted(p["finding_id"] for p in (plan or {}).get("proposals") or []
                           if p.get("classification") == "DETERMINISTIC_REPAIR_AVAILABLE"
                           and p.get("rule_id") in MR.RULES and p["finding_id"] in mine)
    open_findings = sorted(mine - set(rule_findings))
    doctor_skill = {"functional": ((doctor.get("gates") or {}).get("functional_by_skill") or {}).get(skill),
                    "runtime": (((doctor.get("check") or {}).get("runtime") or {}).get("skills") or {}).get(skill)}
    out = {"skill": skill, "installed_digest": snapshot["digest"], "provider": None, "provider_calls": 0,
           "provider_constructed": False, "gates": [], "route_gaps": {}, "functional": None,
           "doctor_open_findings": open_findings, "doctor_rule_findings": rule_findings,
           "applied": False, "executed": False}
    holder = {}

    def done(outcome, **kw):
        assert outcome in OUTCOMES
        out.update(kw, outcome=outcome)
        prov = holder.get("p")
        if prov is not None:
            out.update(provider=prov.kind, provider_calls=prov.calls, provider_constructed=True)
        assert all(g in GATES for g in out["gates"]) and out["functional"] in FUNCTIONAL
        return out

    def route_gaps():
        for name, r in sorted((evidence.get("routes") or {}).items()):
            if name != evidence["tested_route"] and r["result"] in ("REFUSED", "FAIL"):
                gates = (["INSTALL_SCAN_POLICY"] if r.get("reason_kind") == "install_scan" else []) + \
                    ["LIVE_PROPOSER_DISABLED"]
                out["route_gaps"][name] = {"result": r["result"], "reason_kind": r.get("reason_kind"),
                                           "detail": r.get("detail"), "proposer_step": "BLOCKED", "gates": gates}

    problems = list(binding_problems or [])
    try:
        problems += check_evidence(evidence, skill=skill, installed_digest=snapshot["digest"],
                                   doctor_sha256=doctor_sha256, plan_sha256=(plan or {}).get("plan_sha256"),
                                   artifact_root=artifact_root, rule_findings=rule_findings,
                                   open_findings=open_findings, doctor_skill=doctor_skill)
    except (AttributeError, TypeError, ValueError, OSError) as exc:
        problems.append("malformed evidence: %s" % type(exc).__name__)
    if problems:
        return done("BLOCKED", gates=["EVIDENCE"], reasons=problems, functional="NOT_TESTED")
    out["evidence"] = {k: evidence.get(k) for k in ("task", "tested_route", "task_result", "method", "measured_by",
                                                    "hermes_commit", "artifacts")}
    out["evidence_kind"] = "attestation bound to result-file hashes, installed digest, Doctor and plan"
    route_gaps()
    if evidence["task_result"] == "PASS":
        return done("NO_CHANGE", functional="MEASURED_PASS",
                    reasons=["measured PASS on the tested route, bound to these bytes, and no unresolved Doctor "
                             "result for this skill; UVP changes nothing"])
    out["gap"] = evidence["gap"]
    if rule_findings:
        return done("DETERMINISTIC_REPAIR", rule_findings=rule_findings, functional="NOT_VERIFIED",
                    reasons=["a UVP rule fits; no provider is constructed. Use `candidate` and the operator `apply`. "
                             "Whether the measured gap is closed is known only after the apply is verified"])
    gap = evidence["gap"]
    cap_id = GAP_KINDS[gap["kind"]]
    if cap_id is None:
        return done("UNSUPPORTED", functional="MEASURED_FAIL",
                    reasons=["no documented Hermes equivalent for gap kind %s" % gap["kind"]])
    cap = HERMES_CAPABILITIES[cap_id]
    out["hermes_capability"] = {"id": cap_id, **cap}
    gates = (["CREDENTIALS"] if cap["credentials"] else []) + (["PERMISSION_BROADENING"] if cap["broadens_permissions"]
                                                                else [])
    if gates:
        return done("BLOCKED", gates=gates, functional="MEASURED_FAIL",
                    reasons=["the documented equivalent %s needs %s" % (cap_id, " and ".join(gates))])
    if provider_factory is None:
        return done("BLOCKED", gates=["LIVE_PROPOSER_DISABLED"], functional="MEASURED_FAIL",
                    reasons=["no provider: live proposals are disabled and no mock was given"])
    try:
        holder["p"] = provider_factory()
    except (MR.RepairError, OSError, ValueError) as exc:
        return done("BLOCKED", gates=["PROPOSAL_VALIDATION"], functional="MEASURED_FAIL",
                    reasons=["the %s provider could not be loaded: %s" % (getattr(provider_factory, "kind", "mock"), exc)])
    # Data only: finding ids and kinds, the gap id and kind, the capability; no free text that can carry paths.
    request = {"skill": skill, "files": dict(snapshot["files"]),
               "findings": [{"finding_id": f.get("finding_id"), "kind": f.get("kind")} for f in findings],
               "gap": {"id": gap["id"], "kind": gap["kind"]},
               "hermes_capability": {"id": cap_id, "what": cap["what"], "doc": cap["doc"]}}
    out["provider_request_keys"] = sorted(request)
    live = getattr(holder["p"], "kind", "").startswith(("live", "session"))
    try:
        raw = holder["p"].complete(json.loads(json.dumps(request)))
    except MR.RepairError as exc:  # live/session only: refused before sending, or the call did not complete
        out["provider_record"] = getattr(holder["p"], "record", None)
        return done("BLOCKED", gates=["LIVE_PROPOSER_DISABLED"], functional="MEASURED_FAIL",
                    reasons=["no proposal: %s" % exc])
    if live:
        out["provider_record"] = holder["p"].record
        if holder["p"].dry_run:
            return done("BLOCKED", gates=["LIVE_PROPOSER_DISABLED"], functional="MEASURED_FAIL",
                        reasons=["dry run: the exact request body was written; nothing was sent"])
    val = parse_and_validate(raw, request=request, files=snapshot["files"])
    out["validation"] = val
    if not val["valid"]:
        return done("BLOCKED", gates=["PROPOSAL_VALIDATION"], functional="MEASURED_FAIL",
                    reasons=["the proposal is out of scope; nothing was applied or run"])
    if live:
        return done("PROPOSAL_VALIDATED_NOT_APPLIED", functional="NOT_VERIFIED",
                    unresolved_gates=["CANDIDATE_EXECUTION_DISABLED"],
                    reasons=["the model's proposal passed the scope check; UVP does not apply or execute it, so the "
                             "task is not shown to work until the frozen E2E runs on a copy. The check does not "
                             "verify instruction text."])
    return done("PROPOSAL_VALIDATED_NOT_APPLIED", functional="NOT_VERIFIED",
                unresolved_gates=["CANDIDATE_EXECUTION_DISABLED", "LIVE_PROPOSER_DISABLED"],
                reasons=["the mock proposal passed the scope check; it is not applied and not executed, so the task "
                         "is not shown to work. The check does not verify instruction text. A scripted proposal "
                         "proves the gates, not authoring."])
