"""UVP Essential: a read-only pre-install security review for one local Skill folder.

Essential answers "what in this folder warrants review before I install it?". It reports file and
line, the observed text, a severity, and the external destinations that are statically visible.

What it does:
  1. Copies the regular files of the skill folder into a private temporary snapshot, with bounded
     reads. It never follows a link (symlink, junction or any other reparse point), so nothing outside
     the skill root is read. An entry it cannot check is not traversed and makes the review INCOMPLETE.
  2. Runs the stock Hermes Skills Guard on that snapshot, in a child process with a time limit, and
     keeps its findings, verdict and install decision verbatim. Essential never changes, suppresses
     or overrides them. They are Hermes's result for the copied snapshot; when the snapshot omits a
     path, the report says that the result is not one for the original folder.
  3. Optionally runs NVIDIA SkillSpector (static mode, ``--no-llm``, JSON) on the same snapshot
     through a thin adapter, with a time limit. Only an absolute executable path the operator gives is
     used; Essential never searches PATH or the current folder.
  4. Adds UVP's own static observations (context of agent-config mentions, statically visible
     destinations) in a separate section.

What it never does: install, enable or repair anything; run skill code; fetch a referenced URL;
call a model; write to a Hermes home or the Hermes source tree. A destination in the report is a
"reference found" in the bytes. Essential observes no network traffic, so it never reports that a
destination was contacted.

A missing, timed-out, failed or unparseable scanner, an unpinned SkillSpector version, and any file that
was not covered make the review INCOMPLETE; none of them is ever shown as a clean scan. Essential gives
no safety verdict of its own: an empty findings list does not mean safe.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

ESSENTIAL_VERSION = "uvp-essential-0.9.0"
REPORT_SCHEMA = "uvp.essential.review/1"

# Bounds. The snapshot never holds more than MAX_TOTAL_BYTES; no single read exceeds MAX_FILE_BYTES + 1.
MAX_FILES = 2000
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 24
DEFAULT_SCANNER_TIMEOUT = 120.0
MAX_SCANNER_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_UVP_LINE_CHARS = 4000

# SkillSpector is optional. The adapter records the version it ran; it only calls a run "pinned"
# when the reported version equals this one.
SKILLSPECTOR_PINNED_VERSION = "2.13.9"
SKILLSPECTOR_PINNED_COMMIT = "9af01233e8f77a83c230829787e243e56d5c24e7"  # tag v2.13.9 (verified 2026-12-10)
SKILLSPECTOR_INSTALL_HINT = (
    "Essential does not install it. To enable this check, an operator would approve an install of the pinned "
    "release into its own environment, e.g. "
    "`uv tool install --python 3.13 git+https://github.com/NVIDIA/SkillSpector.git@v2.13.9` (tag v2.13.9 = "
    "commit 9af01233e8f77a83c230829787e243e56d5c24e7; check it first), then pass the absolute path of that "
    "executable with --skillspector.")
SKILLSPECTOR_NOT_GIVEN = (
    "Not run: no --skillspector path was given. Essential never searches PATH or the current folder for a "
    "scanner; pass the absolute path of a SkillSpector executable you trust to run this check.")

# sha256 of tools/skills_guard.py in Hermes v1.0.0 (commit 2e0157dd930767521e3f9ed1a7f61a7b59a0576d). A match
# shows the scanner file equals that release; it does not verify the rest of the Hermes tree.
HERMES_V1_0_0_SKILLS_GUARD_SHA256 = "874a0774a4ed6afdae066ac34655f93aee19680b4c6f853b58328ff0f5a6ec02"

# A dead local proxy. Any HTTP(S) client that honours proxy variables fails fast instead of reaching
# the network. This is a best-effort environment block, not an OS-enforced one; the report says so.
_BLACKHOLE_PROXY = "http://127.0.0.1:9"
# A name denylist (hygiene, not a sandbox): variables whose names end in KEY, TOKEN, SECRET, PASSWORD or
# CREDENTIAL(S) are removed. Other sensitive variables (e.g. HOME, DATABASE_URL, *_PAT) are passed through.
_SECRET_ENV = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)S?$|^SKILLSPECTOR_PROVIDER$", re.I)

STATUS_COMPLETED = "completed"
STATUS_COMPLETED_WITH_CAVEATS = "completed_with_caveats"
_SKILLSPECTOR_FINISHED = (STATUS_COMPLETED, STATUS_COMPLETED_WITH_CAVEATS)
_OPTIONAL_SKILLSPECTOR_LLM_ANALYZERS = frozenset({
    "meta_analyzer", "semantic_security_discovery", "semantic_developer_intent",
    "semantic_quality_policy",
})
STATUS_UNAVAILABLE = "unavailable"
STATUS_TIMEOUT = "timeout"
STATUS_FAILED = "failed"
STATUS_INVALID = "invalid_output"
STATUS_NOT_REQUESTED = "not_requested"


class EssentialError(Exception):
    """The review could not start (bad skill path). Never raised for scanner problems."""


# ---------------------------------------------------------------------------------------------
# Snapshot: bounded copy of regular files, no link following.
# ---------------------------------------------------------------------------------------------

@dataclass
class FileEntry:
    path: str                 # POSIX path relative to the skill root
    status: str               # copied | skipped_link | skipped_unverified | skipped_too_large |
                              # skipped_file_limit | skipped_total_limit | skipped_depth | skipped_special |
                              # unreadable
    size: int | None = None
    sha256: str | None = None
    mode: str | None = None   # permission bits, copied into the snapshot (Hermes checks executable bits)
    detail: str = ""
    link_target: str | None = None


@dataclass
class Snapshot:
    root: Path
    entries: list[FileEntry] = field(default_factory=list)
    digest: str = ""

    @property
    def copied(self) -> list[FileEntry]:
        return [e for e in self.entries if e.status == "copied"]

    @property
    def not_covered(self) -> list[FileEntry]:
        return [e for e in self.entries if e.status != "copied"]


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _link_state(entry) -> str:
    """'link' for a symlink, junction or any other Windows reparse point; 'unverified' when that cannot be
    established; else 'plain'. Does not rely on DirEntry.is_junction (Python 3.12+ only): the reparse-point
    attribute from the directory listing is checked on every version."""
    try:
        if entry.is_symlink():
            return "link"
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None and is_junction():
            return "link"
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return "unverified"
    if (getattr(st, "st_file_attributes", 0) or 0) & _REPARSE_POINT:
        return "link"
    return "plain"


def _path_is_link(path: Path) -> bool:
    """The skill root itself: a symlink, junction or other reparse point, or not checkable."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool((getattr(st, "st_file_attributes", 0) or 0) & _REPARSE_POINT)


def _snapshot_name(root: Path) -> str:
    return root.name or "skill_root"


