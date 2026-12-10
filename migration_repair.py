"""Migration Doctor -> Repair Plan -> Approved Repair -> Hermes Verification -> Rollback (engine).

Operates on Skills that the official Hermes `agent-importers` plugin (`hermes import-agent`) already
copied into a disposable Hermes home (one carrying UVP's `.uvp-disposable` marker). UVP does not import,
modify or re-implement the importer.

Outcome model (never collapsed into one boolean):
  INSTALL_INTEGRITY        the importer's own result. The Doctor CLI does not check it: it reports
                           NOT_VERIFIED and leaves the gate out of the required set
  RUNTIME_VERIFICATION     a fresh process in the home's own Hermes runtime located every Skill, and the
                           name that Skill's own SKILL.md declares is in Hermes's catalog and resolves
                           back to that same folder (NOT_VERIFIED if it did not run)
  FUNCTIONAL_COMPATIBILITY every linked local document opens and nothing required is unverified
  REPAIR_VERIFICATION      after an approved repair, the repaired Skill re-checks clean
Any FAIL or NOT_VERIFIED in a required gate makes the final gate HOLD.

Ported for 0.7.1 from the v0.7.0 snapshot (e8999db) with these changes:
- The runtime check uses only the Skill-catalog and file-safety helpers that the Hermes plugin guide
  lists as public and covered by its compatibility contract (`tools.skills_tool.find_all_skills`,
  `skill_search_dirs`, `locate_skill`, `skill_lookup_path_error`, `agent.file_safety.get_read_block_error`).
  It no longer calls `skill_view` (which may preprocess Skill text) or `agent.skill_commands`.
- Skill, candidate, backup and origin trees refuse symlinks, junctions, other reparse points and hard links;
  the Skill folder path and every origin path component are checked too, and operator paths go through the
  catalog line's `port_core.checked_local_path`.
- RES-LOCAL-1 copies only Markdown or text documents, and never a file the catalog deny list or the staging
  credential list names; the candidate review shows the added file's text.
- Apply restores the original Skill when the swap fails; rollback acts only on the Skill folder and backup
  that the work directory names, refuses a Skill that changed after the repair, runs once, and reports a
  per-file byte comparison with the pre-repair bytes.
Repair rules: RES-LOCAL-1 v1 (unchanged from v0.7.0) and, from 0.8.0 live case 1, RES-ASSET-1 v1 (restore a file a
`${CLAUDE_PLUGIN_ROOT}` path names, byte-for-byte from the pinned commit, into assets/; static file types only), and
ARGS-INSTR-1 v1 (a prose line whose whole value is `$ARGUMENTS` points at the instruction Hermes appends instead;
docs/ACCEPTANCE_ARGS_INSTR_0.8.0.md).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from install_ops import MARKER
from port_core import PortError, _ignored, checked_local_path, checked_path
from uvp_p6_stage import _secret_like

PASS, FAIL, NOT_VERIFIED, NOT_APPLICABLE = "PASS", "FAIL", "NOT_VERIFIED", "NOT_APPLICABLE"
CLASSIFICATIONS = ("DETERMINISTIC_REPAIR_AVAILABLE", "REQUIRES_USER_DECISION", "DEPENDENCY_ACTION_REQUIRED",
                   "UNSUPPORTED", "INSUFFICIENT_EVIDENCE")
VERIFIER_VERSION = "uvp.doctor.hermes-public-catalog/2"
MAX_ORIGIN_FILE = 262144
DOC_SUFFIXES = (".md", ".markdown", ".txt")
NOTICE = ("<!-- Added by Universal Plugin Port repair RES-LOCAL-1 v1: copied from {origin} (sha256 {sha}) so Hermes "
          "skill_view can open it. Apache-2.0 section 4(b) change notice. -->\n")
CONNECTOR_NOTE = ("> **UVP note:** this file only explains connectors. In this Hermes import the connectors are NOT "
                  "connected; no MCP server, OAuth grant or credential was configured.\n\n")


class RepairError(RuntimeError):
    pass


class RollbackFailed(RepairError):
    """A rollback that stopped part-way. `attempt` is what was recorded in the journal."""

    def __init__(self, message: str, attempt: dict):
        super().__init__(message)
        self.attempt = attempt


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def is_redirect(p: Path) -> bool:
    try:
        checked_path(Path(p))
    except PortError:
        return True
    return False


def plain_dir(path: Path) -> Path:
    """An absolute directory path with no linked component anywhere along it."""
    try:
        p = checked_local_path(Path(path))
    except PortError as exc:
        raise RepairError("%s: %s" % (exc, path))
    if not p.is_dir():
        raise RepairError("not a directory: %s" % p)
    return p


def dir_files(root: Path) -> dict[str, str]:
    """relpath -> sha256 for every file; refuses links, junctions, hard links and non-regular entries."""
    root = Path(root)
    try:
        entry = checked_path(root)
    except PortError:
        entry = None
    if entry is None or not stat.S_ISDIR(entry.st_mode):
        raise RepairError("not a real directory: %s" % root)
    out = {}
    for base, dirs, files in os.walk(root, followlinks=False):
        for n in sorted(dirs) + sorted(files):
            p = Path(base) / n
            try:
                info = checked_path(p)
            except PortError:
                raise RepairError("symlink or junction inside %s: %s" % (root, p.relative_to(root).as_posix()))
            if n in files and (info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise RepairError("hard link or non-regular file inside %s: %s" % (root, p.relative_to(root).as_posix()))
        for n in files:
            p = Path(base) / n
            out[p.relative_to(root).as_posix()] = sha(p.read_bytes())
    return dict(sorted(out.items()))


def dir_digest(root: Path) -> str:
    return sha("".join("%s\0%s\n" % kv for kv in dir_files(root).items()).encode())


def body_digest(obj: dict, key: str) -> str:
    body = {k: v for k, v in obj.items() if k != key}
    return sha(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


# --- static scan (no execution) -------------------------------------------------------------------

# Inline Markdown links in SKILL.md, with an optional "title". Reference-style links, links in other Skill
# files and links inside the copied document are not scanned (see docs/MIGRATION_DOCTOR.md).
LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"\n]*\")?\)")
PIP = re.compile(r"(?:uv pip install|pip(?:3)? install|python3? -m pip install)\s+([^\n`]+)")
SYSTEM = re.compile(r"(?:brew install|apt-get install(?: -y)?|apt install(?: -y)?)\s+([^\n`]+)")
TOOLS = re.compile(r"`(pdftoppm|pdftotext|libreoffice|soffice|ffmpeg|node|npm|uv|docker|git|gh)`")
ARGS = re.compile(r"\$ARGUMENTS")
# A Claude Code plugin-root path, e.g. `${CLAUDE_PLUGIN_ROOT}/skills/dashboard.html`. Hermes v1.0.0 substitutes only
# ${HERMES_SKILL_DIR} and ${HERMES_SESSION_ID} (agent/skill_preprocessing.py), so the text stays literal.
PLUGIN_ROOT_REF = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT\}/([A-Za-z0-9._/-]+[A-Za-z0-9_-])")


def local_links(body: str) -> list[str]:
    out = []
    for m in LINK.finditer(body):
        link = m.group(1).split("#", 1)[0]
        if link and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", link) and link not in out:
            out.append(link)
    return out


def static_scan(root: Path) -> dict:
    """Static facts about one imported Skill folder (ported from v0.7.0 scripts/p615_skill_compat_report.py)."""
    files = dir_files(root)
    body = (Path(root) / "SKILL.md").read_text(encoding="utf-8")
    return {
        "skill": Path(root).name,
        "files": len(files),
        "links": local_links(body),
        "python_packages_declared": sorted({w for m in PIP.finditer(body) for w in m.group(1).split() if not w.startswith("-")}),
        "system_packages_declared": sorted({w for m in SYSTEM.finditer(body) for w in m.group(1).split() if not w.startswith("-")}),
        "external_tools_referenced": sorted(set(TOOLS.findall(body))),
        "host_argument_tokens": sorted(set(ARGS.findall(body))),
        "plugin_root_refs": sorted(set(PLUGIN_ROOT_REF.findall(body))),
        "runtime_behavior": "NOT_EXECUTED (static analysis only)",
    }


# --- runtime check in the target home's own Hermes runtime ----------------------------------------
# Only names the Hermes plugin guide documents as public ("Read the skill catalog", "Check file paths and
# read YAML with Hermes's own helpers"). The link check follows what Hermes's skill_view does for
# `file_path`: refuse '..' and absolute paths, stay inside the Skill folder, require a file, and honour
# Hermes's read block list. It reads bytes only; no Skill text is rendered or executed.
#
# Catalog check (P2-01). Hermes catalogs a Skill under the `name` its SKILL.md declares (the folder name
# only when the frontmatter has no `name`), so an imported folder `x` may be listed as `ns::x`. Once the
# Skill is located by its folder name, the verifier reads the declared name from THAT SKILL.md, requires it
# in the catalog, and requires Hermes to resolve that catalog name back to the same SKILL.md. A matching
# name that resolves to another folder, an ambiguous name, or a frontmatter that does not parse with
# Hermes's YAML loader fails closed (Hermes itself would fall back to line splitting; UVP does not guess).

HERMES_VERIFIER = r"""
import json, os, re, stat, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tools.skills_tool import find_all_skills, locate_skill, skill_lookup_path_error, skill_search_dirs
from agent.file_safety import get_read_block_error
from hermes_yaml import safe_load
req = json.loads(sys.argv[2])
catalog = {s["name"] for s in find_all_skills()}
roots, _active = skill_search_dirs()
out = {"verifier": "%s", "skills": {}}

