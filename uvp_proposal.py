"""UVP 0.8.0 proposal-only path: a reviewable compatibility proposal when no deterministic repair fits.

Order of authority:
  1. Deterministic repair first. If the repair plan has a UVP rule for a Skill, the 0.7.1 flow is used
     unchanged and no proposer is constructed or called.
  2. Proposer (opt-in). It receives a read-only snapshot of the Skill as data (file texts, findings) and
     returns a proposal as data. It gets no paths, runs no commands, writes nothing, approves nothing and
     installs nothing. 0.8.0 ships only a scripted proposer that replays a reviewed proposal directory; no
     model is called.
  3. Examiner (UVP-owned). Static scope checks on the proposal, then, only when the operator runs `examine`,
     the task acceptance check fixed in TASKS (written before this code; docs/ACCEPTANCE_0.8.0.md). A proposal
     cannot change the check.
  4. The 0.7.1 approval, apply and rollback gates, unchanged: exact candidate digest, typed confirmation in an
     interactive terminal, one-time ledger, backup and journal. A changed candidate needs fresh approval.
"""
from __future__ import annotations

import difflib
import html
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import migration_repair as MR

SCHEMA = "uvp.compat-proposal/1"
PROPOSAL_KEYS = {"schema", "proposer", "skill", "task", "issue", "files", "capabilities"}
FILE_KEYS = {"path", "action", "text"}
PROPOSER_KINDS = ("scripted",)

# Closed capability vocabulary. "label" is the text the candidate SKILL.md must show under "Not supported".
CAPABILITIES = {
    "local_mcp_server": {"label": "local MCP server on 127.0.0.1", "may": ("added", "kept")},
    "local_widget": {"label": "widget rendered from the tool result", "may": ("added", "kept")},
    "chatgpt_connection": {"label": "ChatGPT connection", "may": ("removed",)},
    "public_exposure": {"label": "Public tunnel", "may": ("removed",)},
    "hosted_deployment": {"label": "Hosting", "may": ("removed",)},
    "secrets": {"label": "API keys", "may": ("removed",)},
    "host_docs_tools": {"label": "OpenAI docs MCP tools", "may": ("removed",)},
    "package_install": {"label": "Package installs", "may": ("removed",)},
}

# The acceptance check for the one task 0.8.0 supports. Mirrors docs/ACCEPTANCE_0.8.0.md.
TASKS = {
    "apps-sdk-local-widget/1": {
        "summary": "scaffold a minimal Apps SDK-style MCP tool and widget and verify them on 127.0.0.1",
        "server": "assets/server.mjs",
        "tool": "render_checklist",
        "fixed_call": {"title": "Release check", "items": ["tests", "docs"]},
        "widget_mime": "text/html;profile=mcp-app",
        "allowed_path": re.compile(r"^(?:SKILL\.md|assets/[A-Za-z0-9][A-Za-z0-9._-]{0,63})$"),
        "suffixes": (".md", ".mjs", ".html", ".json"),
        "max_file_bytes": 65536,
        "max_files": 8,
        "node_imports": ("node:http", "node:fs", "node:path", "node:url"),
        "shell_prefixes": ("node ", "curl http://127.0.0.1"),
        "capabilities": {"local_mcp_server": "added", "local_widget": "added", "chatgpt_connection": "removed",
                         "public_exposure": "removed", "hosted_deployment": "removed", "secrets": "removed",
                         "host_docs_tools": "removed", "package_install": "removed"},
        "start_timeout": 15,
        "render_timeout": 90,
    }
}