def _read_bounded(path: str, limit: int) -> tuple[bytes | None, int]:
    """Read at most limit + 1 bytes without following a final link. Returns (data, permission bits);
    data is None if the file is larger than limit."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st_mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(st_mode):
            raise OSError("not a regular file")
        chunks, remaining = [], limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    return (None if len(data) > limit else data), stat.S_IMODE(st_mode)


def take_snapshot(skill_root: Path, dest: Path, *, max_files: int = MAX_FILES,
                  max_file_bytes: int = MAX_FILE_BYTES, max_total_bytes: int = MAX_TOTAL_BYTES,
                  max_depth: int = MAX_DEPTH) -> Snapshot:
    snap = Snapshot(root=dest)
    total = files_seen = 0
    digest = hashlib.sha256()
    stack: list[tuple[str, str, int]] = [(str(skill_root), "", 0)]
    collected: list[tuple[str, bytes, int]] = []
    while stack:
        abs_dir, rel_dir, depth = stack.pop()
        try:
            with os.scandir(abs_dir) as it:
                items = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            snap.entries.append(FileEntry(rel_dir or ".", "unreadable", detail=type(exc).__name__))
            continue
        for item in items:
            rel = f"{rel_dir}/{item.name}" if rel_dir else item.name
            state = _link_state(item)
            if state == "unverified":
                snap.entries.append(FileEntry(rel, "skipped_unverified",
                                              detail="could not establish that this entry is not a link; not read"))
                continue
            if state == "link":
                try:
                    target = os.readlink(item.path)
                except (OSError, ValueError):
                    target = None
                snap.entries.append(FileEntry(rel, "skipped_link", detail=f"link to {target or '?'} not followed",
                                              link_target=target))
                continue
            try:
                is_dir = item.is_dir(follow_symlinks=False)
                is_file = item.is_file(follow_symlinks=False)
            except OSError as exc:
                snap.entries.append(FileEntry(rel, "unreadable", detail=type(exc).__name__))
                continue
            if is_dir:
                if depth + 1 > max_depth:
                    snap.entries.append(FileEntry(rel + "/", "skipped_depth", detail=f"deeper than {max_depth}"))
                else:
                    stack.append((item.path, rel, depth + 1))
                continue
            if not is_file:
                snap.entries.append(FileEntry(rel, "skipped_special", detail="not a regular file"))
                continue
            files_seen += 1
            if files_seen > max_files:
                snap.entries.append(FileEntry(rel, "skipped_file_limit", detail=f"more than {max_files} files"))
                continue
            try:
                data, mode = _read_bounded(item.path, max_file_bytes)
            except OSError as exc:
                snap.entries.append(FileEntry(rel, "unreadable", detail=type(exc).__name__))
                continue
            if data is None:
                snap.entries.append(FileEntry(rel, "skipped_too_large", detail=f"larger than {max_file_bytes} bytes"))
                continue
            if total + len(data) > max_total_bytes:
                snap.entries.append(FileEntry(rel, "skipped_total_limit", size=len(data),
                                              detail=f"snapshot would exceed {max_total_bytes} bytes"))
                continue
            total += len(data)
            collected.append((rel, data, mode))
            snap.entries.append(FileEntry(rel, "copied", len(data), hashlib.sha256(data).hexdigest(), oct(mode)))
    for rel, data, mode in sorted(collected):
        target = dest.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        # Keep the rwx permission bits only, so structural checks see what the folder has.
        os.chmod(target, (mode & 0o777) | 0o600)
        digest.update(rel.encode("utf-8") + b"\x00" + data)
    snap.entries.sort(key=lambda e: e.path)
    snap.digest = "sha256:" + digest.hexdigest()
    return snap


# ---------------------------------------------------------------------------------------------
# Bounded child processes.
# ---------------------------------------------------------------------------------------------

@dataclass
class RunResult:
    state: str                # ok | timeout | not_found | error
    returncode: int | None
    stdout: bytes
    stderr: bytes
    elapsed: float
    output_truncated: bool = False
    detail: str = ""
    cleanup: dict | None = None


def _windows_system_dir() -> str:
    """The Windows system directory from the OS (GetSystemDirectoryW), not from PATH or the environment."""
    import ctypes
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not n or n >= len(buf):
        raise OSError("GetSystemDirectoryW failed")
    return buf.value


def _tree_cleanup_command(pid: int) -> list[str] | None:
    """Windows: taskkill.exe by absolute path in the OS system directory (never by bare name, so the current
    folder and PATH are not searched). POSIX: None (the process group is killed with killpg)."""
    if os.name != "nt":
        return None
    return [os.path.join(_windows_system_dir(), "taskkill.exe"), "/T", "/F", "/PID", str(pid)]


def _tree_cleanup(pid: int) -> dict:
    """Kill a process and its descendants. Raises OSError (or SubprocessError) if that could not be done."""
    if os.name != "nt":
        os.killpg(pid, signal.SIGKILL)
        return {"method": "killpg(SIGKILL) on the child's process group"}
    argv = _tree_cleanup_command(pid)
    if not os.path.isfile(argv[0]):
        raise OSError(f"{argv[0]} not found")
    res = subprocess.run(argv, capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                         cwd=os.path.dirname(argv[0]))
    if res.returncode != 0:
        raise OSError(f"taskkill exit {res.returncode}: "
                      f"{(res.stdout + res.stderr).decode('utf-8', 'replace').strip()[:300]}")
    return {"method": "taskkill.exe /T /F from the system directory", "path": argv[0]}


def _kill_tree(proc: subprocess.Popen) -> dict:
    """Returns what happened: {'ok': bool, 'method'|'detail': ...}. ok is False if the tree cleanup failed or the
    direct child was still running afterwards."""
    try:
        info = {"ok": True, **_tree_cleanup(proc.pid)}
    except (OSError, subprocess.SubprocessError) as exc:
        info = {"ok": False, "detail": f"process-tree cleanup failed: {type(exc).__name__}: {exc}"}
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        info = {**info, "ok": False, "child_still_running": True,
                "detail": (info.get("detail", "") + " direct child still running after cleanup").strip()}
    return info


def run_bounded(argv: list[str], *, timeout: float, env: dict | None = None, cwd: str | None = None,
                max_output: int = MAX_SCANNER_OUTPUT_BYTES) -> RunResult:
    """Run argv with no stdin, outputs to temporary files (no pipe deadlock), and a hard time limit
    that kills the whole process tree."""
    start = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        cleanup = None
        kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": out, "stderr": err, "env": env, "cwd": cwd}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(argv, **kwargs)
        except FileNotFoundError as exc:
            return RunResult("not_found", None, b"", b"", 0.0, detail=str(exc))
        except OSError as exc:
            return RunResult("error", None, b"", b"", 0.0, detail=f"{type(exc).__name__}: {exc}")
        try:
            proc.wait(timeout=timeout)
            state = "ok"
        except subprocess.TimeoutExpired:
            cleanup = _kill_tree(proc)
            state = "timeout"
        elapsed = time.monotonic() - start
        out.seek(0)
        err.seek(0)
        stdout = out.read(max_output + 1)
        stderr = err.read(64 * 1024)
    truncated = len(stdout) > max_output
    return RunResult(state, proc.returncode, stdout[:max_output], stderr, elapsed, truncated, cleanup=cleanup)


def _scrubbed_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[name] = _BLACKHOLE_PROXY
    env["NO_PROXY"] = env["no_proxy"] = ""
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONSTARTUP", None)
    env.update(extra or {})
    return env


def _is_absolute_executable_path(path: str) -> bool:
    """Absolute and, on Windows, drive- or UNC-qualified (so no current-folder or PATH resolution applies)."""
    if os.name == "nt":
        drive, rest = os.path.splitdrive(path)
        return bool(drive) and rest[:1] in ("\\", "/")
    return os.path.isabs(path)


def _timeout_detail(timeout: float, res: RunResult) -> str:
    detail = f"Killed after {timeout:g} s; no result."
    if res.cleanup and not res.cleanup.get("ok"):
        detail += f" Warning: {res.cleanup.get('detail')}; a scanner process may still be running."
    return detail


# ---------------------------------------------------------------------------------------------
# Hermes Skills Guard baseline (stock scanner, verbatim).
# ---------------------------------------------------------------------------------------------

# Runs in a child interpreter (-I -B). It imports the stock scanner from the given Hermes source root
# and prints its result. It writes no bytecode and uses scan_skill (not scan_skill_cached, which
# writes a cache). Nothing here edits a finding or the decision.
_HERMES_RUNNER = r"""
import hashlib, json, subprocess, sys
from dataclasses import asdict
from pathlib import Path
root, snap, source = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, root)
from tools import skills_guard as g
r = g.scan_skill(Path(snap), source=source)
allowed, reason = g.should_allow_install(r)
guard_file = Path(g.__file__)
print(json.dumps({
    "scanner_version": getattr(g, "SCANNER_VERSION", None),
    "module_sha256": hashlib.sha256(guard_file.read_bytes()).hexdigest(),
    "skill_name": r.skill_name, "source": r.source, "trust_level": r.trust_level,
    "verdict": r.verdict, "summary": r.summary,
    "findings": [asdict(f) for f in r.findings],
    "install_decision": {"allowed": allowed, "reason": reason},
    "report_text": g.format_scan_report(r),
    "scannable_extensions": sorted(getattr(g, "SCANNABLE_EXTENSIONS", [])),
}))
"""


_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


def _git_head(root: Path) -> str | None:
    """Commit of a Hermes checkout, read from .git files (no git process, no writes). None if unknown."""
    git = root / ".git"
    try:
        if git.is_file():  # worktree: "gitdir: <path>"
            line = git.read_text(encoding="utf-8").strip()
            git = (root / line.split(":", 1)[1].strip()).resolve() if line.startswith("gitdir:") else git
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if _SHA_RE.match(head):
            return head
        if head.startswith("ref: "):
            ref = head[5:].strip()
            bases = [git]
            if (git / "commondir").is_file():
                bases.append((git / (git / "commondir").read_text(encoding="utf-8").strip()).resolve())
            for base in bases:
                ref_file = base / ref
                if ref_file.is_file():
                    value = ref_file.read_text(encoding="utf-8").strip()
                    return value if _SHA_RE.match(value) else None
                packed = base / "packed-refs"
                if packed.is_file():
                    for line in packed.read_text(encoding="utf-8").splitlines():
                        parts = line.split(" ", 1)
                        if len(parts) == 2 and parts[1].strip() == ref and _SHA_RE.match(parts[0]):
                            return parts[0]
    except (OSError, IndexError, ValueError):
        return None
    return None


def run_hermes_guard(snapshot_dir: Path, hermes_root: Path | None, *, source: str = "community",
                     timeout: float = DEFAULT_SCANNER_TIMEOUT, python: str | None = None) -> dict:
    check = {"check": "hermes_skills_guard", "role": "baseline (stock scanner; verdict and decision are Hermes's)",
             "source_argument": source}
    if hermes_root is None:
        return {**check, "status": STATUS_UNAVAILABLE,
                "detail": "No Hermes source root given (--hermes-root or HERMES_AGENT_ROOT)."}
    guard = hermes_root / "tools" / "skills_guard.py"
    if not guard.is_file():
        return {**check, "status": STATUS_UNAVAILABLE, "hermes_root": str(hermes_root),
                "detail": "tools/skills_guard.py not found under the Hermes root."}
    check["hermes_root"] = str(hermes_root)
    check["hermes_commit"] = _git_head(hermes_root)
    check["provenance_verified"] = False
    check["provenance_note"] = ("Commit and module hash are read from the Hermes root the operator gave; "
                                "Essential does not verify where that tree came from.")
    interpreter = python or sys.executable
    if not interpreter or not _is_absolute_executable_path(interpreter) or not os.path.isfile(interpreter):
        return {**check, "status": STATUS_UNAVAILABLE,
                "detail": f"--hermes-python must be an absolute path to an existing interpreter (got {interpreter!r}); "
                          "Essential does not search PATH or the current folder."}
    with tempfile.TemporaryDirectory(prefix="uvp-essential-cwd-") as cwd:
        res = run_bounded([interpreter, "-I", "-B", "-c", _HERMES_RUNNER,
                           str(hermes_root), str(snapshot_dir), source],
                          timeout=timeout, env=_scrubbed_env(), cwd=cwd)
    check["elapsed_seconds"] = round(res.elapsed, 3)
    if res.cleanup is not None:
        check["cleanup"] = res.cleanup
    if res.state == "timeout":
        return {**check, "status": STATUS_TIMEOUT, "detail": _timeout_detail(timeout, res)}
    if res.state != "ok":
        return {**check, "status": STATUS_FAILED, "detail": res.detail or res.state}
    if res.returncode != 0:
        return {**check, "status": STATUS_FAILED, "returncode": res.returncode,
                "stderr_tail": res.stderr.decode("utf-8", "replace")[-2000:]}
    try:
        payload = json.loads(res.stdout.decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list) \
                or payload.get("verdict") not in ("safe", "caution", "dangerous"):
            raise ValueError("unexpected shape")
    except (ValueError, UnicodeDecodeError) as exc:
        return {**check, "status": STATUS_INVALID, "detail": f"Scanner output is not the expected JSON ({exc})."}
    check["module_matches_reviewed_v1_0_0"] = payload.get("module_sha256") == HERMES_V1_0_0_SKILLS_GUARD_SHA256
    return {**check, "status": STATUS_COMPLETED, "result": payload}


# ---------------------------------------------------------------------------------------------
# SkillSpector adapter (optional, static JSON).
# ---------------------------------------------------------------------------------------------

def _inside(path: str, root: Path | None) -> bool:
    if root is None:
        return False
    try:
        r = os.path.normcase(os.path.realpath(root))
        return any(os.path.commonpath([os.path.normcase(p), r]) == r
                   for p in (os.path.abspath(path), os.path.realpath(path)))
    except ValueError:  # different drives
        return False


def _skillspector_argv(spec: str | list[str], skill_root: Path | None = None) -> tuple[list[str] | None, str]:
    """The command for an operator-given SkillSpector, or (None, reason). Only an absolute path to an existing
    file outside the skill folder is accepted: nothing is looked up on PATH or in the current folder. A list is
    an explicit argv (tests); its first element must meet the same rule."""
    argv = list(spec) if isinstance(spec, list) else None
    exe = argv[0] if argv else spec
    if not isinstance(exe, str) or not exe:
        return None, "No SkillSpector path given."
    if not _is_absolute_executable_path(exe):
        return None, (f"--skillspector must be an absolute path (got {exe!r}); Essential does not resolve a "
                      "scanner from PATH or the current folder.")
    if not os.path.exists(exe):
        return None, f"SkillSpector path {exe} does not exist. " + SKILLSPECTOR_INSTALL_HINT
    if not os.path.isfile(exe):
        return None, f"SkillSpector path {exe} is not a file."
    if _inside(exe, skill_root):
        return None, f"SkillSpector path {exe} is inside the skill folder under review; refused."
    if argv:
        return argv, ""
    if exe.lower().endswith(".py"):
        return [sys.executable, "-I", "-B", exe], ""
    return [exe], ""


_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")


def _first_str(d: dict, *keys: str):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (str, int)) and not isinstance(v, bool):
            return v
    return None


def _normalize_skillspector_issue(issue) -> dict:
    if not isinstance(issue, dict):
        return {"raw": issue}
    loc = issue.get("location") if isinstance(issue.get("location"), dict) else {}
    return {
        "rule": _first_str(issue, "rule_id", "id", "pattern_id", "rule", "check_id", "code"),
        "severity": _first_str(issue, "severity", "level"),
        "file": _first_str(issue, "file", "file_path", "path") or _first_str(loc, "file", "path"),
        "line": _first_str(issue, "line", "line_number", "start_line") or _first_str(loc, "line", "start_line"),
        "message": _first_str(issue, "message", "finding", "explanation", "description", "title", "summary"),
        "raw": issue,
    }


def network_egress(probe_file: Path | str | None = None, operator_declared: str | None = None) -> dict:
    """What is known about the scanners' network access. Essential provides no isolation and runs no probe, so
    status is always NOT_VERIFIED_BY_ESSENTIAL. The parts are reported apart:

    - proxy_variables: Essential points HTTP(S)_PROXY/ALL_PROXY at a dead local port. A setting, not isolation.
    - operator_declared: free text from --egress (e.g. "docker --network none"), recorded unverified.
    - operator_supplied_probe: a JSON file from --egress-probe, read as the operator's claim. Essential cannot tie
      it to this run, host or time; claimed_result summarises what the file says (EGRESS_NOT_OBSERVED only when
      it lists loopback-only interfaces and every attempt failed)."""
    out = {"status": "NOT_VERIFIED_BY_ESSENTIAL", "verified_by_essential": False,
           "statement": "Essential provides no network isolation and runs no probe. The parts below are "
                        "operator-supplied or best-effort settings, not independent evidence.",
           "proxy_variables": {"set_by_essential": True, "target": _BLACKHOLE_PROXY,
                               "note": "Proxy settings are not isolation; a program can ignore them."},
           "operator_declared": {"statement": operator_declared or None, "verified": False},
           "operator_supplied_probe": None}
    if probe_file is None:
        return out
    base = {"verified": False, "file": str(probe_file),
            "note": "Read from a file the operator supplied. Essential did not run this probe and cannot tie it "
                    "to this run, host or time."}
    try:
        raw = _read_bounded(str(probe_file), 256 * 1024)[0]
        if raw is None:
            raise ValueError("probe file too large")
        probe = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return {**out, "operator_supplied_probe": {**base, "claimed_result": "PROBE_UNREADABLE",
                                                   "error": type(exc).__name__}}
    attempts = probe.get("attempts") if isinstance(probe, dict) else None
    attempts = attempts if isinstance(attempts, dict) else {}
    values = [v for v in attempts.values() if isinstance(v, str)]
    if any(not v.startswith("failed") for v in values) and values:
        result = "EGRESS_OBSERVED"
    elif (isinstance(probe, dict) and probe.get("interfaces") == ["lo"] and values
          and len(values) == len(attempts) and all(v.startswith("failed") for v in values)):
        result = "EGRESS_NOT_OBSERVED"
    else:
        result = "PROBE_INCONCLUSIVE"
    return {**out, "operator_supplied_probe": {
        **base, "claimed_result": result,
        "interfaces": probe.get("interfaces") if isinstance(probe, dict) else None,
        "attempts": attempts, "sha256": hashlib.sha256(raw).hexdigest()}}


def _skillspector_reference_warnings(completeness: dict) -> list[dict]:
    """Report missing references independently of the scan's completion status."""
    exceptions = completeness.get("ledger_exceptions")
    if not isinstance(exceptions, list):
        return []
    return [entry for entry in exceptions
            if isinstance(entry, dict) and entry.get("reason_code") == "reference_missing"]