def declared_name(skill_md):
    # Same fence and 4000-character window as Hermes's catalog scan; YAML through Hermes's public loader.
    text = Path(skill_md).read_bytes().decode("utf-8", "replace")[:4000].removeprefix("\ufeff")
    end = re.search(r"\n---\s*\n", text[3:]) if text.startswith("---") else None
    if not end:
        return Path(skill_md).parent.name, None
    try:
        fm = safe_load(text[3:end.start() + 3])
    except Exception as exc:
        return None, "frontmatter does not parse: %%s" %% type(exc).__name__
    if fm is None:
        fm = {}
    if not isinstance(fm, dict):
        return None, "frontmatter is not a mapping"
    if "name" not in fm:
        return Path(skill_md).parent.name, None
    if not isinstance(fm["name"], str) or not fm["name"].strip():
        return None, "declared name is not a non-empty string"
    return fm["name"], None

def same_file(a, b):
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))

for name, links in sorted(req["skills"].items()):
    row = {"folder_name": name, "declared_name": None, "in_catalog": False, "catalog_error": None,
           "located": False, "error": None, "links": {}}
    err = skill_lookup_path_error(name)
    error, skill_dir, skill_md = (err, None, None) if err else locate_skill(name, None, roots)
    if error is None and skill_md is not None:
        row["located"] = True
        row["skill_dir"] = str(skill_dir)
        declared, derr = declared_name(skill_md)
        row["declared_name"] = declared
        if derr is not None:
            row["catalog_error"] = derr
        elif declared not in catalog:
            row["catalog_error"] = "declared name %%r is not in the Hermes catalog" %% declared
        elif (perr := skill_lookup_path_error(declared)) is not None:
            row["catalog_error"] = "declared name refused by skill_lookup_path_error: " + perr
        else:
            cerr, cdir, cmd = locate_skill(declared, None, roots)
            if cerr is None and cmd is not None and same_file(cmd, skill_md):
                row["in_catalog"] = True
            else:
                row["catalog_error"] = ("catalog name %%r resolves to %%s, not the located folder" %% (declared, cdir)
                                        if cerr is None else "catalog name %%r does not resolve: %%s" %% (declared, str(cerr)[:200]))
    else:
        row["error"] = str(error)[:300]
    for link in links:
        res = {"opens": False, "error": None, "says_not_connected": False}
        if not row["located"]:
            res["error"] = "skill not located"
        elif (perr := skill_lookup_path_error(link)) is not None:
            res["error"] = "refused by skill_lookup_path_error: " + perr
        else:
            base = Path(skill_dir).resolve()
            target = Path(skill_dir) / link
            try:
                info = os.lstat(target)
                linked = stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                inside = target.resolve().is_relative_to(base)
            except OSError:
                info, linked, inside = None, False, True
            if info is None or not stat.S_ISREG(info.st_mode):
                res["error"] = "no regular file at '%%s' in skill '%%s'" %% (link, name)
            elif linked or not inside:
                res["error"] = "path is a link or leaves the skill directory (UVP check)"
            elif (berr := get_read_block_error(str(target.resolve()))) is not None:
                res["error"] = "blocked by get_read_block_error: " + str(berr)[:200]
            else:
                data = target.read_bytes()
                res.update(opens=True, sha256=__import__("hashlib").sha256(data).hexdigest(),
                           says_not_connected=b"NOT connected" in data)
        row["links"][link] = res
    out["skills"][name] = row