URL = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*)://([^\s\"'<>)`\\]*)")
IMPORT = re.compile(r"^\s*import\s+(?:[^'\";]+?\s+from\s+)?[\"']([^\"']+)[\"']", re.M)
CODE_FORBIDDEN = {
    r"\bimport\s*\(": "dynamic import",
    r"\brequire\s*\(": "require()",
    r"\beval\s*\(": "eval",
    r"\bFunction\s*\(": "Function constructor",
    r"\bfetch\s*\(": "outbound fetch",
    r"\bWebSocket\b": "WebSocket",
    r"\bXMLHttpRequest\b": "XMLHttpRequest",
    r"\bEventSource\b": "EventSource",
    r"\bsendBeacon\b": "sendBeacon",
    r"\b(?:writeFile|appendFile|mkdir|rmdir|unlink|rename|copyFile|createWriteStream|rm)(?:Sync)?\s*\(": "file writes",
    r"\bprocess\.(?:exit|kill|binding|dlopen)\b": "process control",
    r"\bspawn\s*\(|\bexecFile\s*\(|\bexecSync\s*\(|\bfork\s*\(": "starting processes",
    r"\bhttp\.(?:request|get)\b": "outbound HTTP",
}
HTML_FORBIDDEN = {  # matched case-insensitively
    r"\b(?:src|href|action|formaction|poster|srcset)\s*=": "external resource attribute",
    r"@import|\burl\s*\(": "CSS external resource",
    r"<\s*(?:iframe|object|embed|base|frame|link|form|meta\s+http-equiv)\b": "embedding, form or redirect element",
}
HTML_SCRIPT_FORBIDDEN = {  # matched case-sensitively, like code
    r"\bimport\s*\(|\beval\s*\(|\bFunction\s*\(|\bsetTimeout\s*\(\s*[\"'`]": "dynamic code",
    r"\bfetch\s*\(|\bWebSocket\b|\bXMLHttpRequest\b|\bEventSource\b|\bsendBeacon\b|\bwindow\.open\s*\(": "network API",
    r"\b(?:localStorage|sessionStorage|indexedDB|document\.cookie)\b": "browser storage",
}
SHELL_LANGS = ("", "sh", "bash", "shell", "console", "powershell", "pwsh", "cmd", "bat", "zsh")


class ProposalError(MR.RepairError):
    pass


# --- proposers ---------------------------------------------------------------------------------------

class ScriptedProposer:
    """Replays a proposal directory (manifest.json + files/...) written and reviewed in advance. No model call.
    It reads only inside its own directory and never sees the Skill's location."""

    kind = "scripted"

    def __init__(self, root: Path):
        self.root = MR.plain_dir(Path(root))

    def propose(self, request: dict) -> dict:
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("skill") != request.get("skill"):
            raise ProposalError("scripted proposal is for %r, not %r" % (manifest.get("skill"), request.get("skill")))
        out = {k: v for k, v in manifest.items() if k != "files"}
        out["files"] = []
        for f in manifest.get("files") or []:
            src = str(f.get("source") or "")
            parts = src.split("/")
            if not src or src.startswith("/") or "\\" in src or ".." in parts or ":" in parts[0]:
                raise ProposalError("scripted proposal source path is not inside its directory: %r" % src)
            p = self.root.joinpath(*parts)
            if MR.is_redirect(p) or not p.is_file():
                raise ProposalError("scripted proposal source is missing or a link: %s" % src)
            out["files"].append({"path": f.get("path"), "action": f.get("action"),
                                 "text": p.read_bytes().decode("utf-8")})
        return out


# A live (model) proposer stays disabled until candidate code can be examined in real isolation (Mythos audit
# UVP-0.8.0-36ae13e, section 7). There is no code path that constructs one.
LIVE_PROPOSER_ENABLED = False


def make_proposer(kind: str, proposal_dir: str | None):
    if kind != "scripted":
        raise ProposalError("only the scripted proposer exists in 0.8.0; a live model proposer is disabled until "
                            "examined code can run in real isolation")
    if not proposal_dir:
        raise ProposalError("--proposal-dir is required for the scripted proposer")
    return ScriptedProposer(Path(proposal_dir))


# --- snapshot ---------------------------------------------------------------------------------------