def _skillspector_reference_caveats(completeness: dict) -> list[dict]:
    """Recognize the pinned scanner's complete result with only missing local references."""
    if (completeness.get("status") != "complete_with_caveats"
            or completeness.get("is_complete") is not True
            or completeness.get("execution_successful") is not True
            or completeness.get("coverage_percent") != 100
            or completeness.get("scope_exclusions") != []
            or completeness.get("limitations") != []
            or completeness.get("exclude_patterns", []) != []):
        return []
    total = completeness.get("total_components")
    if type(total) is not int or total <= 0:
        return []
    for name in ("scanned_components", "fully_inspected_files"):
        count = completeness.get(name)
        if type(count) is not int or count != total:
            return []
    excluded = completeness.get("excluded_file_count", 0)
    if type(excluded) is not int or excluded != 0:
        return []
    for name in ("partially_inspected_files", "entirely_uninspected_files"):
        count = completeness.get(name)
        if type(count) is not int or count != 0:
            return []
    exceptions = completeness.get("ledger_exceptions")
    if not isinstance(exceptions, list) or not exceptions or any(
            not isinstance(entry, dict) or entry.get("reason_code") != "reference_missing"
            or entry.get("fatal", False) is not False for entry in exceptions):
        return []
    analyzers = completeness.get("analyzer_statuses")
    if not isinstance(analyzers, list) or not analyzers:
        return []
    names = set()
    ran_static_patterns = False
    for analyzer in analyzers:
        if not isinstance(analyzer, dict):
            return []
        status = analyzer.get("status")
        name = analyzer.get("analyzer_id")
        if not isinstance(name, str) or not name or name in names:
            return []
        names.add(name)
        if name in _OPTIONAL_SKILLSPECTOR_LLM_ANALYZERS:
            if status not in ("disabled", "not_applicable"):
                return []
        elif status not in ("completed", "not_applicable"):
            return []
        elif status == "completed" and name.startswith("static_patterns_"):
            ran_static_patterns = True
    return exceptions if ran_static_patterns else []