print(json.dumps(out))
""" % VERIFIER_VERSION


def run_hermes_verifier(home: Path, skills: dict[str, list[str]], hermes_python: str | None, hermes_src: str | None,
                        timeout: int = 300, skills_root: Path | None = None) -> dict:
    """`skills` maps Skill name -> local links to try. Never raises: returns {"status": PASS|FAIL|NOT_VERIFIED, ...}.
    With `skills_root`, a Skill that Hermes resolves to any other folder (a same-named project or external Skill
    in a higher-precedence tier) counts as not located, and its links as not checked."""
    if not hermes_python or not Path(hermes_python).is_file():
        return {"status": NOT_VERIFIED, "reason": "Hermes Python interpreter unavailable"}
    if not hermes_src or not Path(hermes_src).is_dir():
        return {"status": NOT_VERIFIED, "reason": "Hermes source directory unavailable"}
    env = {**os.environ, "HERMES_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        p = subprocess.run([hermes_python, "-I", "-c", HERMES_VERIFIER, hermes_src, json.dumps({"skills": skills})],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                           timeout=timeout, stdin=subprocess.DEVNULL, cwd=str(home))
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": FAIL, "reason": "verifier did not run: %s" % type(exc).__name__}
    if p.returncode != 0:
        return {"status": FAIL, "reason": "verifier exited %d" % p.returncode, "stderr": p.stderr[-600:]}
    try:
        data = json.loads(p.stdout.strip().splitlines()[-1])
        rows = data["skills"]
        if data.get("verifier") != VERIFIER_VERSION or set(rows) != set(skills):
            raise ValueError("unexpected verifier output")
        for name, r in rows.items():
            if not isinstance(r.get("located"), bool) or not isinstance(r.get("in_catalog"), bool) \
                    or r.get("folder_name") != name or not isinstance(r.get("links"), dict) \
                    or set(r["links"]) != set(skills[name]):
                raise ValueError("uninterpretable skill result")
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        return {"status": FAIL, "reason": "malformed verifier output: %s" % exc, "stdout": p.stdout[-600:]}
    if skills_root is not None:
        for name, r in rows.items():
            expected = os.path.normcase(os.path.abspath(Path(skills_root) / name))
            got = os.path.normcase(os.path.abspath(r.get("skill_dir") or ""))
            if r["located"] and got != expected:
                r.update(located=False, error="Hermes resolved %r to %s, not the imported folder" % (name, r.get("skill_dir")))
                for v in r["links"].values():
                    v.update(opens=False, error="not checked: Hermes resolved another folder")
    data["status"] = PASS if all(r["located"] and r["in_catalog"] for r in rows.values()) else FAIL
    return data


def evaluate_gates(*, install_ok: bool | None, install_detail: dict, runtime: dict, static: dict[str, dict],
                   require_runtime: bool = True, repair: dict | None = None) -> dict:
    """`install_ok=None` means the importer's result was not checked: the gate is NOT_VERIFIED and not required."""
    gates = {"INSTALL_INTEGRITY": NOT_VERIFIED if install_ok is None else PASS if install_ok else FAIL}
    rt = runtime.get("status", NOT_VERIFIED)
    gates["RUNTIME_VERIFICATION"] = rt
    per_skill = {}
    for name, info in static.items():
        if rt != PASS:
            per_skill[name] = {"status": NOT_VERIFIED, "why": "runtime verification is %s" % rt}
            continue
        row = runtime["skills"].get(name, {})
        broken = sorted(l for l, v in row.get("links", {}).items() if not v["opens"])
        deps = info.get("python_packages_declared", []) + info.get("system_packages_declared", []) + \
            info.get("external_tools_referenced", [])
        if not row.get("located"):
            per_skill[name] = {"status": FAIL, "why": "Hermes could not locate the Skill"}
        elif broken:
            per_skill[name] = {"status": FAIL, "why": "linked documents do not open in Hermes", "broken": broken}
        elif info.get("plugin_root_refs"):
            per_skill[name] = {"status": FAIL, "why": "${CLAUDE_PLUGIN_ROOT} paths stay literal in Hermes",
                               "plugin_root_refs": info["plugin_root_refs"]}
        elif deps:
            per_skill[name] = {"status": NOT_VERIFIED, "why": "declared dependencies/tools were not installed or checked",
                               "dependencies": sorted(set(deps))}
        else:
            per_skill[name] = {"status": PASS, "why": "located; every linked local document opens; no declared dependency"}
    statuses = {v["status"] for v in per_skill.values()}
    gates["FUNCTIONAL_COMPATIBILITY"] = FAIL if FAIL in statuses else NOT_VERIFIED if (NOT_VERIFIED in statuses or not statuses) else PASS
    gates["REPAIR_VERIFICATION"] = (repair or {}).get("status", NOT_APPLICABLE)
    required = (["INSTALL_INTEGRITY"] if install_ok is not None else []) + ["FUNCTIONAL_COMPATIBILITY"] + (["RUNTIME_VERIFICATION"] if require_runtime else [])
    if repair is not None:
        required.append("REPAIR_VERIFICATION")
    final = "PASS" if all(gates[g] == PASS for g in required) else "HOLD"
    return {"gates": gates, "required": required, "final_gate": final, "functional_by_skill": per_skill,
            "install_detail": install_detail}


# --- Doctor findings -------------------------------------------------------------------------------

def doctor_findings(runtime: dict, static: dict[str, dict]) -> list[dict]:
    out = []
    for name, row in sorted((runtime.get("skills") or {}).items()):
        for link, v in sorted(row.get("links", {}).items()):
            if not v["opens"]:
                out.append({"finding_id": "F-RES-%s-%s" % (name, sha(link.encode())[:8]), "kind": "BROKEN_RELATIVE_RESOURCE",
                            "skill": name, "link": link, "hermes_error": v.get("error"),
                            "reproduction": "skill_view(%r, file_path=%r)" % (name, link)})
    for name, info in sorted(static.items()):
        deps = sorted(set(info.get("python_packages_declared", []) + info.get("system_packages_declared", [])
                          + info.get("external_tools_referenced", [])))
        if deps:
            out.append({"finding_id": "F-DEP-%s" % name, "kind": "DECLARED_DEPENDENCIES_UNVERIFIED", "skill": name,
                        "dependencies": deps, "reproduction": "static scan of SKILL.md (no execution)"})
        for ref in info.get("plugin_root_refs") or []:
            out.append({"finding_id": "F-PRR-%s-%s" % (name, sha(ref.encode())[:8]), "kind": "HOST_PLUGIN_ROOT_RESOURCE",
                        "skill": name, "link": "${CLAUDE_PLUGIN_ROOT}/" + ref, "plugin_rel": ref,
                        "hermes_error": "Hermes does not substitute ${CLAUDE_PLUGIN_ROOT}; the path stays literal",
                        "reproduction": "static scan of SKILL.md (Hermes substitutes only ${HERMES_SKILL_DIR} and "
                                        "${HERMES_SESSION_ID})"})
        if info.get("host_argument_tokens"):
            out.append({"finding_id": "F-ARG-%s" % name, "kind": "HOST_ARGUMENT_TOKEN", "skill": name,
                        "tokens": info["host_argument_tokens"], "slash_key_resolves": NOT_VERIFIED,
                        "reproduction": "static scan of SKILL.md; slash resolution is not checked (no public Hermes API)"})
    return out


# --- Repair Planner ---------------------------------------------------------------------------------

RULES = {"RES-LOCAL-1": {"version": 1, "source": "P6.14 adapt_package.py RES-LOCAL-1; unchanged from v0.7.0"},
         "RES-ASSET-1": {"version": 1, "source": "0.8.0 live case 1 (C-04): restore a ${CLAUDE_PLUGIN_ROOT} file "
                                                 "byte-for-byte from the pinned commit into assets/"},
         "ARGS-INSTR-1": {"version": 1, "source": "0.8.0: a prose line whose whole value is $ARGUMENTS points at the "
                                                  "instruction Hermes appends (docs/ACCEPTANCE_ARGS_INSTR_0.8.0.md)"}}
# RES-ASSET-1 copies only these static file types, unchanged, up to MAX_ORIGIN_FILE bytes. No scripts, no config,
# no package manifests.
ASSET_SUFFIXES = (".html", ".htm", ".css", ".md", ".markdown", ".txt", ".csv", ".json", ".svg", ".png", ".jpg",
                  ".jpeg", ".gif", ".webp")


@dataclass
class RepairProposal:
    finding_id: str
    reproduction: str
    root_cause: str
    classification: str
    evidence: list = field(default_factory=list)
    confidence: str = "HIGH"
    rule_id: str | None = None
    rule_version: int | None = None
    files: list = field(default_factory=list)
    preconditions: list = field(default_factory=list)
    expected_after: str = ""
    acceptance_tests: list = field(default_factory=list)
    rollback: str = ""
    unresolved: list = field(default_factory=list)
    human_approval_required: bool = True


def plan_repairs(findings: list[dict], *, home: Path, agent_category: str, origins: dict[str, dict]) -> dict:
    """`origins[skill] = {"root": pinned source dir, "skill_rel": path of the Skill in it, "commit": sha}`."""
    proposals = []
    for f in findings:
        if f["kind"] == "BROKEN_RELATIVE_RESOURCE":
            proposals.append(asdict(_plan_res_local(f, home=home, category=agent_category, origin=origins.get(f["skill"]))))
        elif f["kind"] == "HOST_PLUGIN_ROOT_RESOURCE":
            proposals.append(asdict(_plan_res_asset(f, home=home, category=agent_category, origin=origins.get(f["skill"]))))
        elif f["kind"] == "DECLARED_DEPENDENCIES_UNVERIFIED":
            proposals.append(asdict(RepairProposal(
                f["finding_id"], f["reproduction"], "Skill instructions require packages/tools Hermes does not provide",
                "DEPENDENCY_ACTION_REQUIRED", evidence=[{"dependencies": f["dependencies"]}], confidence="MEDIUM",
                expected_after="unchanged; the operator installs or declines the dependencies",
                unresolved=["UVP never installs packages or system tools"] + f["dependencies"])))
        elif f["kind"] == "HOST_ARGUMENT_TOKEN":
            proposals.append(asdict(_plan_args_instr(f, home=home, category=agent_category)))
        else:
            proposals.append(asdict(RepairProposal(f["finding_id"], f.get("reproduction", ""), "unknown", "UNSUPPORTED")))
    plan = {"schema": "uvp.repair-plan/1", "home": str(home), "category": agent_category,
            "rules": RULES, "proposals": proposals}
    plan["plan_sha256"] = body_digest(plan, "plan_sha256")
    return plan