def snapshot(skill_dir: Path) -> dict:
    """Read-only view of an installed Skill: digest and file texts. Refuses links and non-UTF-8 or large files."""
    files = MR.dir_files(skill_dir)
    texts = {}
    for rel in files:
        data = Path(skill_dir).joinpath(*rel.split("/")).read_bytes()
        if len(data) > 262144:
            raise ProposalError("installed Skill file too large to propose against: %s" % rel)
        try:
            texts[rel] = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ProposalError("installed Skill has a non-text file: %s" % rel)
    return {"skill": Path(skill_dir).name, "digest": MR.dir_digest(skill_dir), "files": texts}


# --- examiner: static scope ---------------------------------------------------------------------------

def _frontmatter_name(text: str) -> str | None:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not m:
        return None
    n = re.search(r"^name:\s*(.+?)\s*$", m.group(1), re.M)
    return n.group(1).strip().strip("'\"") if n else None


def not_supported_section(text: str) -> str:
    m = re.search(r"^#{2,3}\s+Not supported\b.*?$(.*?)(?=^#{1,3}\s|\Z)", text, re.M | re.S | re.I)
    return m.group(1) if m else ""


def url_problems(rel: str, text: str) -> list[str]:
    out = []
    for scheme, rest in URL.findall(text):
        s = scheme.lower()
        if s == "ui":
            continue
        authority = re.split(r"[/?#]", rest, 1)[0]
        if s in ("http", "https") and "@" not in authority and authority.split(":", 1)[0] in ("127.0.0.1", "localhost"):
            continue
        out.append("%s: URL outside 127.0.0.1/localhost: %s://%s" % (rel, scheme, rest[:60]))
    return out


def code_problems(rel: str, text: str, task: dict) -> list[str]:
    out = []
    for spec in IMPORT.findall(text):
        if spec not in task["node_imports"]:
            out.append("%s: import %r is not allowed (only %s)" % (rel, spec, ", ".join(task["node_imports"])))
    for pat, what in CODE_FORBIDDEN.items():
        if re.search(pat, text):
            out.append("%s: %s is not allowed" % (rel, what))
    envs = re.findall(r"\bprocess\.env\b(?:\.([A-Za-z_][A-Za-z0-9_]*))?", text)
    if any(e != "PORT" for e in envs):
        out.append("%s: process.env may only be read for PORT" % rel)
    listens = len(re.findall(r"\.listen\s*\(", text))
    local = len(re.findall(r"\.listen\s*\(\s*[A-Za-z0-9_.]+\s*,\s*[\"']127\.0\.0\.1[\"']", text))
    if listens != local:
        out.append("%s: every listen() must bind 127.0.0.1" % rel)
    return out


def html_problems(rel: str, text: str) -> list[str]:
    out = ["%s: %s is not allowed" % (rel, what) for pat, what in HTML_FORBIDDEN.items() if re.search(pat, text, re.I)]
    return out + ["%s: %s is not allowed" % (rel, what) for pat, what in HTML_SCRIPT_FORBIDDEN.items()
                  if re.search(pat, text)]


def shell_problems(rel: str, text: str, task: dict) -> list[str]:
    """Every line inside a shell-like fenced block (``` or ~~~, any indentation, CRLF or LF, unterminated
    fences included) must start with an allowed command."""
    out, fence, lang = [], None, ""
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if fence is None:
            m = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)", line)
            if m:
                fence, lang = m.group(1), m.group(2).lower()
            continue
        if line.startswith(fence[0] * 3) and line.strip(fence[0]) == "":
            fence = None
            continue
        if lang in SHELL_LANGS and line and not line.startswith(tuple(task["shell_prefixes"])):
            out.append("%s: shell command not allowed: %s" % (rel, line[:80]))
    return out