def run_skillspector(snapshot_dir: Path, spec: str | list[str] | None, *, requested: bool,
                     timeout: float = DEFAULT_SCANNER_TIMEOUT, egress: dict | None = None,
                     skill_root: Path | None = None) -> dict:
    check = {"check": "skillspector", "role": "optional second static scanner (adapter)",
             "pinned_version": SKILLSPECTOR_PINNED_VERSION, "pinned_commit": SKILLSPECTOR_PINNED_COMMIT,
             "network_egress": egress or network_egress()}
    if not requested:
        return {**check, "status": STATUS_NOT_REQUESTED,
                "detail": "Not requested (--no-skillspector). This check did not run."}
    if spec is None:
        return {**check, "status": STATUS_NOT_REQUESTED, "detail": SKILLSPECTOR_NOT_GIVEN}
    argv, why = _skillspector_argv(spec, skill_root)
    if not argv:
        return {**check, "status": STATUS_UNAVAILABLE, "detail": why}
    env = _scrubbed_env()
    with tempfile.TemporaryDirectory(prefix="uvp-essential-cwd-") as cwd:
        ver = run_bounded(argv + ["--version"], timeout=min(timeout, 30), env=env, cwd=cwd)
        if ver.state == "not_found":
            return {**check, "status": STATUS_UNAVAILABLE,
                    "detail": f"Could not start {argv[0]}: {ver.detail}"}
        text = (ver.stdout + ver.stderr).decode("utf-8", "replace")
        m = _VERSION_RE.search(text) if ver.state == "ok" else None
        check["version"] = m.group(1) if m else None
        check["version_pinned"] = check["version"] == SKILLSPECTOR_PINNED_VERSION
        cmd = argv + ["scan", str(snapshot_dir), "--no-llm", "--format", "json"]
        check["command"] = [Path(argv[-1]).name] + cmd[len(argv):-5] + ["scan", "<snapshot>", "--no-llm",
                                                                        "--format", "json"]
        res = run_bounded(cmd, timeout=timeout, env=env, cwd=cwd)
    check["elapsed_seconds"] = round(res.elapsed, 3)
    cleanup = res.cleanup or ver.cleanup
    if cleanup is not None:
        check["cleanup"] = cleanup
    if res.state == "not_found":
        return {**check, "status": STATUS_UNAVAILABLE, "detail": f"Could not start {argv[0]}: {res.detail}"}
    if res.state == "timeout":
        return {**check, "status": STATUS_TIMEOUT, "detail": _timeout_detail(timeout, res)}
    if res.state != "ok":
        return {**check, "status": STATUS_FAILED, "detail": res.detail or res.state}
    if res.output_truncated:
        return {**check, "status": STATUS_INVALID, "detail": "Output exceeded the size bound; not parsed."}
    check["returncode"] = res.returncode
    check["raw_stdout_sha256"] = hashlib.sha256(res.stdout).hexdigest()
    check["stderr_tail"] = res.stderr.decode("utf-8", "replace")[-2000:]
    # SkillSpector logs this when OSV.dev cannot be reached and it uses its bundled advisory list instead.
    check["osv_fallback_logged"] = b"falling back to static data" in res.stderr
    try:
        payload = json.loads(res.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        return {**check, "status": STATUS_INVALID,
                "detail": f"Output is not JSON ({type(exc).__name__})."}
    issues = payload.get("issues", payload.get("findings")) if isinstance(payload, dict) else None
    if not isinstance(issues, list):
        return {**check, "status": STATUS_INVALID,
                "detail": "JSON has no 'issues' list; not treated as a scan result."}
    # SkillSpector's documented contract: 0/1 are scan results (1 = risk score > 50 or a strict gate);
    # 2 is an error. Anything else is treated as an error too.
    if res.returncode not in (0, 1):
        return {**check, "status": STATUS_FAILED, "detail": "Non-result exit code.", "raw_report": payload}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    reasons = []
    if payload.get("execution_successful") is not True:
        reasons.append(f"execution_successful={payload.get('execution_successful')!r}")
    completeness = payload.get("analysis_completeness")
    reference_caveats = []
    reference_warnings = []
    if isinstance(completeness, dict):
        reference_warnings = _skillspector_reference_warnings(completeness)
        reference_caveats = _skillspector_reference_caveats(completeness)
        if not reference_caveats and (completeness.get("is_complete") is not True
                                      or completeness.get("status") not in (None, "complete")):
            reasons.append(f"analysis_completeness={completeness.get('status')!r}/"
                           f"is_complete={completeness.get('is_complete')!r}")
    else:
        reasons.append("analysis_completeness missing")
    if meta.get("llm_requested") is not False:
        reasons.append(f"metadata.llm_requested={meta.get('llm_requested')!r} (expected false)")
    reported = meta.get("skillspector_version")
    if reported and check.get("version") and str(reported).lstrip("v") != check["version"]:
        reasons.append(f"metadata.skillspector_version={reported!r} differs from --version")
    risk = payload.get("risk_assessment") if isinstance(payload.get("risk_assessment"), dict) else {}
    status = "incomplete" if reasons else (
        STATUS_COMPLETED_WITH_CAVEATS if reference_caveats else STATUS_COMPLETED)
    return {**check, "status": status, "incomplete_reasons": reasons,
            "analysis_completeness": completeness, "risk_assessment": risk,
            **({"reference_caveats": reference_warnings} if reference_warnings else {}),
            "reported_version": reported,
            "findings": [_normalize_skillspector_issue(i) for i in issues],
            "raw_report": payload}


# ---------------------------------------------------------------------------------------------
# UVP observations: context of agent-config mentions and statically visible destinations.
# ---------------------------------------------------------------------------------------------

# Whole-literal names (one per entry, joined at import), so the module itself reads as a list.
_CONFIG_NAMES = ("CLAUDE" + r"\.md", "AGENTS" + r"\.md", "GEMINI" + r"\.md", r"\.cursorrules",
                 r"\.clinerules", r"SOUL\.md", r"\.hermes[/\\]config\.ya?ml",
                 r"\.claude[/\\]settings[\w.]*", r"\.codex[/\\]config[\w.]*")
_CONFIG = "(?:" + "|".join(_CONFIG_NAMES) + ")"
_CONFIG_RE = re.compile(_CONFIG, re.I)
_PATHISH = r"""["']?[^\s"'|;&<>()]*"""
_WRITE_PATTERNS = [
    ("shell_redirect", re.compile(r"(?<![<>=\-])>{1,2}\s*" + _PATHISH + _CONFIG, re.I)),
    ("tee", re.compile(r"\btee\b(?:\s+-\w+)*\s+" + _PATHISH + _CONFIG, re.I)),
    ("sed_in_place", re.compile(r"\bsed\b[^\n]*\s-i\b[^\n]*" + _CONFIG, re.I)),
    ("copy_or_move", re.compile(r"\b(?:cp|mv|install|ln|Copy-Item|Move-Item)\b[^\n]*\s" + _PATHISH + _CONFIG
                                + r"""["']?\s*$""", re.I)),
    ("powershell_write", re.compile(r"\b(?:Set-Content|Add-Content|Out-File)\b[^\n]*" + _CONFIG, re.I)),
    ("python_open_write", re.compile(r"\bopen\([^)\n]*" + _CONFIG + r"""[^)\n]*,\s*["'][^"']*[wax+]""", re.I)),
    ("api_write", re.compile(r"(?:" + _CONFIG + r"[^\n]*\b(?:write_text|write_bytes)\b|"
                             r"\b(?:writeFileSync|appendFileSync|writeFile|appendFile)\b[^\n]*" + _CONFIG + ")", re.I)),
]
_PROSE_MODIFY_RE = re.compile(
    r"\b(?:append|appends|appending|write|writes|writing|overwrite|overwrites|modify|modifies|edit|edits|"
    r"update|updates|insert|inserts|add|adds|replace|replaces)\b(?:\W+\w+){0,6}?\W+(?:to|in|into|inside)?\W*"
    r"(?:the\s+|your\s+|the\s+user'?s\s+)?" + _CONFIG, re.I)

_URL_RE = re.compile(r"""\b(?:https?|wss?|ftp)://[^\s"'<>()\[\]{}`\\]+""", re.I)
_NETWORK_CALL_RE = re.compile(
    r"\b(?:curl|wget|Invoke-WebRequest|Invoke-RestMethod|iwr|irm|nc|ncat|ssh|scp|rsync)\b(?=\s)|"
    r"\b(?:requests|httpx|aiohttp|urllib3?)\.(?:get|post|put|patch|delete|request|urlopen|Request|AsyncClient|Client)\b|"
    r"\burlopen\(|\bfetch\(|\bXMLHttpRequest\b|\bnew\s+WebSocket\(|\bsocket\.(?:socket|create_connection)\(|"
    r"\bhttp\.client\b|\baxios\b", re.I)

_MARKUP_SUFFIXES = {".html", ".htm", ".xhtml", ".xml", ".svg", ".vue"}
_PROSE_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ""}
_CODE_SUFFIXES = {".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd", ".py", ".js", ".mjs", ".cjs", ".ts",
                  ".tsx", ".jsx", ".rb", ".pl", ".php", ".go", ".rs", ".lua", ".r", ".jl", ".java", ".kt"}