def _origin_parts(rel: str) -> tuple[str, ...] | None:
    if not isinstance(rel, str) or not rel or "\\" in rel or rel.startswith("/") or re.match(r"^[a-zA-Z]:", rel):
        return None
    parts = tuple(x for x in rel.split("/") if x not in ("", "."))
    return None if not parts or ".." in parts else parts


def _link_span(link: str) -> re.Pattern:
    """`](link` followed by `)`, `#anchor` or a "title", as LINK matches it."""
    return re.compile(re.escape("](%s" % link) + r'(?=[)#]|\s+")')


def _plan_res_local(f: dict, *, home: Path, category: str, origin: dict | None) -> RepairProposal:
    p = RepairProposal(f["finding_id"], f["reproduction"], "relative link leaves the Skill folder; Hermes skill_view "
                       "refuses '..' traversal", "INSUFFICIENT_EVIDENCE",
                       evidence=[{"hermes_error": f.get("hermes_error"), "link": f["link"]}])
    link = f["link"]
    skill_dir = Path(home) / "skills" / category / f["skill"]
    if "://" in link or link.startswith(("/", "\\")) or ":" in link.split("/")[0] or "\\" in link:
        p.classification, p.unresolved = "UNSUPPORTED", ["absolute, URL or backslash link"]
        return p
    if not link.startswith("../"):
        p.classification, p.unresolved = "UNSUPPORTED", ["link does not leave the Skill folder; RES-LOCAL-1 does not apply"]
        return p
    if not origin:
        p.unresolved = ["no pinned origin tree for this Skill; cannot locate the referenced file"]
        return p
    oroot = plain_dir(Path(origin["root"]))
    skill_parts = _origin_parts(origin["skill_rel"])
    if skill_parts is None:
        raise RepairError("origin Skill path is absolute or contains '..'")
    origin_rel = posixpath.normpath(posixpath.join(*skill_parts, link))
    parts = tuple(origin_rel.split("/"))
    if origin_rel == ".." or origin_rel.startswith("../") or "" in parts:
        p.classification, p.unresolved = "UNSUPPORTED", ["referenced file is outside the pinned origin"]
        return p
    # Walk every component from the origin root without following links, so the lexical path is the real one.
    info = None
    try:
        target = oroot
        for part in skill_parts:
            target = target / part
            if checked_path(target) is None:
                raise RepairError("origin Skill folder missing: %s" % origin["skill_rel"])
        target = oroot
        for part in parts:
            target = target / part
            info = checked_path(target)
    except PortError:
        p.classification, p.unresolved = "UNSUPPORTED", ["a component of the origin path is a link or junction"]
        return p
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_ORIGIN_FILE:
        p.classification, p.unresolved = "UNSUPPORTED", [
            "referenced file is missing, not a regular file, hard-linked, or too large"]
        return p
    if _ignored(parts) or any(_secret_like(x) for x in parts):
        p.classification = "REQUIRES_USER_DECISION"
        p.unresolved = ["%s is on the catalog deny list or looks like a credential file; UVP does not copy it" % origin_rel]
        return p
    if not target.name.casefold().endswith(DOC_SUFFIXES):
        p.classification = "REQUIRES_USER_DECISION"
        p.unresolved = ["%s is not a Markdown or text document; RES-LOCAL-1 adds a change notice only to those"
                        % origin_rel]
        return p
    try:
        plain_dir(skill_dir)
    except RepairError:
        p.unresolved = ["installed Skill directory missing, or a folder on its path is a link or junction"]
        return p
    dest_name = target.name
    if (skill_dir / dest_name).exists():
        p.classification, p.unresolved = "REQUIRES_USER_DECISION", ["%s already exists in the Skill folder" % dest_name]
        return p
    md = (skill_dir / "SKILL.md").read_bytes()
    text = md.decode("utf-8")
    needle = "](%s" % link
    span = _link_span(link)
    lines = [i + 1 for i, l in enumerate(text.splitlines()) if span.search(l)]
    if not lines:
        p.unresolved = ["link span not found in installed SKILL.md"]
        return p
    origin_bytes = target.read_bytes()
    new_md = span.sub(lambda m: "](%s" % dest_name, text).encode("utf-8")
    note = CONNECTOR_NOTE if "CONNECTOR" in dest_name.upper() else ""
    new_res = (NOTICE.format(origin="%s@%s" % (origin_rel, origin.get("commit") or "?"), sha=sha(origin_bytes))
               + note).encode() + origin_bytes
    p.classification, p.rule_id, p.rule_version = "DETERMINISTIC_REPAIR_AVAILABLE", "RES-LOCAL-1", 1
    p.evidence.append({"origin_file": origin_rel, "origin_sha256": sha(origin_bytes), "origin_commit": origin.get("commit")})
    p.files = [
        {"path": "SKILL.md", "action": "replace_spans", "lines": lines, "old": needle, "new": "](%s" % dest_name,
         "before_sha256": sha(md), "after_sha256": sha(new_md)},
        {"path": dest_name, "action": "add", "before_sha256": None, "after_sha256": sha(new_res),
         "content_from": origin_rel}]
    p.preconditions = [
        {"check": "installed Skill tree digest", "skill_dir": f["skill"], "sha256": dir_digest(skill_dir)},
        {"check": "origin file digest", "path": origin_rel, "sha256": sha(origin_bytes)},
        {"check": "destination absent", "path": dest_name}]
    p.expected_after = "skill_view(%r, file_path=%r) opens the copied document" % (f["skill"], dest_name)
    p.acceptance_tests = ["Hermes still locates the Skill", "the rewritten link %r opens in Hermes" % dest_name,
                          "every other imported Skill still resolves",
                          "only SKILL.md and %s changed in the Skill folder" % dest_name,
                          "origin source byte-identical"]
    p.rollback = "restore the Skill folder from the pre-apply backup and compare each affected file with the pre-repair bytes"
    if note:
        p.unresolved = ["connectors remain unavailable: no MCP/OAuth is configured or emulated"]
    p._new = {"SKILL.md": new_md, dest_name: new_res}  # not serialized (asdict ignores non-fields)
    return p


def _git_blob_at_pin(root: Path, commit: str, rel: str) -> tuple[str | None, str]:
    """(git blob id of <commit>:<rel>, reason). Reads the object database only; never checks anything out."""
    git = shutil.which("git")
    if not git:
        return None, "git is not available, so the pinned blob cannot be read"
    head = subprocess.run([git, "-C", str(root), "rev-parse", "--verify", "HEAD^{commit}"], capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)
    if head.returncode or head.stdout.strip() != commit:
        return None, "the origin checkout is not at the pinned commit %s" % commit
    r = subprocess.run([git, "-C", str(root), "rev-parse", "--verify", "%s:%s" % (commit, rel)], capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=60)
    if r.returncode or not re.fullmatch(r"[0-9a-f]{40}", r.stdout.strip()):
        return None, "%s is not in the pinned commit %s" % (rel, commit)
    return r.stdout.strip(), ""