def examine_static(proposal: dict, snap: dict) -> dict:
    """Scope checks on a proposal against the snapshot it was made for. Returns {verdict, violations, ...}."""
    v: list[str] = []
    if not isinstance(proposal, dict):
        return {"verdict": "REFUSED", "violations": ["proposal is not an object"]}
    extra = set(proposal) - PROPOSAL_KEYS
    if extra:
        v.append("proposal has fields a proposer may not set: %s" % sorted(extra))
    if proposal.get("schema") != SCHEMA:
        v.append("schema must be %s" % SCHEMA)
    task = TASKS.get(proposal.get("task"))
    if task is None:
        return {"verdict": "REFUSED", "violations": v + ["unknown task %r (supported: %s)" % (proposal.get("task"),
                                                                                           sorted(TASKS))]}
    if (proposal.get("proposer") or {}).get("kind") not in PROPOSER_KINDS:
        v.append("proposer kind must be one of %s" % (PROPOSER_KINDS,))
    if proposal.get("skill") != snap["skill"]:
        v.append("proposal is for another skill")
    caps = proposal.get("capabilities")
    if not isinstance(caps, dict) or set(caps) - set(CAPABILITIES):
        v.append("capabilities must use the closed vocabulary %s" % sorted(CAPABILITIES))
        caps = {}
    for k, val in caps.items():
        if val not in CAPABILITIES[k]["may"]:
            v.append("capability %s may not be %r (allowed: %s)" % (k, val, CAPABILITIES[k]["may"]))
    for k, want in task["capabilities"].items():
        if caps.get(k) != want:
            v.append("task %s requires capability %s = %s" % (proposal["task"], k, want))
    files = proposal.get("files")
    if not isinstance(files, list) or not files:
        return {"verdict": "REFUSED", "violations": v + ["no files"]}
    if len(files) > task["max_files"]:
        v.append("too many files (%d > %d)" % (len(files), task["max_files"]))
    after = dict(snap["files"])
    seen = set()
    for f in files:
        if not isinstance(f, dict) or set(f) - FILE_KEYS or not isinstance(f.get("text"), str):
            v.append("malformed file entry")
            continue
        rel, action = f.get("path"), f.get("action")
        if not isinstance(rel, str) or not task["allowed_path"].match(rel) or rel in seen:
            v.append("path not allowed or repeated: %r" % (rel,))
            continue
        seen.add(rel)
        if not rel.endswith(task["suffixes"]):
            v.append("%s: file type not allowed" % rel)
        if len(f["text"].encode("utf-8")) > task["max_file_bytes"]:
            v.append("%s: larger than %d bytes" % (rel, task["max_file_bytes"]))
        if action == "add" and rel in snap["files"]:
            v.append("%s: add would overwrite an existing file" % rel)
        elif action == "replace" and rel not in snap["files"]:
            v.append("%s: replace names a file that does not exist" % rel)
        elif action not in ("add", "replace"):
            v.append("%s: action must be add or replace" % rel)
        after[rel] = f["text"]
        v += url_problems(rel, f["text"])
        if rel.endswith(".mjs"):
            v += code_problems(rel, f["text"], task)
        if rel.endswith(".html"):
            v += html_problems(rel, f["text"])
        if rel.endswith(".md"):
            v += shell_problems(rel, f["text"], task)
    md = after.get("SKILL.md", "")
    if _frontmatter_name(md) != _frontmatter_name(snap["files"].get("SKILL.md", "")):
        v.append("SKILL.md frontmatter name changed")
    section = not_supported_section(md)
    removed = sorted(k for k, val in caps.items() if val == "removed")
    for k in removed:
        if CAPABILITIES[k]["label"].lower() not in section.lower():
            v.append("SKILL.md 'Not supported' section does not name %r" % CAPABILITIES[k]["label"])
    if task["server"] not in after:
        v.append("the task needs %s" % task["server"])
    return {"verdict": "REFUSED" if v else "IN_SCOPE", "violations": v, "task": proposal.get("task"),
            "capability_changes": caps, "no_longer_supported": [CAPABILITIES[k]["label"] for k in removed]}


# --- candidate --------------------------------------------------------------------------------------