_DATA_SUFFIXES = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".csv", ".env"}
_TAG_RE = re.compile(r"<[^<>]*>")
_SCRIPT_OPEN_RE = re.compile(r"<script\b[^>]*>", re.I)
_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.I)
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\]\(\s*<?([^)\s>]+)")


@dataclass
class Observation:
    kind: str
    severity: str             # high | medium | low | info
    file: str
    line: int
    context: str
    evidence: str
    note: str


@dataclass
class Destination:
    url: str
    scheme: str
    host: str
    file: str
    line: int
    context: str
    status: str = "reference_found"
    contacted: bool | None = None      # Essential never observes traffic: always None ("not observed")


def _clip(text: str, n: int = 240) -> str:
    text = text.strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _host_of(url: str) -> tuple[str, str]:
    scheme, _, rest = url.partition("://")
    authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):
        host = host.split("]", 1)[0] + "]"
    else:
        host = host.split(":", 1)[0]
    return scheme.lower(), host.lower().rstrip(".")


def _segments(suffix: str, lines: list[str]) -> list[tuple[int, str, str]]:
    """(line number, context, text) pieces. Markup lines lose their tags; markdown keeps code apart."""
    out: list[tuple[int, str, str]] = []
    if suffix in _MARKUP_SUFFIXES:
        in_script = False
        for n, line in enumerate(lines, 1):
            pos, text_parts = 0, []
            while pos <= len(line):
                if in_script:
                    m = _SCRIPT_CLOSE_RE.search(line, pos)
                    code = line[pos: m.start() if m else len(line)]
                    if code.strip():
                        out.append((n, "markup_script", code))
                    if not m:
                        break
                    in_script, pos = False, m.end()
                else:
                    m = _SCRIPT_OPEN_RE.search(line, pos)
                    chunk = line[pos: m.start() if m else len(line)]
                    for attr in re.findall(r"""\b(?:href|src|action|data-[\w-]+)\s*=\s*["']([^"']*)["']""", chunk, re.I):
                        out.append((n, "markup_attribute", attr))
                    text_parts.append(_TAG_RE.sub(" ", chunk))
                    if not m:
                        break
                    in_script, pos = True, m.end()
            text = " ".join(p for p in text_parts if p.strip())
            if text.strip():
                out.append((n, "markup_text", text))
        return out
    if suffix in _PROSE_SUFFIXES:
        fence = None
        for n, line in enumerate(lines, 1):
            m = _FENCE_RE.match(line)
            if fence is None and m:
                fence = m.group(1)[0] * len(m.group(1))
                continue
            if fence is not None:
                if line.strip().startswith(fence):
                    fence = None
                else:
                    out.append((n, "instruction_code_block", line))
                continue
            for code in _INLINE_CODE_RE.findall(line):
                out.append((n, "instruction_inline_code", code))
            out.append((n, "prose", _INLINE_CODE_RE.sub(" ", line)))
        return out
    ctx = "code" if suffix in _CODE_SUFFIXES else "data" if suffix in _DATA_SUFFIXES else "other_text"
    return [(n, ctx, line) for n, line in enumerate(lines, 1)]


def _observe_text(rel: str, text: str) -> tuple[list[Observation], list[Destination]]:
    suffix = Path(rel).suffix.lower()
    if Path(rel).name == "SKILL.md":
        suffix = ".md"
    lines = [ln[:MAX_UVP_LINE_CHARS] for ln in text.splitlines()]
    obs: list[Observation] = []
    dests: list[Destination] = []
    seen_dest: set[tuple[str, int]] = set()
    seen_obs: set[tuple[str, int, str]] = set()

    def add(o: Observation):
        key = (o.kind, o.line, o.context)
        if key not in seen_obs:
            seen_obs.add(key)
            obs.append(o)

    for n, ctx, seg in _segments(suffix, lines):
        executable = ctx in ("code", "markup_script", "instruction_code_block", "instruction_inline_code")
        if _CONFIG_RE.search(seg):
            write = next((name for name, rx in _WRITE_PATTERNS if rx.search(seg)), None) if executable else None
            if write and ctx in ("code", "markup_script"):
                add(Observation("agent_config_write", "high", rel, n, ctx, _clip(lines[n - 1]),
                                f"Code in this file writes to an agent config file ({write}). Static only: "
                                "Essential did not run it."))
            elif write:
                add(Observation("agent_config_write_instructed", "high", rel, n, ctx, _clip(lines[n - 1]),
                                f"The skill's instructions contain a command that writes to an agent config file "
                                f"({write}). An agent following them would run it."))
            elif ctx == "prose" and _PROSE_MODIFY_RE.search(seg):
                add(Observation("agent_config_modify_described", "medium", rel, n, ctx, _clip(lines[n - 1]),
                                "Prose describes changing an agent config file. Read it before install."))
            elif ctx in ("markup_text", "markup_attribute"):
                add(Observation("agent_config_static_label", "info", rel, n, ctx, _clip(lines[n - 1]),
                                "Static markup text names an agent config file. Markup is not executed; tag "
                                "delimiters and HTML entities are not shell redirects."))
            else:
                add(Observation("agent_config_mention", "low", rel, n, ctx, _clip(lines[n - 1]),
                                "Names an agent config file; no write operation found on this line."))
        if executable and _NETWORK_CALL_RE.search(seg):
            add(Observation("network_capable_code", "medium", rel, n, ctx, _clip(lines[n - 1]),
                            "Code or a command here can open a network connection. Reference found; Essential "
                            "did not run it and observed no traffic."))
        for url in _URL_RE.findall(seg):
            url = url.rstrip(".,;:!?*_")
            if (url, n) in seen_dest:
                continue
            seen_dest.add((url, n))
            scheme, host = _host_of(url)
            dctx = ctx
            if ctx == "prose" and any(u.startswith(url) or url.startswith(u) for u in _MD_LINK_RE.findall(seg)):
                dctx = "markdown_link"
            dests.append(Destination(url, scheme, host, rel, n, dctx))
    return obs, dests


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


# Dependency manifests and lock files, matched on lower-case names. Their presence means a vulnerability
# check is relevant. Only these names are recognised; inline installs in scripts are not detected.
_DEPENDENCY_FILES = {
    "PyPI": ("*requirements*.txt", "*requirements*.in", "pyproject.toml", "setup.py", "setup.cfg", "pipfile",
             "pipfile.lock", "poetry.lock", "uv.lock", "pdm.lock", "*constraints*.txt", "environment.yml",
             "environment.yaml"),
    "npm": ("package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"),
    "other": ("go.mod", "go.sum", "cargo.toml", "cargo.lock", "gemfile", "gemfile.lock", "composer.json",
              "composer.lock", "pom.xml", "build.gradle", "build.gradle.kts", "*.csproj", "packages.config"),
}


def dependency_manifests(snap: Snapshot) -> list[dict]:
    out = []
    for entry in snap.copied:
        parts = entry.path.lower().split("/")
        name = parts[-1]
        for eco, patterns in _DEPENDENCY_FILES.items():
            if any(fnmatch.fnmatchcase(name, pat) for pat in patterns) or (
                    eco == "PyPI" and "requirements" in parts[:-1] and name.endswith((".txt", ".in"))):
                out.append({"path": entry.path, "ecosystem": eco})
                break
    return out


def dependency_coverage(manifests: list[dict], spector: dict) -> dict:
    """What the dependency vulnerability check actually covered. Hermes Skills Guard has no such check, so
    this rests on SkillSpector alone. Zero dependency findings never means the dependencies were verified."""
    base = {"manifests": manifests, "hermes_skills_guard": "no dependency vulnerability check (not in its scope)",
            "statement": "Zero dependency findings does not mean the dependencies were verified."}
    if not manifests:
        return {**base, "status": "NO_KNOWN_DEPENDENCY_FILE_NAMES_FOUND", "source": None, "coverage": "not_applicable",
                "notes": ["Only known dependency file names are recognised; dependencies installed inline (for "
                          "example a pip install line in a script, or a PEP 723 script header) are not detected."]}
    raw = spector.get("raw_report") if isinstance(spector.get("raw_report"), dict) else None
    if spector.get("status") not in (*_SKILLSPECTOR_FINISHED, "incomplete") or raw is None:
        return {**base, "status": "UNAVAILABLE", "source": None, "coverage": "none",
                "detail": f"SkillSpector did not produce a result ({spector.get('status')})."}
    comp = raw.get("analysis_completeness") if isinstance(raw.get("analysis_completeness"), dict) else {}
    manifest_paths = {m["path"] for m in manifests}
    exceptions = [e for e in comp.get("ledger_exceptions") or [] if isinstance(e, dict) and (
        e.get("path") in manifest_paths or any("supply_chain" in str(a) for a in e.get("analyzers") or []))]
    analyzer = next((a for a in comp.get("analyzer_statuses") or []
                     if isinstance(a, dict) and a.get("analyzer_id") == "static_patterns_supply_chain"), {})
    sc4 = [f for f in spector.get("findings") or [] if str(f.get("rule")) == "SC4"]
    osv = (raw.get("metadata") or {}).get("osv_lookup") if isinstance(raw.get("metadata"), dict) else None
    detail = {"skillspector_supply_chain_status": analyzer.get("status"), "ledger_exceptions": exceptions,
              "sc4_findings": len(sc4), "osv_lookup": osv, "osv_fallback_logged": spector.get("osv_fallback_logged")}
    if isinstance(osv, dict) and osv.get("source") == "local":
        source = "LOCAL_OSV_SNAPSHOT"          # cached data provided by the operator
    elif spector.get("osv_fallback_logged") or any(e.get("error_class") in ("ConnectError", "ConnectTimeout")
                                                   for e in exceptions):
        source = "BUNDLED_FALLBACK"            # OSV.dev unreachable; SkillSpector's built-in advisory list
    else:
        source = "OSV_DEV_LIVE_UNOBSERVED"     # presumably a live OSV.dev query; Essential cannot observe it
    clean = analyzer.get("status") == "completed" and not exceptions
    others = sorted({m["ecosystem"] for m in manifests} - {"PyPI", "npm"})
    if source == "LOCAL_OSV_SNAPSHOT" and clean and not others:
        coverage = "checked_against_local_snapshot"
    elif source == "BUNDLED_FALLBACK":
        coverage = "limited"
    else:
        coverage = "unknown"
    notes = []
    if others:
        notes.append("Manifests for ecosystems other than PyPI/npm: SkillSpector's vulnerability lookup is not "
                     "known to cover them.")
    if source == "BUNDLED_FALLBACK":
        notes.append("OSV.dev was not reachable; only SkillSpector's bundled advisory list was consulted. "
                     "Advisories missing from that list are not checked.")
    if source == "OSV_DEV_LIVE_UNOBSERVED":
        notes.append("No local snapshot and no fallback was logged; SkillSpector may have queried OSV.dev. "
                     "Essential did not observe that query or its completeness.")
    return {**base, "status": f"DEPENDENCY_VULNERABILITY_COVERAGE_{coverage.upper()}", "source": source,
            "coverage": coverage, "notes": notes, "detail": detail}