def _plan_res_asset(f: dict, *, home: Path, category: str, origin: dict | None) -> RepairProposal:
    """RES-ASSET-1: the Skill names `${CLAUDE_PLUGIN_ROOT}/<rel>`. The file is restored byte-for-byte from the pinned
    plugin tree into the Skill's `assets/` folder (a documented Hermes supporting folder), only if its bytes equal the
    blob in the pinned commit, and the reference becomes `${HERMES_SKILL_DIR}/assets/<name>`."""
    rel = f["plugin_rel"]
    p = RepairProposal(f["finding_id"], f["reproduction"], "${CLAUDE_PLUGIN_ROOT} is a Claude Code plugin variable; "
                       "Hermes renders it literally and the importer installs only the Skill folder",
                       "INSUFFICIENT_EVIDENCE", evidence=[{"reference": f["link"]}])
    skill_dir = Path(home) / "skills" / category / f["skill"]
    parts = _origin_parts(rel)
    if parts is None:
        p.classification, p.unresolved = "UNSUPPORTED", ["plugin-root path is absolute or contains '..'"]
        return p
    if not origin:
        p.unresolved = ["no pinned origin tree for this Skill; cannot locate the referenced file"]
        return p
    if not origin.get("commit") or not re.fullmatch(r"[0-9a-f]{40}", origin["commit"]):
        p.unresolved = ["the origin has no pinned commit, so the exact source cannot be verified"]
        return p
    skill_parts = _origin_parts(origin["skill_rel"])
    if skill_parts is None:
        raise RepairError("origin Skill path is absolute or contains '..'")
    if len(skill_parts) < 2 or skill_parts[-2] != "skills":
        p.classification, p.unresolved = "UNSUPPORTED", [
            "the origin Skill is not at <plugin>/skills/<name>, so the plugin root is unknown"]
        return p
    plugin_parts = skill_parts[:-2]
    oroot = plain_dir(Path(origin["root"]))
    info, target = None, oroot
    try:
        for part in plugin_parts + (".claude-plugin", "plugin.json"):
            target = target / part
            info = checked_path(target)
        if info is None or not stat.S_ISREG(info.st_mode):
            p.classification, p.unresolved = "UNSUPPORTED", ["no .claude-plugin/plugin.json at the plugin root"]
            return p
        target = oroot
        for part in plugin_parts + parts:
            target = target / part
            info = checked_path(target)
    except PortError:
        p.classification, p.unresolved = "UNSUPPORTED", ["a component of the origin path is a link or junction"]
        return p
    origin_rel = "/".join(plugin_parts + parts)
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_ORIGIN_FILE:
        p.classification, p.unresolved = "UNSUPPORTED", [
            "referenced file is missing, not a regular file, hard-linked, or larger than %d bytes" % MAX_ORIGIN_FILE]
        return p
    if _ignored(parts) or any(_secret_like(x) for x in parts):
        p.classification = "REQUIRES_USER_DECISION"
        p.unresolved = ["%s is on the catalog deny list or looks like a credential file; UVP does not copy it" % origin_rel]
        return p
    if not target.name.casefold().endswith(ASSET_SUFFIXES):
        p.classification = "REQUIRES_USER_DECISION"
        p.unresolved = ["%s is not a static document or image type RES-ASSET-1 copies" % origin_rel]
        return p
    data = target.read_bytes()
    blob, why = _git_blob_at_pin(oroot, origin["commit"], origin_rel)
    if blob is None:
        p.unresolved = [why]
        return p
    mine = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    if mine != blob:
        p.unresolved = ["%s on disk differs from the blob in the pinned commit (%s != %s); not copied"
                        % (origin_rel, mine, blob)]
        return p
    try:
        plain_dir(skill_dir)
    except RepairError:
        p.unresolved = ["installed Skill directory missing, or a folder on its path is a link or junction"]
        return p
    dest = "assets/" + target.name
    if (skill_dir / "assets").exists() and (not (skill_dir / "assets").is_dir() or (skill_dir / dest).exists()):
        p.classification, p.unresolved = "REQUIRES_USER_DECISION", ["%s already exists in the Skill folder" % dest]
        return p
    md = (skill_dir / "SKILL.md").read_bytes()
    text = md.decode("utf-8")
    old, new = f["link"], "${HERMES_SKILL_DIR}/" + dest
    lines = [i + 1 for i, l in enumerate(text.splitlines()) if old in l]
    if not lines:
        p.unresolved = ["reference not found in installed SKILL.md"]
        return p
    new_md = text.replace(old, new).encode("utf-8")
    p.classification, p.rule_id, p.rule_version = "DETERMINISTIC_REPAIR_AVAILABLE", "RES-ASSET-1", 1
    p.evidence.append({"origin_file": origin_rel, "origin_sha256": sha(data), "origin_commit": origin["commit"],
                       "origin_git_blob": blob, "bytes": len(data)})
    p.files = [
        {"path": "SKILL.md", "action": "replace_spans", "lines": lines, "old": old, "new": new,
         "before_sha256": sha(md), "after_sha256": sha(new_md)},
        {"path": dest, "action": "add", "before_sha256": None, "after_sha256": sha(data), "content_from": origin_rel}]
    p.preconditions = [
        {"check": "installed Skill tree digest", "skill_dir": f["skill"], "sha256": dir_digest(skill_dir)},
        {"check": "origin file digest", "path": origin_rel, "sha256": sha(data)},
        {"check": "origin file is the pinned git blob", "commit": origin["commit"], "blob": blob},
        {"check": "destination absent", "path": dest}]
    p.expected_after = "Hermes renders %s as an absolute path to the restored, byte-identical file" % new
    p.acceptance_tests = ["Hermes still locates the Skill", "%s exists with the origin's SHA-256" % dest,
                          "no ${CLAUDE_PLUGIN_ROOT} reference to it remains", "every other imported Skill still resolves",
                          "only SKILL.md and %s changed in the Skill folder" % dest, "origin source byte-identical"]
    p.rollback = "restore the Skill folder from the pre-apply backup and compare each affected file with the pre-repair bytes"
    p._new = {"SKILL.md": new_md, dest: data}
    return p


# --- ARGS-INSTR-1 ------------------------------------------------------------------------------------
# Claude Code replaces `$ARGUMENTS` with what the user typed after the slash command. Hermes 1.0.0 substitutes no
# such token; it appends "The user has provided the following instruction alongside the skill invocation: <text>"
# after the skill text. The rule rewrites only a prose line whose whole value is the token, so that line points at
# that instruction. Anything else (parsing, positions, flags, modes, conditions, empty-input handling, code) leaves
# the whole skill unchanged. Acceptance: docs/ACCEPTANCE_ARGS_INSTR_0.8.0.md.