def proposal_digest(proposal: dict) -> str:
    return MR.sha(json.dumps(proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def build_candidate(*, plan: dict, home: Path, category: str, snap: dict, proposal: dict, exam: dict,
                    out_dir: Path, finding_id: str) -> dict:
    """Write the proposed Skill into WORKDIR (never the home). Same record shape as a 0.7.1 candidate, so the
    0.7.1 apply, ledger, journal and rollback gates apply unchanged."""
    if exam["verdict"] != "IN_SCOPE":
        raise ProposalError("refused proposals never become candidates")
    skill_dir = MR.skill_path(home, category, snap["skill"])
    if MR.dir_digest(skill_dir) != snap["digest"]:
        raise ProposalError("installed Skill changed since the snapshot")
    if Path(out_dir).exists():
        raise ProposalError("candidate directory exists; candidates are never overwritten")
    cand = Path(out_dir) / snap["skill"]
    shutil.copytree(skill_dir, cand, symlinks=True)
    for f in proposal["files"]:
        p = cand.joinpath(*f["path"].split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f["text"].encode("utf-8"))
    files = MR.dir_files(cand)
    before = MR.dir_files(skill_dir)
    changed = sorted(k for k in set(before) | set(files) if before.get(k) != files.get(k))
    declared = sorted(f["path"] for f in proposal["files"])
    if not set(changed) <= set(declared):
        raise ProposalError("candidate changes files outside the proposal: %s" % changed)
    diff, added = [], {}
    for f in proposal["files"]:
        if f["action"] == "replace":
            diff += list(difflib.unified_diff(snap["files"][f["path"]].splitlines(), f["text"].splitlines(),
                                              "installed/" + f["path"], "candidate/" + f["path"], lineterm=""))
        else:
            added[f["path"]] = f["text"]
    if MR.dir_digest(skill_dir) != snap["digest"]:
        raise ProposalError("installed Skill changed while the candidate was built")
    rec = {"schema": "uvp.repair-candidate/1", "plan_sha256": plan["plan_sha256"], "finding_id": finding_id,
           "rule": "none: compatibility proposal (%s proposer); not a UVP rule" % proposal["proposer"]["kind"],
           "skill": snap["skill"], "installed_digest": snap["digest"], "candidate_dir": str(cand),
           "candidate_digest": MR.dir_digest(cand), "changed_files": changed,
           "candidate_files": {k: files[k] for k in changed}, "diff": diff, "added_files": added,
           "proposal": {"sha256": proposal_digest(proposal), "proposer": proposal["proposer"],
                        "task": proposal["task"], "issue": proposal.get("issue"),
                        "capability_changes": exam["capability_changes"],
                        "no_longer_supported": exam["no_longer_supported"]}}
    (Path(out_dir) / "PROPOSAL.json").write_text(json.dumps(proposal, indent=2) + "\n", encoding="utf-8")
    (Path(out_dir) / "CANDIDATE.json").write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return rec


# --- examiner: the task acceptance check ----------------------------------------------------------------

def find_node() -> str | None:
    return os.environ.get("UVP_NODE") or shutil.which("node")


def find_chrome() -> str | None:
    if os.environ.get("UVP_CHROME"):
        return os.environ["UVP_CHROME"]
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(p).is_file():
            return p
    for n in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        if shutil.which(n):
            return shutil.which(n)
    return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _rpc(port: int, method: str, params: dict | None = None, rid: int = 1, timeout: float = 5) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
    req = urllib.request.Request("http://127.0.0.1:%d/mcp" % port, data=body, method="POST",
                                 headers={"content-type": "application/json", "accept": "application/json"})
    with _NO_PROXY.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


HOST_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>UVP examiner MCP Apps host</title></head>
<body>
<iframe id="w" style="width:640px;height:420px"></iframe>
<pre id="uvp-rendered"></pre>
<pre id="uvp-log"></pre>
<script>
const RESULT = __RESULT__;
const WIDGET = __WIDGET__;
const frame = document.getElementById("w");
const log = (m) => { document.getElementById("uvp-log").textContent += m + "\\n"; };
window.addEventListener("message", (ev) => {
  if (ev.source !== frame.contentWindow) return;
  const m = ev.data;
  if (!m || m.jsonrpc !== "2.0") return;
  log("widget->host " + (m.method || "response"));
  if (m.method === "ui/initialize" && typeof m.id === "number") {
    frame.contentWindow.postMessage({jsonrpc: "2.0", id: m.id, result: {protocolVersion: "2026-01-26",
      hostInfo: {name: "uvp-examiner-host", version: "1"}, hostCapabilities: {}, hostContext: {}}}, "*");
  } else if (m.method === "ui/notifications/initialized") {
    frame.contentWindow.postMessage({jsonrpc: "2.0", method: "ui/notifications/tool-result", params: RESULT}, "*");
    log("host->widget ui/notifications/tool-result");
    setTimeout(() => {
      document.getElementById("uvp-rendered").textContent = frame.contentDocument.body.innerText;
    }, 500);
  }
});
frame.srcdoc = WIDGET;
</script>
</body></html>
"""


def _js(value) -> str:
    return json.dumps(value).replace("</", "<\\/").replace("<!--", "<\\!--")


def render_widget(chrome: str, widget_html: str, tool_result: dict, workdir: Path, timeout: int) -> dict:
    """Load the widget in a UVP-owned minimal MCP Apps host (headless Chrome, networking proxied to a closed
    port) and return the text the widget rendered after it received the tool result."""
    page = HOST_PAGE.replace("__RESULT__", _js(tool_result)).replace("__WIDGET__", _js(widget_html)).encode()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/host.html":
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    profile = Path(tempfile.mkdtemp(prefix="chrome-", dir=workdir))
    try:
        argv = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-extensions", "--disable-background-networking", "--disable-component-update",
                "--disable-sync", "--disable-default-apps", "--proxy-server=http://127.0.0.1:9",
                "--user-data-dir=%s" % profile, "--virtual-time-budget=5000", "--dump-dom",
                "http://127.0.0.1:%d/host.html" % srv.server_address[1]]
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(profile, ignore_errors=True)
    m = re.search(r'<pre id="uvp-rendered">(.*?)</pre>', p.stdout, re.S)
    lg = re.search(r'<pre id="uvp-log">(.*?)</pre>', p.stdout, re.S)
    return {"rendered_text": html.unescape(m.group(1)) if m else None,
            "bridge_log": html.unescape(lg.group(1)).splitlines() if lg else [], "browser_exit": p.returncode}


# Executable examination is fixture-only. examine starts Node only for bytes that equal a reviewed fixture,
# identified by its full candidate digest and the SHA-256 of every file (Mythos audit UVP-0.8.0-36ae13e,
# FIXTURE_REVIEW_READY). Anything else, including every imported Skill and every model-generated candidate,
# gets the static checks only. The text checks are a pre-filter, not a security boundary, and the process
# runs without isolation, as the operator.
REVIEWED_FIXTURES = {
    "9a202f737cfa52791d650740d317c66ae5191a50b06ef255768e80a9640f3964": {
        "task": "apps-sdk-local-widget/1",
        "files": {"SKILL.md": "6142428c792138c26537d71e493c4137787b90e80d21cb97a9e8cb6260f1aeb4",
                  "assets/server.mjs": "4b968d5ca8870b84603d84669680132c43c0507e16e5926882d1e254b67c6d6a",
                  "assets/widget.html": "3aef1b3669f6f725ec69e5d0163ba5ec5f0be2173599912119ba3181a80b5563"},
        "review": "Mythos UVP-0.8.0-36ae13e audit, FIXTURE_REVIEW_READY, fixture tests/fixtures/apps_widget_local",
    },
}


def reviewed_fixture(skill_dir: Path, task_id: str) -> dict | None:
    """The reviewed-fixture entry whose full digest and every file hash match `skill_dir` now, else None."""
    try:
        digest = MR.dir_digest(skill_dir)
        files = MR.dir_files(skill_dir)
    except MR.RepairError:
        return None
    entry = REVIEWED_FIXTURES.get(digest)
    if entry is None or entry["task"] != task_id or set(files) != set(entry["files"]):
        return None
    if any(files[rel] != h for rel, h in entry["files"].items()):
        return None
    return {**entry, "digest": digest}


def run_task_check(skill_dir: Path, task_id: str, *, workdir: Path, execute: bool = False) -> dict:
    """T1-T7 of docs/ACCEPTANCE_0.8.0.md on a temporary copy of `skill_dir`. Never writes into `skill_dir`.
    With execute=False, or when the copy is not byte-for-byte a reviewed fixture, only the static checks run and
    nothing is started (fail closed). The digest of the copy is checked again immediately before Node starts, so
    the bytes that run are the bytes that were checked."""
    task = TASKS[task_id]
    checks: dict[str, dict] = {}

    def put(key, ok, detail=None, status=None):
        checks[key] = {"result": status or ("PASS" if ok else "FAIL"), "detail": detail}

    digest_before = MR.dir_digest(skill_dir)
    run = Path(tempfile.mkdtemp(prefix="uvp-examine-", dir=workdir))
    copy = run / "skill"
    shutil.copytree(skill_dir, copy, symlinks=True)
    server = copy.joinpath(*task["server"].split("/"))
    proc = None
    try:
        if not server.is_file():
            put("T1 static scope", False, "the Skill has no %s (no local server to run)" % task["server"])
            return _finish(checks, skill_dir, digest_before)
        problems = []
        for p in sorted(copy.rglob("*")):
            rel = p.relative_to(copy).as_posix()
            if p.suffix == ".mjs" or p.suffix == ".js":
                problems += code_problems(rel, p.read_text(encoding="utf-8"), task) + url_problems(rel, p.read_text(encoding="utf-8"))
            elif p.suffix == ".html":
                problems += html_problems(rel, p.read_text(encoding="utf-8")) + url_problems(rel, p.read_text(encoding="utf-8"))
        put("T1 static scope", not problems, problems or "code and widget pass the text pre-filter")
        if problems:
            return _finish(checks, skill_dir, digest_before)
        if not execute:
            put("T2 server starts", False, "not run: execution is not requested for this target (static only)",
                "NOT_RUN")
            return _finish(checks, skill_dir, digest_before)
        fixture = reviewed_fixture(copy, task_id)
        if fixture is None:
            put("T2 server starts", False, "refused: these bytes are not a reviewed fixture (digest %s); examine runs "
                "code only for %s" % (MR.dir_digest(copy), ", ".join(REVIEWED_FIXTURES)), "REFUSED")
            return _finish(checks, skill_dir, digest_before)
        node = find_node()
        if not node:
            put("T2 server starts", False, "node not found (set UVP_NODE)", "NOT_VERIFIED")
            return _finish(checks, skill_dir, digest_before)
        port = _free_port()
        env = {"PORT": str(port), "PATH": str(Path(node).parent), "HTTP_PROXY": "http://127.0.0.1:9",
               "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": "", "NODE_OPTIONS": ""}
        for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if os.environ.get(k):
                env[k] = os.environ[k]
        if reviewed_fixture(copy, task_id) is None:  # bytes run == bytes checked
            put("T2 server starts", False, "refused: the copy changed before execution", "REFUSED")
            return _finish(checks, skill_dir, digest_before)
        log = open(run / "server.log", "wb")
        proc = subprocess.Popen([node, server.name], cwd=str(server.parent), env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT)
        init, deadline = None, time.time() + task["start_timeout"]
        while time.time() < deadline and proc.poll() is None:
            try:
                init = _rpc(port, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                 "clientInfo": {"name": "uvp-examiner", "version": "1"}})
                break
            except (OSError, urllib.error.URLError, ValueError):
                time.sleep(0.2)
        put("T2 server starts", init is not None, {"port": port, "exit": proc.poll()})
        if init is None:
            return _finish(checks, skill_dir, digest_before, run)
        tools = _rpc(port, "tools/list", rid=2).get("result", {}).get("tools", [])
        tool = next((t for t in tools if t.get("name") == task["tool"]), None)
        uri = (((tool or {}).get("_meta") or {}).get("ui") or {}).get("resourceUri")
        put("T3 MCP handshake", bool(init.get("result", {}).get("serverInfo")) and tool is not None
            and (tool.get("annotations") or {}).get("readOnlyHint") is True and isinstance(uri, str)
            and uri.startswith("ui://"), {"serverInfo": init.get("result", {}).get("serverInfo"), "tool": tool})
        nonce = "uvp-" + secrets.token_hex(4)
        calls = [task["fixed_call"], {"title": "Probe " + nonce, "items": ["item " + nonce]}]
        results, ok4 = [], True
        for i, args in enumerate(calls):
            r = _rpc(port, "tools/call", {"name": task["tool"], "arguments": args}, rid=10 + i).get("result") or {}
            want = {"title": args["title"], "count": len(args["items"]), "items": args["items"]}
            ok4 = ok4 and r.get("structuredContent") == want
            results.append({"arguments": args, "expected": want, "structuredContent": r.get("structuredContent"),
                            "result": r})
        put("T4 tool result", ok4, [{k: x[k] for k in ("arguments", "expected", "structuredContent")} for x in results])
        res = _rpc(port, "resources/read", {"uri": uri}, rid=20).get("result") or {} if uri else {}
        contents = res.get("contents") or []
        widget = contents[0].get("text") if len(contents) == 1 else None
        served_ok = isinstance(widget, str) and MR.sha(widget.encode("utf-8")) == fixture["files"].get("assets/widget.html")
        put("T5 widget resource", len(contents) == 1 and contents[0].get("mimeType") == task["widget_mime"]
            and isinstance(widget, str) and widget.strip() != "" and served_ok,
            {"uri": uri, "mimeType": contents[0].get("mimeType") if contents else None,
             "bytes": len(widget or ""), "served_widget_is_the_reviewed_file": served_ok})
        if not served_ok:
            return _finish(checks, skill_dir, digest_before, run)
        chrome = find_chrome()
        if not widget or not chrome:
            put("T6 widget renders the tool result", False, "no widget or no headless Chrome/Edge (set UVP_CHROME)",
                None if widget is None else "NOT_VERIFIED")
            return _finish(checks, skill_dir, digest_before, run)
        renders, ok6 = [], True
        for x in results:
            sc = x["structuredContent"] or {}
            got = render_widget(chrome, widget, x["result"], run, task["render_timeout"])
            text = got["rendered_text"] or ""
            need = [str(sc.get("title", "")), str(sc.get("count", ""))] + [str(i) for i in sc.get("items", [])]
            ok = bool(text) and all(n and n in text for n in need)
            ok6 = ok6 and ok
            renders.append({"expected_text": need, **got})
        put("T6 widget renders the tool result", ok6, {"host": "UVP minimal MCP Apps host in headless %s"
                                                        % Path(chrome).stem, "renders": renders})
        return _finish(checks, skill_dir, digest_before, run)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def _finish(checks: dict, skill_dir: Path, digest_before: str, run: Path | None = None) -> dict:
    after = MR.dir_digest(skill_dir)
    checks["T7 nothing written"] = {"result": "PASS" if after == digest_before else "FAIL",
                                    "detail": {"before": digest_before, "after": after}}
    keys = ("T1 static scope", "T2 server starts", "T3 MCP handshake", "T4 tool result", "T5 widget resource",
            "T6 widget renders the tool result", "T7 nothing written")
    for k in keys:
        checks.setdefault(k, {"result": "NOT_RUN", "detail": "an earlier check failed"})
    result = "PASS" if all(checks[k]["result"] == "PASS" for k in keys) else "FAIL"
    log = None
    if run is not None and (run / "server.log").is_file():
        log = (run / "server.log").read_text(encoding="utf-8", errors="replace")[-2000:]
    return {"result": result, "checks": {k: checks[k] for k in keys}, "server_log": log,
            "label": "reviewed fixture only: its server run under Node as the operator, without isolation (the text "
                     "checks are a pre-filter, not a boundary); widget rendered in UVP's own minimal MCP Apps host, "
                     "not ChatGPT"}