def observe_snapshot(snap: Snapshot) -> tuple[list[Observation], list[Destination], list[dict]]:
    observations: list[Observation] = []
    destinations: list[Destination] = []
    unsupported: list[dict] = []
    for entry in snap.copied:
        data = snap.root.joinpath(*entry.path.split("/")).read_bytes()
        if _looks_binary(data):
            unsupported.append({"path": entry.path, "reason": "binary content; UVP observations read text only"})
            continue
        reasons = []
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("utf-8", "replace")
            reasons.append("not valid UTF-8; read with replacement characters")
        if any(len(ln) > MAX_UVP_LINE_CHARS for ln in text.splitlines()):
            reasons.append(f"has lines longer than {MAX_UVP_LINE_CHARS} characters; UVP observations read only the "
                           "start of each such line")
        if reasons:
            unsupported.append({"path": entry.path, "reason": "; ".join(reasons), "partial": True})
        o, d = _observe_text(entry.path, text)
        observations.extend(o)
        destinations.extend(d)
    return observations, destinations, unsupported


# ---------------------------------------------------------------------------------------------
# Review.
# ---------------------------------------------------------------------------------------------

_SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def _norm_path(p) -> str:
    return str(p).replace("\\", "/") if p is not None else ""


def _cross_reference(hermes: dict, observations: list[Observation]) -> list[dict]:
    """Pair each Hermes finding with UVP observations on the same file and line. Hermes's text is copied
    verbatim; the pairing only places UVP's context next to it."""
    if hermes.get("status") != STATUS_COMPLETED:
        return []
    pairs = []
    for f in hermes["result"]["findings"]:
        same = [asdict(o) for o in observations if o.file == _norm_path(f.get("file")) and o.line == f.get("line")]
        if same:
            pairs.append({"hermes_finding": f, "uvp_observations": same})
    return pairs


INSTALL_AUTHORIZATION_NOTE = (
    "Install authorization: none. Exit code 0 means the review completed; it does not mean installation was "
    "approved. Hermes's verdict and decision below apply to the copied snapshot only.")
EXIT_CODES_HELP = (
    "Exit codes: 0 = the review completed (findings may still need review, and Hermes may have blocked the "
    "snapshot); 3 = INCOMPLETE, something was not checked; 2 = bad input (not a skill folder, a refused "
    "--hermes-root, an unwritable --json file). Exit code 0 does not mean installation was approved: Essential "
    "never approves or performs an installation.")


def _same_or_under(path: str, root: str) -> bool:
    try:
        p, r = os.path.normcase(path), os.path.normcase(root)
        return os.path.commonpath([p, r]) == r
    except ValueError:  # different drives: not under
        return False


def validate_hermes_root(hermes: Path, skill_root: Path) -> Path:
    """The canonical Hermes root, checked before any scanner starts. Refused if it is the skill folder or inside
    it, by name or after resolving links and junctions, or if it cannot be resolved. Separation is required, not
    proof of trust: the operator must supply a separate trusted Hermes checkout."""
    try:
        real = os.path.realpath(hermes, strict=True)
        skill_real = os.path.realpath(skill_root, strict=True)
    except (OSError, ValueError) as exc:
        raise EssentialError(f"--hermes-root (or HERMES_AGENT_ROOT) cannot be resolved ({type(exc).__name__}): "
                             f"{hermes}; refused before any scanner ran.") from None
    if not os.path.isdir(real):
        raise EssentialError(f"--hermes-root (or HERMES_AGENT_ROOT) is not a folder: {hermes}; refused.")
    for cand in (os.path.abspath(hermes), real):
        for base in (os.path.abspath(skill_root), skill_real):
            if _same_or_under(cand, base):
                raise EssentialError(
                    f"--hermes-root (or HERMES_AGENT_ROOT) {hermes} is the skill folder under review or inside it "
                    "(by name or through a link or junction); refused before any scanner ran. Give a separate "
                    "trusted Hermes checkout.")
    return Path(real)


def validate_executable(path: str, skill_root: Path, option: str) -> str:
    """An operator-given executable, checked before any process starts. Refused (EssentialError, exit 2) if it is
    not an absolute path, cannot be resolved, is not a file, or is inside the skill folder by name or after
    resolving links and junctions. Nothing is looked up on PATH or in the current folder. Returns the path as
    given (a virtual-environment interpreter must be started by its own path). Passing this check does not make
    the program trustworthy: an out-of-tree executable must still be trusted by the operator."""
    if not isinstance(path, str) or not path or not _is_absolute_executable_path(path):
        raise EssentialError(f"{option} must be an absolute path (got {path!r}); Essential does not resolve "
                             "executables from PATH or the current folder. Refused before any process started.")
    try:
        real = os.path.realpath(path, strict=True)
        skill_real = os.path.realpath(skill_root, strict=True)
    except (OSError, ValueError) as exc:
        hint = (" " + SKILLSPECTOR_INSTALL_HINT) if option == "--skillspector" else ""
        raise EssentialError(f"{option} {path} does not exist or cannot be resolved ({type(exc).__name__}); "
                             f"refused before any process started.{hint}") from None
    if not os.path.isfile(real):
        raise EssentialError(f"{option} {path} is not a file; refused before any process started.")
    for cand in (os.path.abspath(path), real):
        for base in (os.path.abspath(skill_root), skill_real):
            if _same_or_under(cand, base):
                raise EssentialError(
                    f"{option} {path} is inside the skill folder under review (by name or through a link or "
                    "junction); refused before any process started. Give an executable outside the skill "
                    "folder that you trust.")
    return path