ARGS_INSTR_TEXT = "the instruction the user provided alongside the skill invocation"
_HOST_ARG = re.compile(r"\$\{ARGUMENTS\}|\$ARGUMENTS(?:\[[^\]\n]*\])?|\$[0-9](?![0-9])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_NOT_PROSE = r"$`{}\[\]<>=|"
_SHAPE_A = re.compile(r"^(?P<lead>[A-Z][^%s:\n]*): (?P<tok>`\$ARGUMENTS`|\$ARGUMENTS)[ \t]*$" % re.escape(_NOT_PROSE))
_SHAPE_B = re.compile(r"^\*\*(?P<label>[A-Z][A-Za-z]*(?: [A-Za-z]+){0,2}):\*\* (?P<tok>`\$ARGUMENTS`|\$ARGUMENTS) "
                      "\u2014 (?P<desc>[^%s\n]+)$" % re.escape(_NOT_PROSE))
_AMBIGUOUS = re.compile(r"\b(?:parse[sd]?|parsing|tokens?|first|second|third|last|words?|split|flags?|modes?|options?|"
                        r"argument|positional|if|unless|when|otherwise|else|empty|default|index|number)\b", re.I)


def _args_body_lines(text: str):
    """(line number, line without its ending) for body lines outside the frontmatter and fenced blocks."""
    lines = text.split("\n")
    start = 0
    if lines and lines[0].rstrip("\r") == "---":
        for i in range(1, len(lines)):
            if lines[i].rstrip("\r") == "---":
                start = i + 1
                break
    fence = None
    for i in range(start, len(lines)):
        ln = lines[i].rstrip("\r")
        m = _FENCE.match(ln)
        if m:
            run = m.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not ln[m.end():].strip():
                fence = None
            continue
        if fence is None:
            yield i + 1, ln


def _args_line_shape(ln: str):
    """'A' or 'B' when the line is a recognized whole-input line, else None."""
    if len(_HOST_ARG.findall(ln)) != 1 or not ln or ln[0] in " \t#|>" or re.match(r"^(?:[-*+] |\d+[.)] |<)", ln):
        return None
    m = _SHAPE_A.match(ln)
    shape = "A" if m else None
    if m and not (1 <= len(m.group("lead").split()) <= 12):
        shape = None
    if shape is None:
        m = _SHAPE_B.match(ln)
        shape = "B" if m else None
    if shape is None:
        return None
    rest = ln[:m.start("tok")] + ln[m.end("tok"):]
    return None if _AMBIGUOUS.search(rest) else shape


def args_instr_scan(text: str) -> dict:
    """{"status": "match" | "none" | "skip", "lines": [{line, shape, before, after}], "reason": str}."""
    hits, matched = [], []
    for n, ln in _args_body_lines(text):
        if _HOST_ARG.search(ln):
            hits.append(n)
            shape = _args_line_shape(ln)
            if shape is None:
                return {"status": "skip", "lines": [], "reason": "line %d uses a host-argument token in a way "
                        "ARGS-INSTR-1 does not recognize as the whole free-form input; the skill is left unchanged" % n}
            new = re.sub(r"`\$ARGUMENTS`|\$ARGUMENTS", ARGS_INSTR_TEXT, ln, count=1)
            matched.append({"line": n, "shape": shape, "before": ln, "after": new})
    if not hits:
        return {"status": "none", "lines": [], "reason": "no host-argument token outside the frontmatter and fenced "
                "code blocks"}
    return {"status": "match", "lines": matched, "reason": ""}


def args_instr_apply(data: bytes) -> bytes | None:
    """The repaired SKILL.md bytes, or None when the rule does not apply. Only the matched lines change; every
    line keeps its own ending."""
    text = data.decode("utf-8")
    scan = args_instr_scan(text)
    if scan["status"] != "match":
        return None
    lines = text.split("\n")
    for m in scan["lines"]:
        cr = "\r" if lines[m["line"] - 1].endswith("\r") else ""
        assert lines[m["line"] - 1] == m["before"] + cr
        lines[m["line"] - 1] = m["after"] + cr
    return "\n".join(lines).encode("utf-8")


def _plan_args_instr(f: dict, *, home: Path, category: str) -> RepairProposal:
    p = RepairProposal(f["finding_id"], f["reproduction"], "Claude `$ARGUMENTS` token in the Skill text; Hermes "
                       "substitutes no such token and appends the user's text as a separate instruction line",
                       "INSUFFICIENT_EVIDENCE", evidence=[{"tokens": f["tokens"]}], confidence="MEDIUM",
                       expected_after="unchanged: no rule applies")
    skill_dir = Path(home) / "skills" / category / f["skill"]
    try:
        plain_dir(skill_dir)
        md = (skill_dir / "SKILL.md").read_bytes()
        text = md.decode("utf-8")
    except (RepairError, OSError, UnicodeDecodeError):
        p.unresolved = ["installed SKILL.md missing, unreadable or on a linked path"]
        return p
    scan = args_instr_scan(text)
    if scan["status"] != "match":
        p.unresolved = ["no automatic patch: " + scan["reason"]]
        return p
    new_md = args_instr_apply(md)
    p.classification, p.rule_id, p.rule_version, p.confidence = "DETERMINISTIC_REPAIR_AVAILABLE", "ARGS-INSTR-1", 1, "HIGH"
    p.evidence.append({"lines": [{k: m[k] for k in ("line", "shape", "before", "after")} for m in scan["lines"]]})
    p.files = [{"path": "SKILL.md", "action": "replace_lines", "lines": [m["line"] for m in scan["lines"]],
                "old": [m["before"] for m in scan["lines"]], "new": [m["after"] for m in scan["lines"]],
                "before_sha256": sha(md), "after_sha256": sha(new_md)}]
    p.preconditions = [{"check": "installed Skill tree digest", "skill_dir": f["skill"], "sha256": dir_digest(skill_dir)}]
    p.expected_after = ("Hermes builds the slash-command message with each matched line pointing at the instruction it "
                        "appends; no host-argument token remains outside fenced code")
    p.acceptance_tests = ["Hermes still locates the Skill", "every other imported Skill still resolves",
                          "no host-argument token remains outside the frontmatter and fenced code",
                          "the matched lines read as planned", "only SKILL.md changed in the Skill folder"]
    p.rollback = "restore the Skill folder from the pre-apply backup and compare each affected file with the pre-repair bytes"
    p.unresolved = ["empty input: Hermes appends no instruction line, so the matched line names an instruction that is "
                    "absent; whether the skill then behaves as under Claude Code is not verified"]
    p._new = {"SKILL.md": new_md}
    return p


# --- Repair Executor -------------------------------------------------------------------------------

def skill_path(home: Path, category: str, skill: str) -> Path:
    """home/skills/<category>/<skill>, with every component checked for links (refuses `..` and separators)."""
    for part in (category, skill):
        if not isinstance(part, str) or part in ("", ".", "..") or "/" in part or "\\" in part or ":" in part:
            raise RepairError("unsafe category or Skill name: %r" % (part,))
    return plain_dir(Path(home) / "skills" / category / skill)


def build_candidate(plan: dict, finding_id: str, *, home: Path, origins: dict[str, dict], out_dir: Path) -> dict:
    """Recompute the proposal from the live state, require it to equal the plan, then write an isolated candidate."""
    if body_digest(plan, "plan_sha256") != plan.get("plan_sha256"):
        raise RepairError("repair plan was modified after planning")
    prop = next((x for x in plan["proposals"] if x["finding_id"] == finding_id), None)
    if not prop or prop["classification"] != "DETERMINISTIC_REPAIR_AVAILABLE" or prop["rule_id"] not in RULES:
        raise RepairError("no deterministic repair for %s" % finding_id)
    skill = prop["preconditions"][0]["skill_dir"]
    skill_dir = skill_path(home, plan["category"], skill)
    if dir_digest(skill_dir) != prop["preconditions"][0]["sha256"]:
        raise RepairError("installed Skill changed since planning")
    if prop["rule_id"] == "ARGS-INSTR-1":
        finding = {"finding_id": finding_id, "kind": "HOST_ARGUMENT_TOKEN", "skill": skill,
                   "tokens": prop["evidence"][0]["tokens"], "reproduction": prop["reproduction"]}
        again = _plan_args_instr(finding, home=home, category=plan["category"])
    elif prop["rule_id"] == "RES-ASSET-1":
        link = prop["files"][0]["old"]
        finding = {"finding_id": finding_id, "kind": "HOST_PLUGIN_ROOT_RESOURCE", "skill": skill, "link": link,
                   "plugin_rel": link[len("${CLAUDE_PLUGIN_ROOT}/"):], "reproduction": prop["reproduction"]}
        again = _plan_res_asset(finding, home=home, category=plan["category"], origin=origins.get(skill))
    else:
        finding = {"finding_id": finding_id, "kind": "BROKEN_RELATIVE_RESOURCE", "skill": skill,
                   "link": prop["files"][0]["old"][2:], "reproduction": prop["reproduction"]}
        again = _plan_res_local(finding, home=home, category=plan["category"], origin=origins.get(skill))
    if [dict(f) for f in again.files] != prop["files"] or again.preconditions != prop["preconditions"]:
        raise RepairError("live state no longer produces the planned change")
    if Path(out_dir).exists():
        raise RepairError("candidate directory exists; candidates are never overwritten")
    cand = Path(out_dir) / skill
    shutil.copytree(skill_dir, cand, symlinks=True)
    for rel, data in again._new.items():
        (cand / rel).parent.mkdir(parents=True, exist_ok=True)
        (cand / rel).write_bytes(data)
    files = dir_files(cand)
    for f in prop["files"]:
        if files.get(f["path"]) != f["after_sha256"]:
            raise RepairError("candidate file %s does not match the plan" % f["path"])
    before = dir_files(skill_dir)
    changed = sorted(k for k in set(before) | set(files) if before.get(k) != files.get(k))
    if changed != sorted(f["path"] for f in prop["files"]):
        raise RepairError("candidate changes files outside the allowed set: %s" % changed)
    diff = list(difflib.unified_diff((skill_dir / "SKILL.md").read_text(encoding="utf-8").splitlines(),
                                     (cand / "SKILL.md").read_text(encoding="utf-8").splitlines(),
                                     "installed/SKILL.md", "candidate/SKILL.md", n=0, lineterm=""))
    added = {}
    for f in prop["files"]:
        if f["action"] == "add":
            data = (cand / f["path"]).read_bytes()
            try:
                added[f["path"]] = data.decode("utf-8")
            except UnicodeDecodeError:
                added[f["path"]] = "(binary, %d bytes)" % len(data)
    rec = {"schema": "uvp.repair-candidate/1", "plan_sha256": plan["plan_sha256"], "finding_id": finding_id,
           "rule": "%s v%s" % (prop["rule_id"], prop["rule_version"]), "skill": skill,
           "installed_digest": prop["preconditions"][0]["sha256"], "candidate_dir": str(cand),
           "candidate_digest": dir_digest(cand), "changed_files": changed,
           "candidate_files": {k: files[k] for k in changed}, "diff": diff, "added_files": added}
    (Path(out_dir) / "CANDIDATE.json").write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return rec


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _remove_tree(p: Path) -> None:
    if is_redirect(p):
        raise RepairError("refusing to remove a link or junction: %s" % p)
    shutil.rmtree(p)


def _write_journal(journal: Path, data: dict) -> None:
    Path(journal).write_text(json.dumps(data) + "\n", encoding="utf-8")


def _clear_retryable(journal: Path, backup_dir: Path, installed_digest: str, skill_dir: Path) -> None:
    """A journal left by an apply that failed before the swap, with the Skill still at its original bytes, does not
    block a retry: it is kept as journal-...failed-N.json and the partial backup is removed."""
    if not Path(journal).exists():
        return
    j = json.loads(Path(journal).read_text(encoding="utf-8"))
    if j.get("state") not in ("STARTED", "FAILED_RESTORED") or dir_digest(skill_dir) != installed_digest:
        return
    if Path(backup_dir).exists():
        _remove_tree(Path(backup_dir))
    n = 1
    while Path(journal).with_name("%s.failed-%d.json" % (Path(journal).stem, n)).exists():
        n += 1
    os.replace(journal, Path(journal).with_name("%s.failed-%d.json" % (Path(journal).stem, n)))


def apply_candidate(*, home: Path, plan: dict, candidate: dict, approved_digest: str, ledger: Path,
                    backup_dir: Path, journal: Path) -> dict:
    """Apply one approved candidate to a disposable home. Every precondition is re-checked immediately before,
    and a failed swap puts the original Skill folder back."""
    home = plain_dir(Path(home))
    if not (home / MARKER).is_file():
        raise RepairError("target home is not marked disposable (%s)" % MARKER)
    for pth in (ledger, backup_dir, journal):
        if Path(pth).resolve(strict=False).is_relative_to(home.resolve()):
            raise RepairError("ledger, backup and journal must be outside the target home")
    if body_digest(plan, "plan_sha256") != plan.get("plan_sha256") or candidate.get("plan_sha256") != plan["plan_sha256"]:
        raise RepairError("plan was modified or the candidate belongs to another plan")
    cand = Path(candidate["candidate_dir"])
    now = dir_digest(cand)
    if approved_digest != candidate["candidate_digest"] or now != approved_digest:
        raise RepairError("approval does not match the current candidate digest")
    used = json.loads(Path(ledger).read_text(encoding="utf-8")) if Path(ledger).is_file() else []
    if any(u["candidate_digest"] == approved_digest and u["plan_sha256"] == plan["plan_sha256"] for u in used):
        raise RepairError("this approval was already consumed by a completed Apply (replay refused)")
    skill_dir = skill_path(home, plan["category"], candidate["skill"])
    if dir_digest(skill_dir) != candidate["installed_digest"]:
        raise RepairError("target Skill changed since the candidate was built")
    staged = skill_dir.with_name(skill_dir.name + ".uvp-new")
    old = skill_dir.with_name(skill_dir.name + ".uvp-old")
    if os.path.lexists(staged) or os.path.lexists(old):
        raise RepairError("leftover %s or %s from an earlier run; inspect and remove it first" % (staged.name, old.name))
    _clear_retryable(Path(journal), Path(backup_dir), candidate["installed_digest"], skill_dir)
    if Path(backup_dir).exists() or Path(journal).exists():
        raise RepairError("backup or journal path already exists")
    backup = Path(backup_dir) / candidate["skill"]
    before_files = dir_files(skill_dir)
    record = {"state": "STARTED", "skill_dir": str(skill_dir), "backup": str(backup),
              "original_digest": candidate["installed_digest"], "original_files": before_files,
              "changed_files": candidate["changed_files"]}
    _write_journal(journal, record)
    swapped = False
    try:
        shutil.copytree(skill_dir, backup, symlinks=True)
        if dir_files(backup) != before_files:
            raise RepairError("backup differs from the installed Skill")
        shutil.copytree(cand, staged, symlinks=True)
        if dir_digest(staged) != approved_digest:
            raise RepairError("staged copy differs from the approved candidate")
        os.replace(skill_dir, old)
        os.replace(staged, skill_dir)
        swapped = True
    except BaseException as exc:
        problems = []
        for leftover in (staged,):
            if os.path.lexists(leftover):
                try:
                    _remove_tree(leftover)
                except (OSError, RepairError) as e:
                    problems.append("could not remove %s: %s" % (leftover, e))
        if os.path.lexists(old) and not os.path.lexists(skill_dir):
            try:
                os.replace(old, skill_dir)
            except OSError as e:
                problems.append("could not move %s back: %s" % (old, e))
        try:
            restored = not problems and not os.path.lexists(old) and dir_digest(skill_dir) == candidate["installed_digest"]
        except RepairError as e:
            restored, problems = False, problems + [str(e)]
        record.update(state="FAILED_RESTORED" if restored else "FAILED_NEEDS_MANUAL", error=str(exc)[:300],
                      problems=problems)
        _write_journal(journal, record)
        raise RepairError("apply failed (%s); %s" % (exc, "the original Skill is in place and you can retry"
                          if restored else "MANUAL INSPECTION REQUIRED: " + "; ".join(problems or ["Skill differs"])))
    leftover = None
    try:
        _remove_tree(old)
    except (OSError, RepairError):
        leftover = str(old)
    installed = dir_digest(skill_dir)
    state = "COMMITTED" if swapped and installed == approved_digest else "MISMATCH"
    record.update(state=state, installed_digest=installed, leftover=leftover)
    _write_journal(journal, record)
    if state != "COMMITTED":
        raise RepairError("installed bytes differ from the approved candidate (journal MISMATCH; restore from backup)")
    used.append({"plan_sha256": plan["plan_sha256"], "candidate_digest": approved_digest, "finding_id": candidate["finding_id"]})
    Path(ledger).write_text(json.dumps(used, indent=2) + "\n", encoding="utf-8")
    if leftover:
        raise RepairError("repair applied, but %s could not be removed; Hermes may list it, so remove it" % leftover)
    return {"state": state, "installed_digest": installed, "backup": str(backup)}


def rollback_candidate(*, home: Path, journal: Path, expected_skill_dir: Path, expected_backup: Path) -> dict:
    """Restore the Skill from the backup. Acts only on the Skill folder and backup that the caller derives from
    the work directory's own state, never on paths taken from the journal alone."""
    home = plain_dir(Path(home))
    if not (home / MARKER).is_file():
        raise RepairError("target home is not marked disposable (%s)" % MARKER)
    j = json.loads(Path(journal).read_text(encoding="utf-8"))
    if j.get("state") == "ROLLED_BACK":
        if j.get("rollback_leftover") and os.path.lexists(j["rollback_leftover"]):
            raise RepairError("this repair was already rolled back and the restore is complete; only cleanup remains: "
                              "remove %s (nothing touched now)" % j["rollback_leftover"])
        raise RepairError("this repair was already rolled back")
    if j.get("state") == "ROLLBACK_FAILED_MANUAL":
        last = (j.get("rollback_attempts") or [{}])[-1]
        raise RepairError("MANUAL RECOVERY REQUIRED (an earlier rollback failed part-way; nothing touched now): %s"
                          % last.get("manual_steps", "see the journal"))
    # MISMATCH (J-01): the swap happened but the installed bytes were not the approved ones. The installed digest
    # was recorded, so the same checks below apply and the verified backup can be restored.
    if j.get("state") not in ("COMMITTED", "MISMATCH"):
        return {"classification": "INTERRUPTED_RECOVERY_NOT_VERIFIED", "journal_state": j.get("state"),
                "action": "none; manual inspection required"}
    for key, expected in (("skill_dir", expected_skill_dir), ("backup", expected_backup)):
        got = str(j.get(key) or "")
        if ".." in Path(got).parts or not _same_path(got, expected):
            raise RepairError("journal %s does not match the Skill this work directory repaired; nothing touched" % key)
    skill_dir = plain_dir(Path(expected_skill_dir))
    if not skill_dir.resolve().is_relative_to(home.resolve()) or skill_dir.parent.parent.parent != home:
        raise RepairError("Skill folder is not inside the target home; nothing touched")
    backup = plain_dir(Path(expected_backup))
    if dir_digest(skill_dir) != j["installed_digest"]:
        raise RepairError("the Skill changed after the repair; rollback refused (nothing touched)")
    if dir_files(backup) != j["original_files"]:
        raise RepairError("backup does not match the pre-repair bytes; rollback refused (nothing touched)")
    # Stage and verify the restore next to the Skill before touching it, then swap with two renames (as apply
    # does). The verified backup is never modified. On failure the journal records the attempt and a truthful
    # recovery state: RETRY_SAFE only when the repaired Skill is back in place unchanged and no leftover exists.
    restore = skill_dir.with_name(skill_dir.name + ".uvp-restore")
    aside = skill_dir.with_name(skill_dir.name + ".uvp-rolledback")
    for p in (restore, aside):
        if os.path.lexists(p):
            raise RepairError("leftover %s from an earlier rollback; nothing touched. The verified backup is at %s; "
                              "inspect and remove the leftover, then run rollback again" % (p.name, backup))
    phase = "stage restore"
    try:
        shutil.copytree(backup, restore, symlinks=True)
        if dir_files(restore) != j["original_files"]:
            raise RepairError("staged restore differs from the pre-repair bytes")
        phase = "move repaired Skill aside"
        os.replace(skill_dir, aside)
        phase = "move restore into place"
        os.replace(restore, skill_dir)
        phase = "done"
    except BaseException as exc:
        problems = []
        if os.path.lexists(aside) and not os.path.lexists(skill_dir):
            try:
                os.replace(aside, skill_dir)
            except OSError as e:
                problems.append("could not move %s back: %s" % (aside.name, e))
        if os.path.lexists(restore):
            try:
                _remove_tree(restore)
            except (OSError, RepairError) as e:
                problems.append("could not remove %s: %s" % (restore.name, e))
        try:
            intact = (not problems and not os.path.lexists(aside) and not os.path.lexists(restore)
                      and dir_digest(skill_dir) == j["installed_digest"])
        except RepairError as e:
            intact, problems = False, problems + [str(e)]
        manual = ("the verified backup %s matches the pre-repair bytes. Remove %s, %s and %s if present, then copy "
                  "the backup folder to %s and compare it with the journal's original_files" % (
                      backup, skill_dir, aside, restore, skill_dir))
        attempt = {"phase": phase, "error": "%s: %s" % (type(exc).__name__, str(exc)[:300]), "problems": problems,
                   "recovery": "RETRY_SAFE" if intact else "MANUAL_RECOVERY_REQUIRED", "backup": str(backup),
                   "skill_state": "repaired Skill in place, unchanged" if intact else "unknown or partial"}
        if not intact:
            attempt["manual_steps"] = manual
            j["state"] = "ROLLBACK_FAILED_MANUAL"
        j.setdefault("rollback_attempts", []).append(attempt)
        _write_journal(journal, j)
        if intact:
            raise RollbackFailed("rollback failed at '%s' (%s); the repaired Skill is back in place unchanged and "
                                 "the verified backup is kept at %s. Running rollback again is safe"
                                 % (phase, attempt["error"], backup), attempt)
        raise RollbackFailed("rollback failed at '%s' (%s). MANUAL RECOVERY REQUIRED: %s"
                             % (phase, attempt["error"], manual), attempt)
    restored = dir_files(skill_dir)
    affected = {p: {"before": j["original_files"].get(p), "after_rollback": restored.get(p),
                    "byte_identical": j["original_files"].get(p) == restored.get(p)} for p in j["changed_files"]}
    ok = restored == j["original_files"]
    leftover = None
    try:
        _remove_tree(aside)
    except (OSError, RepairError):
        leftover = str(aside)
    j["state"] = "ROLLED_BACK" if ok else "ROLLBACK_MISMATCH"
    if leftover:
        j["rollback_leftover"] = leftover
    _write_journal(journal, j)
    if leftover:
        return {"classification": "ROLLED_BACK" if ok else "ROLLBACK_MISMATCH", "restored_digest": dir_digest(skill_dir),
                "original_digest": j["original_digest"], "whole_skill_byte_identical": ok, "affected_files": affected,
                "cleanup_incomplete": "%s could not be removed; Hermes may list it, so remove it" % leftover}
    return {"classification": "ROLLED_BACK" if ok else "ROLLBACK_MISMATCH", "restored_digest": dir_digest(skill_dir),
            "original_digest": j["original_digest"], "whole_skill_byte_identical": ok, "affected_files": affected}