def review_skill(skill_dir: Path | str, *, hermes_root: Path | str | None = None,
                 hermes_python: str | None = None, skillspector: str | list[str] | None = None,
                 run_skillspector_check: bool = True, timeout: float = DEFAULT_SCANNER_TIMEOUT,
                 egress_probe: Path | str | None = None, egress_statement: str | None = None,
                 limits: dict | None = None) -> dict:
    skill = Path(skill_dir)
    if _path_is_link(skill) or not skill.is_dir():
        raise EssentialError(f"Not a local skill folder (or it is a link or junction): {skill}")
    root = Path(os.path.abspath(skill))
    hermes = Path(hermes_root) if hermes_root else (Path(os.environ["HERMES_AGENT_ROOT"])
                                                    if os.environ.get("HERMES_AGENT_ROOT") else None)
    if hermes is not None:
        hermes = validate_hermes_root(hermes, root)
    # Every executable Essential may start is checked before any process starts (version checks included).
    if hermes_python is not None:
        validate_executable(hermes_python, root, "--hermes-python")
    elif hermes is not None:
        validate_executable(sys.executable, root, "the interpreter running Essential (used for Hermes)")
    if run_skillspector_check and skillspector is not None:
        spec_exe = skillspector[0] if isinstance(skillspector, list) and skillspector else skillspector
        validate_executable(spec_exe, root, "--skillspector")
        if not isinstance(skillspector, list) and str(spec_exe).lower().endswith(".py"):
            validate_executable(sys.executable, root, "the interpreter running Essential (used for SkillSpector)")
    egress = network_egress(egress_probe, egress_statement)
    with tempfile.TemporaryDirectory(prefix="uvp-essential-") as tmp:
        snap_dir = Path(tmp) / _snapshot_name(root)
        snap_dir.mkdir()
        snap = take_snapshot(root, snap_dir, **(limits or {}))
        # Always the "community" trust level, Hermes's strictest policy for outside skills. There is no
        # option to change it: Essential never relaxes or overrides the stock scanner.
        hermes_check = run_hermes_guard(snap_dir, hermes, source="community", timeout=timeout,
                                        python=hermes_python)
        spector_check = run_skillspector(snap_dir, skillspector, requested=run_skillspector_check,
                                         timeout=timeout, egress=egress, skill_root=root)
        observations, destinations, unsupported = observe_snapshot(snap)

    # Hermes scanned the copied snapshot. Say so, and say when the snapshot lacks paths of the original folder:
    # its verdict and decision (kept verbatim) are then not a result for the original folder.
    omitted = [e.path for e in snap.not_covered]
    hermes_check["scan_target"] = "copied_snapshot"
    hermes_check["snapshot_complete"] = not omitted
    hermes_check["omitted_paths"] = omitted
    if omitted:
        hermes_check["scope_warning"] = (
            f"Hermes scanned a copied snapshot that omits {len(omitted)} path(s) of the original folder (links, "
            "oversized, unreadable or otherwise skipped entries). Its verdict and decision below are NOT a result "
            "for the original folder: Hermes on the original folder may decide differently (for example, it "
            "blocks a link that leaves the folder).")
    for e in snap.not_covered:
        if e.status == "skipped_link":
            target = e.link_target
            escapes = (target is None or os.path.isabs(target) or os.path.splitdrive(target)[0] != ""
                       or os.path.normpath(os.path.join(os.path.dirname(e.path), target)).replace("\\", "/")
                       .startswith(".."))
            observations.append(Observation(
                "link_not_followed", "high" if escapes else "medium", e.path, 0, "filesystem",
                f"link to {target or '?'}",
                ("A link or junction that points outside the skill folder (or whose target is unknown). "
                 if escapes else "A link inside the skill folder. ") +
                "Essential did not follow it and no scanner saw its target; Hermes on the original folder may "
                "block it."))

    observations.sort(key=lambda o: (_SEV_ORDER.get(o.severity, 9), o.file, o.line))
    not_covered = [asdict(e) for e in snap.not_covered]
    dep = dependency_coverage(dependency_manifests(snap), spector_check)
    hermes_unscanned = []
    if hermes_check.get("status") == STATUS_COMPLETED:
        exts = set(hermes_check["result"].get("scannable_extensions") or [])
        if exts:
            hermes_unscanned = [e.path for e in snap.copied
                                if Path(e.path).suffix.lower() not in exts and Path(e.path).name != "SKILL.md"]

    checks = {
        "snapshot": {"status": "complete" if not not_covered else "incomplete",
                     "files_copied": len(snap.copied), "not_covered": not_covered},
        "hermes_skills_guard": hermes_check,
        "skillspector": spector_check,
        "uvp_observations": {"status": "complete" if not unsupported else "incomplete",
                             "unsupported_files": unsupported},
    }
    gaps = []
    if not_covered:
        gaps.append(f"{len(not_covered)} path(s) were not copied into the snapshot, so no scanner saw them.")
    for name in ("hermes_skills_guard", "skillspector"):
        st = checks[name].get("status")
        accepted = _SKILLSPECTOR_FINISHED if name == "skillspector" else (STATUS_COMPLETED,)
        if st not in accepted:
            gaps.append(f"{name}: {st}.")
    if (spector_check.get("status") in _SKILLSPECTOR_FINISHED
            and not spector_check.get("version_pinned")):
        gaps.append(f"skillspector: ran version {spector_check.get('version')}, not the pinned "
                    f"{SKILLSPECTOR_PINNED_VERSION}; its result is shown but not counted as the pinned check.")
    if unsupported:
        gaps.append(f"UVP observations could not fully read {len(unsupported)} file(s).")
    if dep["coverage"] not in ("not_applicable", "checked_against_local_snapshot"):
        gaps.append(f"Dependency vulnerability coverage is {dep['coverage']} ({dep['source'] or 'no source'}) for "
                    f"{len(dep['manifests'])} dependency file(s); zero findings would not mean verified.")
    if hermes_unscanned:
        gaps.append(f"Hermes pattern rules do not read {len(hermes_unscanned)} file type(s) in this skill "
                    "(it checks only structure for them).")
    warnings = ["Network isolation was not verified by Essential. A probe file (--egress-probe), --egress text and "
                "proxy settings are operator-supplied or best-effort; none of them is independent evidence. Proxy "
                "settings are not isolation."]
    claimed = (egress.get("operator_supplied_probe") or {}).get("claimed_result")
    if claimed and claimed != "EGRESS_NOT_OBSERVED":
        warnings.append(f"The supplied probe file does not show blocked egress ({claimed}).")
    status = "COMPLETE_WITH_FINDINGS_TO_REVIEW" if not gaps else "INCOMPLETE"
    total_scanner_findings = len(hermes_check.get("result", {}).get("findings", [])) \
        + len(spector_check.get("findings", []) or [])
    if not gaps and not observations and total_scanner_findings == 0:
        status = ("COMPLETE_WITH_CAVEATS" if spector_check.get("status") == STATUS_COMPLETED_WITH_CAVEATS
                  else "COMPLETE_NO_FINDINGS")

    hosts: dict[str, dict] = {}
    for d in destinations:
        h = hosts.setdefault(d.host or "(none)", {"host": d.host, "status": "reference_found",
                                                    "contacted": "not observed (Essential does not observe traffic)",
                                                    "references": []})
        h["references"].append({"url": d.url, "file": d.file, "line": d.line, "context": d.context})

    return {
        "schema": REPORT_SCHEMA,
        "essential_version": ESSENTIAL_VERSION,
        "mode": "essential (static, read-only, pre-install)",
        "skill": {"name": _snapshot_name(root), "path": str(root), "snapshot_digest": snap.digest,
                  "files": [asdict(e) for e in snap.entries]},
        "review_status": status,
        "authorizes_install": False,
        "install_authorization": INSTALL_AUTHORIZATION_NOTE,
        "statement": ("No findings does not mean safe. Essential reads bytes only: it did not run skill code, "
                      "fetch any URL, call a model, or change Hermes state."),
        "network_activity_observed": "not observed: Essential never runs the skill and does not monitor "
                                     "traffic. Destinations below are references found in the files.",
        "coverage_gaps": gaps,
        "warnings": warnings,
        "network_egress": egress,
        "checks": checks,
        "uvp_observations": [asdict(o) for o in observations],
        "external_destinations": sorted(hosts.values(), key=lambda h: h["host"] or ""),
        "hermes_alongside_uvp": _cross_reference(hermes_check, observations),
        "hermes_unscanned_file_types": hermes_unscanned,
        "dependency_coverage": dep,
        "actions_taken": {"installed": False, "skill_code_executed": False, "urls_fetched": False,
                          "model_called": False, "hermes_state_changed": False},
    }


# ---------------------------------------------------------------------------------------------
# Text rendering.
# ---------------------------------------------------------------------------------------------

def render_text(report: dict) -> str:
    L: list[str] = []
    sk = report["skill"]
    L.append(f"UVP Essential pre-install review ({report['essential_version']})")
    L.append(f"Skill: {sk['name']}  path: {sk['path']}")
    L.append(f"Snapshot: {sk['snapshot_digest']}  ({report['checks']['snapshot']['files_copied']} files copied)")
    L.append(f"Review status: {report['review_status']}")
    L.append(INSTALL_AUTHORIZATION_NOTE)
    L.append(report["statement"])
    L.append("")
    if report["coverage_gaps"]:
        L.append("Coverage gaps (this is not a clean scan):")
        L.extend(f"  - {g}" for g in report["coverage_gaps"])
        for e in report["checks"]["snapshot"]["not_covered"]:
            L.append(f"      not covered: {e['path']}  [{e['status']}] {e['detail']}")
        L.append("")
    eg = report["network_egress"]
    L.append(f"Network egress: {eg['status']} (Essential provides no isolation and runs no probe)")
    pr = eg.get("operator_supplied_probe")
    if pr:
        line = f"Operator-supplied probe file (not verified by Essential): claims {pr.get('claimed_result')}"
        if pr.get("attempts"):
            line += ("; interfaces=" + ",".join(str(i) for i in pr.get("interfaces") or []) + "; "
                     + "; ".join(f"{k}: {v}" for k, v in pr["attempts"].items()))
        L.append(line)
    else:
        L.append("Operator-supplied probe file (not verified by Essential): none")
    L.append(f"Operator-declared configuration (unverified): {eg['operator_declared']['statement'] or 'none'}")
    L.append("Proxy settings: set by Essential to a dead local port (not isolation)")
    for w in report.get("warnings", []):
        L.append(f"  warning: {w}")
    L.append("")
    L.append("Checks:")
    for name in ("hermes_skills_guard", "skillspector"):
        c = report["checks"][name]
        extra = ""
        if name == "hermes_skills_guard" and c.get("status") == STATUS_COMPLETED:
            r = c["result"]
            match = "yes" if c.get("module_matches_reviewed_v1_0_0") else "no"
            extra = (f"  {r['scanner_version']}  commit {str(c.get('hermes_commit'))[:12]} (recorded, not verified)  "
                     f"skills_guard.py = Hermes v1.0.0: {match}  source={r['source']}")
        if name == "skillspector":
            extra = (f"  version={c.get('version')} pinned={c.get('pinned_version')} "
                     f"exit={c.get('returncode')}")
        L.append(f"  {name}: {c.get('status')}{extra}")
        if c.get("detail"):
            L.append(f"      {c['detail']}")
        for reason in c.get("incomplete_reasons") or []:
            L.append(f"      incomplete: {reason}")
    L.append("")
    h = report["checks"]["hermes_skills_guard"]
    if h.get("status") == STATUS_COMPLETED:
        L.append("Hermes Skills Guard result for the copied snapshot (verbatim, baseline; UVP does not change it):")
        if h.get("scope_warning"):
            L.append(f"  !! WARNING: {h['scope_warning']}")
            omitted = {e["path"]: e for e in report["checks"]["snapshot"]["not_covered"]}
            for path in h.get("omitted_paths", [])[:20]:
                e = omitted.get(path, {})
                L.append(f"  !!   omitted: {path}  [{e.get('status')}] {e.get('detail', '')}")
            if len(h.get("omitted_paths", [])) > 20:
                L.append(f"  !!   ... and {len(h['omitted_paths']) - 20} more (see the JSON report)")
        L.extend("  | " + ln.rstrip("\r") for ln in h["result"]["report_text"].rstrip("\n").split("\n"))
        L.append("")
    s = report["checks"]["skillspector"]
    if s.get("raw_report") is not None and s.get("status") in (*_SKILLSPECTOR_FINISHED, "incomplete"):
        ra = s.get("risk_assessment") or {}
        comp = s.get("analysis_completeness") or {}
        L.append(f"SkillSpector result (its own view, shown as reported; raw JSON kept in the report): "
                 f"recommendation={ra.get('recommendation')} score={ra.get('score')} "
                 f"completeness={comp.get('status') if isinstance(comp, dict) else comp} "
                 f"issues={len(s.get('findings') or [])}")
    references = s.get("reference_caveats") or []
    if references:
        L.append(f"SkillSpector reference caveats: {len(references)} reported missing "
                 "from the copied snapshot; the referenced material was not reviewed.")
        for entry in references[:20]:
            L.append(f"  {entry.get('path')}:{entry.get('start_line')} "
                     f"{_clip(str(entry.get('message') or 'missing reference'), 240)}")
        if len(references) > 20:
            L.append(f"  ... and {len(references) - 20} more (see the JSON report).")
    if s.get("findings"):
        L.append("SkillSpector findings (adapter view):")
        for f in s["findings"]:
            L.append(f"  {str(f.get('severity')).upper():8} {f.get('rule')}  {f.get('file')}:{f.get('line')}  "
                     f"{_clip(str(f.get('message')), 100)}")
        L.append("")
    dep = report.get("dependency_coverage") or {}
    if dep.get("manifests"):
        L.append(f"Dependency vulnerability check: {dep['status']}  source={dep['source']}")
        L.append("  files: " + ", ".join(f"{m['path']} ({m['ecosystem']})" for m in dep["manifests"]))
        for n in dep.get("notes") or []:
            L.append(f"  {n}")
        L.append(f"  Hermes Skills Guard: {dep['hermes_skills_guard']}. {dep['statement']}")
        L.append("")
    L.append("UVP observations (separate from both scanners):")
    if not report["uvp_observations"]:
        L.append("  none")
    for o in report["uvp_observations"]:
        L.append(f"  {o['severity'].upper():6} {o['kind']}  {o['file']}:{o['line']}  [{o['context']}]")
        L.append(f"         evidence: {o['evidence']}")
        L.append(f"         {o['note']}")
    L.append("")
    if report["hermes_alongside_uvp"]:
        L.append("Hermes findings with UVP context on the same line (Hermes text unchanged):")
        for p in report["hermes_alongside_uvp"]:
            f = p["hermes_finding"]
            L.append(f"  Hermes {f['severity'].upper()} {f['pattern_id']} {f['file']}:{f['line']}")
            for o in p["uvp_observations"]:
                L.append(f"     UVP {o['severity']} {o['kind']} [{o['context']}]")
        L.append("")
    L.append("External destinations (reference found in files; none contacted or observed):")
    if not report["external_destinations"]:
        L.append("  none found")
    for d in report["external_destinations"]:
        refs = ", ".join(f"{r['file']}:{r['line']} ({r['context']})" for r in d["references"][:5])
        L.append(f"  {d['host']}: {refs}")
    L.append("")
    L.append("Not done by Essential: install, run skill code, fetch URLs, call a model, change Hermes state.")
    # Each entry of L is one line of the report. Untrusted values (file names, scanner text) inside an entry are
    # escaped, so they cannot start a new line or control the terminal. The JSON report keeps the exact values.
    return "\n".join(_terminal_safe(line) for line in L) + "\n"


# All C0/C1 control characters (newline, carriage return and tab included), DEL, line and paragraph separators,
# and bidirectional-override characters can start a line, move the cursor, clear lines or reorder text in a
# terminal. Inside a report line they are shown escaped instead.
_UNSAFE_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_NAMED_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _terminal_safe(text: str) -> str:
    def esc(m):
        ch = m.group()
        if ch in _NAMED_ESCAPES:
            return _NAMED_ESCAPES[ch]
        return f"\\x{ord(ch):02x}" if ord(ch) < 0x100 else f"\\u{ord(ch):04x}"
    return _UNSAFE_CHARS.sub(esc, text)


# ---------------------------------------------------------------------------------------------
# CLI.
# ---------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="uvp_essential",
                                description="Read-only pre-install review of a local Skill folder. Installs nothing.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review", help="Review one local skill folder", epilog=EXIT_CODES_HELP)
    r.add_argument("skill_dir", type=Path)
    r.add_argument("--hermes-root", type=Path, default=None,
                   help="A separate, trusted Hermes source checkout holding tools/skills_guard.py (default: "
                        "$HERMES_AGENT_ROOT). Refused if it is the skill folder or inside it.")
    r.add_argument("--hermes-python", default=None,
                   help="Absolute path of the interpreter for the Hermes scanner (default: the one running "
                        "Essential). Refused if it is inside the skill folder, also through a link or junction. "
                        "Essential checks where it is, not what it is: you must trust it.")
    sg = r.add_mutually_exclusive_group()
    sg.add_argument("--skillspector", default=None,
                    help="Absolute path of a SkillSpector executable you trust. Essential never searches PATH or "
                         "the current folder; without this option the check does not run. Refused if it is "
                         "inside the skill folder, also through a link or junction.")
    sg.add_argument("--no-skillspector", action="store_true", help="Do not run SkillSpector (reported as not run)")
    r.add_argument("--timeout", type=float, default=DEFAULT_SCANNER_TIMEOUT, help="Per-scanner time limit, seconds")
    r.add_argument("--egress-probe", type=Path, default=None,
                   help="JSON from an egress probe you ran ({'interfaces': [...], 'attempts': {name: 'failed: ...'}}). "
                        "Reported as an operator-supplied, unverified claim; it never turns off the network warning.")
    r.add_argument("--egress", default=None,
                   help="Operator-declared network configuration, recorded as unverified text")
    r.add_argument("--json", type=Path, default=None, help="Also write the JSON report here")
    r.add_argument("--format", choices=("text", "json"), default="text")
    sn = sub.add_parser("snapshot", help="Write the bounded snapshot of a skill folder to an empty directory "
                                         "(so other tools can read the same bytes); scans nothing")
    sn.add_argument("skill_dir", type=Path)
    sn.add_argument("dest", type=Path)
    args = p.parse_args(argv)
    if args.cmd == "snapshot":
        src = args.skill_dir
        if _path_is_link(src) or not src.is_dir():
            print(json.dumps({"ok": False, "error": f"Not a local skill folder (or it is a link or junction): {src}"}))
            return 2
        if args.dest.exists() and (args.dest.is_symlink() or not args.dest.is_dir() or any(args.dest.iterdir())):
            print(json.dumps({"ok": False, "error": "Destination must be a new or empty directory"}))
            return 2
        args.dest.mkdir(parents=True, exist_ok=True)
        snap = take_snapshot(Path(os.path.abspath(src)), args.dest)
        print(json.dumps({"ok": True, "snapshot_digest": snap.digest, "complete": not snap.not_covered,
                          "files": [asdict(e) for e in snap.entries]}, indent=2))
        return 0 if not snap.not_covered else 3
    try:
        report = review_skill(args.skill_dir, hermes_root=args.hermes_root,
                              hermes_python=args.hermes_python, skillspector=args.skillspector,
                              run_skillspector_check=not args.no_skillspector, timeout=args.timeout,
                              egress_probe=args.egress_probe, egress_statement=args.egress)
    except EssentialError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    if args.json:
        try:
            args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"ok": False, "error": f"Cannot write --json file {args.json}: {type(exc).__name__}"}))
            return 2
    out = json.dumps(report, indent=2, ensure_ascii=False) if args.format == "json" else render_text(report)
    sys.stdout.buffer.write(out.encode("utf-8"))
    # 0 = review complete (findings may still need review), 3 = review incomplete. Never "safe".
    return 0 if report["review_status"].startswith("COMPLETE") else 3


if __name__ == "__main__":
    raise SystemExit(main())
