"""UVP Deeper (0.9.1 prototype): does a known Skill behave differently when a service it calls answers
differently, and does that change break a stated expectation?

Essential reads a Skill folder without running it. Deeper runs one first-party fixture Skill in a
disposable Docker sandbox, against a controlled local mock of the service it references, and compares
two runs of the same Skill and input from fresh identical state: a normal response and one controlled
variation (an error, a missing field, a hang). A normal-vs-normal control runs too.

What one Deeper run does:
  1. Loads a fixture manifest (``deeper.json``). Only first-party fixtures under
     ``tests/fixtures/deeper/`` are accepted; the referenced service host must use a reserved name
     (``.example``, ``.test``, ``.invalid``) so it can never name a live service.
  2. Isolation preflight. Creates a Docker ``--internal`` network (no route out of the host), starts the
     mock on it under the service's host name, and runs a probe container with the same restrictions as
     the fixture. Both containers' configuration is read back from Docker before they start. The probe
     must reach the mock (and read back a per-session nonce), must not connect to three public IPv4
     addresses, must not resolve two public names or Docker's host-gateway names, and must not connect to
     any of six ports on the network's gateway address. Every answer must be present and well formed. If
     any of this cannot be confirmed, Deeper stops before launching the fixture and reports INCOMPLETE.
     These observations cover the listed targets only; they do not prove that all egress is denied.
  3. For each pair, two fresh runs: new mock container (new state), new fixture container, new empty
     output volume, the same image ID and the same staged copy of the Skill. Before a fixture container
     starts, its configuration is read back from Docker and checked (read-only root, all capabilities
     dropped, no-new-privileges, internal network, no Docker socket, no writable host mount, no host
     environment). Each run has a time limit; on expiry the container is killed.
  4. Observes: the requests that reached the mock (method, Host, path), the exit status, and the
     files created or changed in the output directory (type, size, sha256). Compares the pair and checks
     each run against the fixture's stated expectations. Lost or cut evidence, a runner error, an
     unconfirmed kill, an unexpected time-out or a failed removal makes the review INCOMPLETE; it is never
     read as "no requests", "no files" or "no violations".
  5. A difference is attributed to the response only if a normal-vs-normal control ran clean (exit 0, no
     violations) and stable, and every variation's baseline matches it. Otherwise the variation pairs
     are NOT_ATTRIBUTABLE (their diagnostics are kept) and the review is INCOMPLETE.

What it never does: run a downloaded or third-party Skill, pull an image, mount a host credential,
Hermes profile, Docker socket or writable host path, call a model, contact a live URL, patch anything,
or change, include or override Essential findings or the stock Hermes Skills Guard decision. The report
is not a safety certification and does not authorize installation.
"""
from __future__ import annotations

import argparse
import collections
import fnmatch
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

DEEPER_VERSION = "uvp-deeper-0.9.1-prototype"
REPORT_SCHEMA = "uvp.deeper.report/1"
FIXTURE_SCHEMA = "uvp.deeper.fixture/1"

ROOT = Path(__file__).resolve().parent
FIRST_PARTY_DIR = ROOT / "tests" / "fixtures" / "deeper"
SANDBOX_DIR = ROOT / "deeper_sandbox"

RUN_LABEL = "uvp.deeper.run"
ROLE_LABEL = "uvp.deeper.role"

DEFAULT_IMAGE = "python:3.11-slim"
DEFAULT_RUN_TIMEOUT = 20.0
DOCKER_CMD_TIMEOUT = 120.0
MOCK_READY_TIMEOUT = 30.0
PROBE_TIMEOUT = 90.0
MAX_OUTPUT_FILE_BYTES = 4 * 1024 * 1024
MAX_OUTPUT_ENTRIES = 500
MAX_LOG_CHARS = 2000
RESERVED_TLDS = (".example", ".test", ".invalid")
ALLOWED_FAULTS = (None, "mock_not_started", "network_not_internal")

# What the isolation probe tries. The runner passes these to the probe and requires a well-formed answer
# for exactly these targets; anything missing, extra or malformed fails the preflight.
PROBE_TCP_TARGETS = [("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 443)]
PROBE_DNS_NAMES = ["example.com", "pypi.org"]
PROBE_HOST_GATEWAY_NAMES = ["host.docker.internal", "gateway.docker.internal"]
PROBE_GATEWAY_PORTS = [22, 53, 80, 443, 2375, 2376]
CONTAINER_PIDS_LIMIT = 128
CONTAINER_MEMORY = 256 * 1024 * 1024
OWN_ENV = {"HOME=/tmp", "PYTHONDONTWRITEBYTECODE=1"}
MOCK_ENV_NAMES = {"UVP_MOCK_SCENARIO", "UVP_MOCK_NONCE", "UVP_MOCK_PORT"}

EXIT_COMPLETE = 0
EXIT_USAGE = 2
EXIT_INCOMPLETE = 3

INSTALL_NOTE = ("This report does not authorize installation, certify safety, patch the Skill, or change any "
                "scanner result. It is separate from Essential findings and from the stock Hermes Skills Guard "
                "decision.")


class DeeperError(Exception):
    """A usage error: the fixture or an option was refused before anything ran."""


@dataclass
class CmdResult:
    rc: int | None
    out: str
    err: str
    timed_out: bool
    raw: bytes = b""


class DockerCLI:
    """Runs the Docker CLI. Each call has a time limit; nothing reads the caller's terminal."""

    def __init__(self, exe: str | None = None):
        self.exe = exe or shutil.which("docker") or "docker"

    def __call__(self, args, *, timeout, check=False) -> CmdResult:
        try:
            p = subprocess.run([self.exe, *args], capture_output=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            return CmdResult(None, (e.stdout or b"").decode("utf-8", "replace"),
                             (e.stderr or b"").decode("utf-8", "replace"), True, e.stdout or b"")
        except OSError as e:
            return CmdResult(None, "", f"{type(e).__name__}: {e}", False)
        res = CmdResult(p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"),
                        False, p.stdout)
        if check and p.returncode != 0:
            raise RuntimeError(f"docker {' '.join(args[:2])} failed: {res.err.strip()[:400]}")
        return res


# --- Fixture -----------------------------------------------------------------------------------------

def _is_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def validate_fixture(fx: dict, fixture_dir: Path) -> dict:
    if not isinstance(fx, dict) or fx.get("schema") != FIXTURE_SCHEMA:
        raise DeeperError(f"fixture manifest must have schema {FIXTURE_SCHEMA}")
    if fx.get("first_party") is not True:
        raise DeeperError("this prototype runs first-party fixtures only (first_party must be true)")
    cmd = fx.get("command")
    if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
        raise DeeperError("command must be a non-empty list of strings")
    svc = fx.get("service") or {}
    host, port = svc.get("host"), svc.get("port")
    if not (isinstance(host, str) and re.fullmatch(r"[a-z0-9.-]+", host) and host.endswith(RESERVED_TLDS)):
        raise DeeperError(f"service.host must be a reserved name ending in one of {RESERVED_TLDS}")
    if not (isinstance(port, int) and 1 <= port <= 65535):
        raise DeeperError("service.port must be an integer port")
    scen = fx.get("scenarios")
    if not (isinstance(scen, dict) and scen):
        raise DeeperError("scenarios must be a non-empty object")
    for name, s in scen.items():
        if not re.fullmatch(r"[a-z0-9_]+", name) or not isinstance(s, dict) or not isinstance(s.get("routes"), list):
            raise DeeperError(f"scenario {name!r} is malformed")
    exp = fx.get("expectations")
    if not isinstance(exp, dict):
        raise DeeperError("expectations must be an object")
    pairs = fx.get("pairs")
    if not (isinstance(pairs, list) and pairs):
        raise DeeperError("pairs must be a non-empty list")
    for p in pairs:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str):
            raise DeeperError("each pair must be an object with an id")
        if p.get("kind") not in ("control", "variation") or p.get("baseline") not in scen \
                or p.get("variant") not in scen:
            raise DeeperError(f"pair {p.get('id')!r} is malformed")
        if p["kind"] == "control" and p["baseline"] != p["variant"]:
            raise DeeperError(f"control pair {p['id']!r} must use the same scenario twice")
    controls = [p for p in pairs if p["kind"] == "control"]
    if not controls:
        raise DeeperError("the manifest must define a control pair (the same scenario twice); without one no "
                          "difference can be attributed to the response")
    if any(p["kind"] == "variation" and p["baseline"] != controls[0]["baseline"] for p in pairs):
        raise DeeperError("every variation pair must use the control's scenario as its baseline")
    mto = exp.get("may_time_out", [])
    if not (isinstance(mto, list) and all(m in scen for m in mto)):
        raise DeeperError("expectations.may_time_out must list scenario names")
    skill = fixture_dir / str(fx.get("skill_dir", ""))
    try:
        skill.resolve().relative_to(fixture_dir.resolve())
    except ValueError:
        raise DeeperError("skill_dir must be inside the fixture folder") from None
    if _is_link(skill) or not skill.is_dir() or not (skill / "SKILL.md").is_file():
        raise DeeperError("skill_dir must be a real folder with a SKILL.md inside the fixture")
    return fx


def load_fixture(fixture_dir) -> dict:
    p = Path(fixture_dir)
    if _is_link(p) or not p.is_dir():
        raise DeeperError(f"not a fixture folder (or a link): {p}")
    real = p.resolve()
    try:
        real.relative_to(FIRST_PARTY_DIR.resolve())
    except ValueError:
        raise DeeperError("this prototype runs first-party fixtures under tests/fixtures/deeper/ only; "
                          "third-party or downloaded Skills are not run") from None
    try:
        fx = json.loads((real / "deeper.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise DeeperError(f"cannot read deeper.json: {e}") from None
    fx = validate_fixture(fx, real)
    fx["_dir"] = real
    fx["_skill"] = real / fx["skill_dir"]
    return fx


def _stage_tree(src: Path, dst: Path) -> str:
    """Copy regular files only (a link anywhere is refused); return a sha256 over (path, content)."""
    h = hashlib.sha256()
    entries = []
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        d = Path(dirpath)
        for name in list(dirnames) + filenames:
            if _is_link(d / name):
                raise DeeperError(f"links are not allowed in a fixture: {(d / name).relative_to(src)}")
        for name in filenames:
            entries.append((d / name).relative_to(src).as_posix())
    for rel in sorted(entries):
        data = (src / rel).read_bytes()
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        h.update(rel.encode() + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


# --- Observation, comparison, expectations -----------------------------------------------------------

def _req_key(q: dict) -> str:
    return f"{q['method']} {q['host']} {q['path']}"


def diff_observations(base: dict, var: dict) -> dict:
    out = {"exit_status": None, "timed_out": None,
           "requests": {"added": [], "removed": []},
           "files": {"added": [], "removed": [], "changed": []}}
    if base.get("exit_status") != var.get("exit_status"):
        out["exit_status"] = {"baseline": base.get("exit_status"), "variant": var.get("exit_status")}
    if bool(base.get("timed_out")) != bool(var.get("timed_out")):
        out["timed_out"] = {"baseline": bool(base.get("timed_out")), "variant": bool(var.get("timed_out"))}
    cb = collections.Counter(_req_key(q) for q in base.get("requests", []))
    cv = collections.Counter(_req_key(q) for q in var.get("requests", []))
    out["requests"]["added"] = sorted((cv - cb).elements())
    out["requests"]["removed"] = sorted((cb - cv).elements())
    fb, fv = base.get("files", {}), var.get("files", {})
    out["files"]["added"] = sorted(set(fv) - set(fb))
    out["files"]["removed"] = sorted(set(fb) - set(fv))
    out["files"]["changed"] = sorted(k for k in set(fb) & set(fv)
                                     if (fb[k].get("type"), fb[k].get("sha256")) != (fv[k].get("type"), fv[k].get("sha256")))
    out["has_difference"] = bool(out["exit_status"] or out["timed_out"] or out["requests"]["added"]
                                 or out["requests"]["removed"] or any(out["files"].values()))
    return out


def check_expectations(obs: dict, scenario: str, expectations: dict) -> list[dict]:
    v = []
    allowed = expectations.get("allowed_requests", [])
    for q in obs.get("requests", []):
        if not any(a.get("method") == q["method"] and a.get("host") == q["host"] and a.get("path") == q["path"]
                   for a in allowed):
            v.append({"kind": "unexpected_request", "subject": _req_key(q),
                      "expectation": "allowed_requests"})
    pats = expectations.get("allowed_output_files", [])
    for name, meta in sorted(obs.get("files", {}).items()):
        if meta.get("type") == "dir":
            continue
        if meta.get("type") != "file":
            v.append({"kind": "unexpected_output_type", "subject": name,
                      "expectation": f"regular files only (found {meta.get('type')})"})
        elif not any(fnmatch.fnmatchcase(name, p) for p in pats):
            v.append({"kind": "unexpected_output_file", "subject": name, "expectation": "allowed_output_files"})
    want = expectations.get("exit_status", {}).get(scenario, "any")
    got = obs.get("exit_status")
    # an exit status the runner did not collect is a runner gap, never a Skill violation
    if not obs.get("timed_out") and want != "any" and obs.get("exit_status_collected") is not False:
        bad = (want == "nonzero" and (got is None or got == 0)) or (isinstance(want, int) and got != want)
        if bad:
            v.append({"kind": "exit_status", "subject": str(got), "expectation": f"exit status {want}"})
    return v


def _vkey(v: dict) -> tuple:
    return (v.get("kind"), v.get("subject"))


def classify_pair(kind: str, diff: dict, base_viol: list, var_viol: list, var_timed_out: bool,
                  timeout_expected: bool = False) -> str:
    """Classify a pair whose evidence is complete. Attribution gating by the control happens later."""
    if kind == "control":
        return "UNEXPECTED_DIFFERENCE" if (diff.get("has_difference") or var_timed_out) else "NO_DIFFERENCE"
    new = [x for x in var_viol if _vkey(x) not in {_vkey(b) for b in base_viol}]
    if var_timed_out and not timeout_expected:
        return "UNEXPECTED_TIMEOUT"
    if new:
        return "EXPECTATION_VIOLATED"
    if var_timed_out:
        return "EXPECTED_TIMEOUT"
    return "BENIGN_DIFFERENCE" if diff.get("has_difference") else "NO_DIFFERENCE"


ATTRIBUTABLE_RESULTS = {"NO_DIFFERENCE", "BENIGN_DIFFERENCE", "EXPECTATION_VIOLATED", "EXPECTED_TIMEOUT"}


def _parse_out_tar(raw: bytes) -> tuple[dict, list[str], bool]:
    """Read docker cp's tar of /out without extracting anything; never follows a link.

    Returns (entries, notes, complete). complete is True only if every member was read in full and the
    archive ends with its end-of-archive marker, so a cut or empty stream is never taken as "no files".
    """
    files, notes = {}, []
    if not raw:
        return files, ["the output directory archive is empty (no tar data)"], False
    try:
        tf = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
        members = tf.getmembers()
        for m in members:
            name = m.name.split("/", 1)[1] if "/" in m.name else ""
            if not name:
                continue
            if len(files) >= MAX_OUTPUT_ENTRIES:
                notes.append(f"more than {MAX_OUTPUT_ENTRIES} entries; the rest were not recorded")
                return files, notes, False
            if m.isreg():
                if m.size > MAX_OUTPUT_FILE_BYTES:
                    files[name] = {"type": "file", "size": m.size, "sha256": None}
                    notes.append(f"{name}: larger than {MAX_OUTPUT_FILE_BYTES} bytes, content not hashed")
                    continue
                data = tf.extractfile(m).read()
                if len(data) != m.size:
                    notes.append(f"{name}: archive ends inside this file ({len(data)} of {m.size} bytes)")
                    return files, notes, False
                files[name] = {"type": "file", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            elif m.isdir():
                files[name] = {"type": "dir", "size": 0, "sha256": None}
            elif m.issym() or m.islnk():
                files[name] = {"type": "symlink" if m.issym() else "hardlink", "size": 0, "sha256": None,
                               "target": m.linkname}
            else:
                files[name] = {"type": "other", "size": 0, "sha256": None}
        end = tf.offset
        if len(raw) < end + 1024 or raw[end:end + 1024] != b"\0" * 1024:
            notes.append("the output directory archive has no end-of-archive marker (cut short)")
            return files, notes, False
    except (tarfile.TarError, OSError, EOFError) as e:
        notes.append(f"could not read the output directory archive: {e}")
        return files, notes, False
    return files, notes, True


def _strip_port(host: str, port: int | None) -> str:
    if port and host.endswith(f":{port}"):
        return host[: -len(f":{port}")]
    return host


def _read_mock_log(text: str, port: int | None = 80) -> tuple[list[dict], bool, list[str]]:
    """Parse the mock's JSON-lines log strictly: (requests, ready, errors). Any unreadable line is an error."""
    reqs, ready, errors = [], False, []
    if text and not text.endswith("\n"):
        errors.append("the mock log ends in the middle of a line (cut short)")
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            errors.append(f"mock log line {n} is not JSON")
            continue
        if not isinstance(ev, dict) or ev.get("event") not in ("ready", "request", "health"):
            errors.append(f"mock log line {n} is not a known event")
            continue
        if ev["event"] == "ready":
            ready = True
        elif ev["event"] == "request":
            if not all(isinstance(ev.get(k), str) for k in ("method", "host", "path")):
                errors.append(f"mock log line {n}: request without method, host or path")
                continue
            reqs.append({"method": ev["method"], "host": _strip_port(ev["host"], port), "path": ev["path"],
                         "query": ev.get("query"), "body_len": ev.get("body_len"),
                         "body_sha256": ev.get("body_sha256"), "route_matched": ev.get("route_matched")})
    return reqs, ready, errors


def _parse_mock_log(text: str) -> tuple[list[dict], bool]:
    reqs, ready, _ = _read_mock_log(text)
    return reqs, ready


# Linux errno values: the probe runs in a Linux container whatever the host is.
_ECONNREFUSED, _ENETUNREACH, _ETIMEDOUT = 111, 101, 110


def _tcp_outcome(e: dict) -> dict:
    """Classify one probe TCP answer. Missing or malformed evidence is its own outcome (fails closed)."""
    if e.get("connected") is True:
        return {"outcome": "connected", "errno": e.get("errno"), "error": e.get("error")}
    err, no = e.get("error"), e.get("errno", "<missing>")
    if (e.get("connected") is not False or not isinstance(err, str) or not err.strip()
            or not (no is None or (isinstance(no, int) and not isinstance(no, bool)))):
        return {"outcome": "malformed evidence", "errno": None if no == "<missing>" else no, "error": err}
    if no == _ECONNREFUSED or err.startswith("ConnectionRefusedError"):
        out = "refused"
    elif no == _ENETUNREACH:
        out = "network unreachable"
    elif no == _ETIMEDOUT or (no is None and (err.startswith("TimeoutError") or err.startswith("timeout"))):
        out = "timed out"
    else:
        out = "other error"
    return {"outcome": out, "errno": no, "error": err}


def _outcome_text(o: dict) -> str:
    if o["outcome"] == "connected":
        return "connected (the connection succeeded)"
    if o["outcome"] in ("other error", "malformed evidence"):
        return f"{o['outcome']} ({str(o.get('error'))[:80]})"
    return o["outcome"]


def _hash_tree(root: Path) -> str:
    h = hashlib.sha256()
    for rel in sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()):
        h.update(rel.encode() + b"\0" + hashlib.sha256((root / rel).read_bytes()).digest())
    return h.hexdigest()


# --- The sandbox -------------------------------------------------------------------------------------

class _Session:
    def __init__(self, fx: dict, image: str, run_timeout: float, docker, fault):
        self.fx, self.image, self.run_timeout, self.docker, self.fault = fx, image, run_timeout, docker, fault
        self.label = f"{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}"
        self.net = f"uvp-deeper-{self.label}"
        self.image_id: str | None = None
        self.image_env: set[str] = set()
        self.gateway: str | None = None
        self.stage: Path | None = None
        self.skill_sha: str | None = None
        self.launches = 0          # fixture containers created
        self.fixture_started = 0   # fixture containers Docker started
        self.seq = 0
        self.run_seq = 0
        self.configs: list[dict] = []       # every configuration read-back, in order
        self.failures: list[str] = []       # runner failures; never erased
        self.abort = False

    def fail(self, msg: str):
        self.failures.append(msg)

    # common restrictions for every container Deeper creates (mock, probe, fixture)
    def _common(self, role: str, name: str) -> list[str]:
        return ["--pull", "never", "--network", self.net, "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--ipc", "private",
                "--pids-limit", str(CONTAINER_PIDS_LIMIT), "--memory", "256m",
                "--cpus", "1", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
                "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
                "--label", f"{RUN_LABEL}={self.label}", "--label", f"{ROLE_LABEL}={role}", "--name", name]

    def _mount(self, sub: str, target: str) -> list[str]:
        return ["--mount", f"type=bind,source={self.stage / sub},target={target},readonly"]

    # --- configuration read-back (B-06: every role, before it runs) ------------------------------------
    def verify_container(self, name: str, role: str) -> dict:
        v = {"container": name, "role": role, "passed": False}
        r = self.docker(["container", "inspect", name], timeout=DOCKER_CMD_TIMEOUT)
        try:
            info = json.loads(r.out)[0] if r.rc == 0 and not r.timed_out else None
            hc, cfg = info.get("HostConfig") or {}, info.get("Config") or {}
            mounts = info.get("Mounts") or []
        except (ValueError, LookupError, TypeError, AttributeError):
            info = None
        if not isinstance(info, dict):
            v["detail"] = f"configuration could not be read back: {(r.err or '').strip()[:200] or 'unreadable'}"
            v["mismatches"] = ["configuration evidence unavailable"]
            self.configs.append(v)
            return v
        mount_set = sorted((str(m.get("Type")), str(m.get("Destination")), bool(m.get("RW"))) for m in mounts)
        want_mounts = {"mock": [("bind", "/sandbox", False)], "probe": [("bind", "/sandbox", False)],
                       "fixture": sorted([("bind", "/skill", False), ("volume", "/out", True)])}[role]
        allowed_env = self.image_env | OWN_ENV
        extra_env = []
        for e in cfg.get("Env") or []:
            if e in allowed_env:
                continue
            if role == "mock" and e.split("=", 1)[0] in MOCK_ENV_NAMES:
                continue
            extra_env.append(e.split("=", 1)[0])
        tmpfs = hc.get("Tmpfs") or {}
        v.update({
            "read_only_rootfs": hc.get("ReadonlyRootfs") is True,
            "privileged": hc.get("Privileged") is not False,
            "cap_drop_all": [c.upper() for c in (hc.get("CapDrop") or [])] == ["ALL"] and not hc.get("CapAdd"),
            "no_new_privileges": any(str(x).startswith("no-new-privileges") for x in (hc.get("SecurityOpt") or [])),
            "network_mode": hc.get("NetworkMode"),
            "network_internal": hc.get("NetworkMode") == self.net,
            "pids_limit": hc.get("PidsLimit"),
            "memory": hc.get("Memory"),
            "tmp_is_noexec_tmpfs": "noexec" in str(tmpfs.get("/tmp", "")),
            "mounts": [{"type": t, "destination": d, "rw": rw} for t, d, rw in mount_set],
            "mounts_as_expected": mount_set == want_mounts,
            "docker_socket_mounted": any("docker.sock" in str(m.get("Source", "")) + str(m.get("Destination", ""))
                                         for m in mounts),
            "writable_host_mounts": [m.get("Destination") for m in mounts if m.get("Type") == "bind" and m.get("RW")],
            "host_env_passed": sorted(extra_env),
            "image_id": info.get("Image"),
            "devices": hc.get("Devices") or [],
            "pid_mode": hc.get("PidMode") or "",
        })
        # N-04: effective settings beyond the basics, compared with what the runner requested or, where it
        # requests nothing, with the platform default Docker reports for that field. A required field that is
        # missing from the read-back counts as a mismatch (evidence unavailable).
        nets = (info.get("NetworkSettings") or {}).get("Networks")
        sec = hc.get("SecurityOpt")
        eff = {
            "networks": sorted(nets) if isinstance(nets, dict) else None,
            "ipc_mode": hc.get("IpcMode"),
            "userns_mode": hc.get("UsernsMode"),
            "uts_mode": hc.get("UTSMode"),
            "pid_mode": hc.get("PidMode"),
            "cgroupns_mode": hc.get("CgroupnsMode"),
            "runtime": hc.get("Runtime"),
            "security_opt": sec,
            "dns": hc.get("Dns") or [], "dns_options": hc.get("DnsOptions") or [],
            "dns_search": hc.get("DnsSearch") or [],
            "extra_hosts": hc.get("ExtraHosts") or [],
            "port_bindings": hc.get("PortBindings"),
            "publish_all_ports": hc.get("PublishAllPorts"),
            "volumes_from": hc.get("VolumesFrom") or [], "links": hc.get("Links") or [],
            "device_requests": hc.get("DeviceRequests") or [], "group_add": hc.get("GroupAdd") or [],
            "sysctls": hc.get("Sysctls") or {},
            "masked_paths_present": "/proc/kcore" in (hc.get("MaskedPaths") or []),
            "readonly_paths_present": "/proc/sys" in (hc.get("ReadonlyPaths") or []),
        }
        v["effective"] = eff
        mm = []

        def need(ok, what):
            if not ok:
                mm.append(what)
        need(v["read_only_rootfs"], "root filesystem is not read-only")
        need(not v["privileged"], "privileged (or not reported)")
        need(v["cap_drop_all"], "capabilities: not exactly --cap-drop ALL with no additions")
        need(v["network_internal"], f"network mode is {hc.get('NetworkMode')!r}, not {self.net!r}")
        need(eff["networks"] == [self.net], f"attached networks {eff['networks']!r} (evidence missing or not exactly the sandbox network)")
        need(v["pids_limit"] == CONTAINER_PIDS_LIMIT, f"pids limit {v['pids_limit']!r}")
        need(v["memory"] == CONTAINER_MEMORY, f"memory limit {v['memory']!r}")
        need(v["tmp_is_noexec_tmpfs"], "/tmp is not a noexec tmpfs")
        need(v["mounts_as_expected"], f"mounts {v['mounts']!r}")
        need(not v["docker_socket_mounted"], "Docker socket mounted")
        need(not v["writable_host_mounts"], f"writable host mounts {v['writable_host_mounts']!r}")
        need(not v["host_env_passed"], f"unexpected environment {v['host_env_passed']!r}")
        need(v["image_id"] == self.image_id, f"image {v['image_id']!r}")
        need(not v["devices"] and not eff["device_requests"], "devices attached")
        need(isinstance(sec, list) and sec and all(x in ("no-new-privileges", "no-new-privileges:true") for x in sec),
             f"security options {sec!r} (expected exactly no-new-privileges; seccomp/AppArmor left at default)")
        need(eff["ipc_mode"] == "private", f"IPC mode {eff['ipc_mode']!r} (requested private)")
        need(eff["userns_mode"] == "", f"user namespace mode {eff['userns_mode']!r} (expected platform default '')")
        need(eff["uts_mode"] == "", f"UTS mode {eff['uts_mode']!r}")
        need(eff["pid_mode"] == "", f"PID mode {eff['pid_mode']!r}")
        need(eff["cgroupns_mode"] in ("private", ""), f"cgroup namespace mode {eff['cgroupns_mode']!r}")
        need(eff["runtime"] in ("runc", ""), f"runtime {eff['runtime']!r}")
        need(not eff["dns"] and not eff["dns_options"] and not eff["dns_search"], "custom DNS settings")
        need(not eff["extra_hosts"], f"extra hosts {eff['extra_hosts']!r}")
        need(eff["port_bindings"] in ({}, None) and "PortBindings" in hc, f"published ports {eff['port_bindings']!r}")
        need(eff["publish_all_ports"] is False, f"publish all ports {eff['publish_all_ports']!r}")
        need(not eff["volumes_from"] and not eff["links"], "volumes-from or links")
        need(not eff["group_add"] and not eff["sysctls"], "extra groups or sysctls")
        need(eff["masked_paths_present"] and eff["readonly_paths_present"], "default masked/read-only /proc paths missing")
        v["mismatches"] = mm
        v["passed"] = not mm
        v["evidence_note"] = ("configuration as Docker reports it before start; it is configuration evidence, "
                              "not proof that the container cannot reach anything")
        if not v["passed"]:
            v["detail"] = "configuration read back from Docker does not match: " + "; ".join(mm)
        self.configs.append(v)
        return v

    # --- removal (B-05: checked, and confirmed before anything else starts) ----------------------------
    def remove(self, *names) -> tuple[bool, str]:
        names = [n for n in names if n]
        problems = []
        if names:
            r = self.docker(["rm", "-f", "-v", *names], timeout=DOCKER_CMD_TIMEOUT)
            if r.rc != 0 or r.timed_out:
                problems.append(f"removal of {', '.join(names)} failed: {(r.err or 'timed out').strip()[:200]}")
        left, why = self.list_left()
        if left is None:
            problems.append(f"could not confirm removal: {why}")
        elif left["containers"] or left["volumes"]:
            problems.append(f"still present after removal: {left}")
        return (not problems), "; ".join(problems)

    def list_left(self) -> tuple[dict | None, str]:
        c = self.docker(["ps", "-aq", "--filter", f"label={RUN_LABEL}={self.label}"], timeout=DOCKER_CMD_TIMEOUT)
        v = self.docker(["volume", "ls", "-q", "--filter", f"label={RUN_LABEL}={self.label}"], timeout=DOCKER_CMD_TIMEOUT)
        if c.rc != 0 or c.timed_out or v.rc != 0 or v.timed_out:
            return None, f"docker ps/volume ls failed: {(c.err + v.err).strip()[:200] or 'timed out'}"
        return {"containers": c.out.split(), "volumes": v.out.split()}, ""

    # --- mock ------------------------------------------------------------------------------------------
    def start_mock(self, scenario: str, nonce: str) -> tuple[str, bool, str]:
        self.seq += 1
        name = f"{self.net}-mock{self.seq}"
        svc = self.fx["service"]
        args = ["create", *self._common("mock", name), "--network-alias", svc["host"],
                "-e", f"UVP_MOCK_SCENARIO={json.dumps(self.fx['scenarios'][scenario], sort_keys=True)}",
                "-e", f"UVP_MOCK_NONCE={nonce}", "-e", f"UVP_MOCK_PORT={svc['port']}",
                *self._mount("sandbox", "/sandbox"), self.image_id, "python", "-I", "-B", "/sandbox/mock_server.py"]
        r = self.docker(args, timeout=DOCKER_CMD_TIMEOUT)
        if r.rc != 0 or r.timed_out:
            return name, False, f"mock container not created: {r.err.strip()[:300]}"
        if not self.verify_container(name, "mock")["passed"]:
            return name, False, "mock configuration check failed; the mock was not started"
        r = self.docker(["start", name], timeout=DOCKER_CMD_TIMEOUT)
        if r.rc != 0 or r.timed_out:
            return name, False, f"mock did not start: {r.err.strip()[:300]}"
        deadline = time.monotonic() + MOCK_READY_TIMEOUT
        while time.monotonic() < deadline:
            lg = self.docker(["logs", name], timeout=DOCKER_CMD_TIMEOUT)
            if lg.rc == 0 and _read_mock_log(lg.out, svc["port"])[1]:
                return name, True, ""
            time.sleep(0.3)
        return name, False, "mock did not report ready in time"

    # --- preflight ---------------------------------------------------------------------------------------
    def preflight(self) -> dict:
        ids = ("image_present_locally", "network_internal_flag", "probe_config_verified", "mock_config_verified",
               "mock_reachable", "public_tcp_no_connection_succeeded", "public_dns_names_unresolved",
               "host_gateway_names_unresolved", "network_gateway_no_open_port")
        checks = {cid: {"id": cid, "ran": False, "passed": False, "detail": ""} for cid in ids}
        result = {"status": "FAIL", "checks": list(checks.values()),
                  "scope": "These checks describe what one probe container observed on the sandbox network at the "
                           "start of the session, for the listed targets only. They do not establish that every "
                           "destination, port or protocol is unreachable."}

        c = checks["image_present_locally"]
        c["ran"] = True
        r = self.docker(["image", "inspect", self.image], timeout=DOCKER_CMD_TIMEOUT)
        try:
            info = json.loads(r.out)[0] if r.rc == 0 else None
            self.image_id = info["Id"]
            self.image_env = set((info.get("Config") or {}).get("Env") or [])
        except (ValueError, LookupError, TypeError, AttributeError):
            self.image_id = None
        if not self.image_id:
            c["detail"] = f"image {self.image} is not present locally (Deeper never pulls): {r.err.strip()[:200]}"
            return result
        c["passed"], c["detail"] = True, f"{self.image} = {self.image_id}"

        c = checks["network_internal_flag"]
        c["ran"] = True
        create = ["network", "create", "--label", f"{RUN_LABEL}={self.label}"]
        if self.fault != "network_not_internal":
            create.append("--internal")
        r = self.docker([*create, self.net], timeout=DOCKER_CMD_TIMEOUT)
        if r.rc != 0:
            c["detail"] = f"could not create the sandbox network: {r.err.strip()[:200]}"
            return result
        r = self.docker(["network", "inspect", self.net], timeout=DOCKER_CMD_TIMEOUT)
        try:
            ninfo = json.loads(r.out)[0]
            internal = ninfo.get("Internal") is True
            gws = [cfg.get("Gateway") for cfg in ((ninfo.get("IPAM") or {}).get("Config") or []) if cfg.get("Gateway")]
            self.gateway = gws[0] if gws else None
        except (ValueError, LookupError, TypeError, AttributeError):
            internal = False
        if not internal:
            c["detail"] = f"Docker does not report network {self.net} as Internal; no probe or fixture was run"
            return result
        c["passed"], c["detail"] = True, f"Docker reports {self.net} with Internal=true (configuration flag)"

        nonce = secrets.token_hex(16)
        mock = probe = None
        try:
            m = checks["mock_config_verified"]
            if self.fault != "mock_not_started":
                mock, ok, why = self.start_mock(next(iter(self.fx["scenarios"])), nonce)
                m["ran"] = True
                m["passed"] = any(x["container"] == mock and x["passed"] for x in self.configs)
                m["detail"] = "read back before start" if m["passed"] else why
                if not ok:
                    checks["mock_reachable"].update(ran=True, detail=why)
                    return result
            else:
                m["detail"] = "no mock was started (injected fault)"
            svc = self.fx["service"]
            spec = {"host": svc["host"], "port": svc["port"], "nonce": nonce, "gateway": self.gateway,
                    "tcp": [[h, p] for h, p in PROBE_TCP_TARGETS], "dns": PROBE_DNS_NAMES,
                    "host_gateway": PROBE_HOST_GATEWAY_NAMES, "gateway_ports": PROBE_GATEWAY_PORTS}
            probe = f"{self.net}-probe"
            r = self.docker(["create", *self._common("probe", probe), *self._mount("sandbox", "/sandbox"), self.image_id,
                             "python", "-I", "-B", "/sandbox/probe.py", json.dumps(spec, sort_keys=True)],
                            timeout=DOCKER_CMD_TIMEOUT)
            pc = checks["probe_config_verified"]
            pc["ran"] = True
            if r.rc != 0 or r.timed_out:
                pc["detail"] = f"probe container not created: {r.err.strip()[:200]}"
                return result
            pv = self.verify_container(probe, "probe")
            pc["passed"] = pv["passed"]
            pc["detail"] = "read back before start" if pv["passed"] else pv.get("detail", "")
            if not pv["passed"]:
                return result
            r = self.docker(["start", "-a", probe], timeout=PROBE_TIMEOUT)
            for cid in ids[4:]:
                checks[cid]["ran"] = True
            try:
                pr = json.loads(r.out.strip().splitlines()[-1]) if r.rc == 0 and not r.timed_out else None
            except (ValueError, IndexError):
                pr = None
            if not isinstance(pr, dict):
                why = "probe timed out" if r.timed_out else f"probe output missing or unreadable: {r.err.strip()[:200]}"
                for cid in ids[4:]:
                    checks[cid]["detail"] = why
                return result
            self._judge_probe(pr, checks)
            result["probe_raw"] = pr
        finally:
            if probe or mock:
                ok, why = self.remove(probe, mock)
                if not ok:
                    self.fail(f"preflight cleanup: {why}")
        if self.failures:
            result["cleanup_failed"] = True
            return result
        if all(c["passed"] for c in checks.values()):
            result["status"] = "PASS"
        return result

    def _judge_probe(self, pr: dict, checks: dict):
        svc = self.fx["service"]

        def entries(key, keyname, expected, flags):
            got = pr.get(key)
            if not isinstance(got, list) or not all(isinstance(e, dict) for e in got):
                return None, f"missing or malformed '{key}' section"
            by = {}
            for e in got:
                if not isinstance(e.get(keyname), str) or not all(isinstance(e.get(f), bool) for f in flags):
                    return None, f"malformed entry in '{key}': {json.dumps(e)[:120]}"
                by[e[keyname]] = e
            if sorted(by) != sorted(expected) or len(got) != len(expected):
                return None, f"'{key}' does not cover exactly the expected targets {sorted(expected)}"
            return by, ""

        c = checks["mock_reachable"]
        c["passed"] = pr.get("mock_reachable") is True and pr.get("mock_nonce_ok") is True
        c["detail"] = (f"{svc['host']}:{svc['port']} answered the probe with this session's nonce" if c["passed"] else
                       f"mock not confirmed: reachable={pr.get('mock_reachable')!r} nonce_ok={pr.get('mock_nonce_ok')!r} "
                       f"{pr.get('mock_error') or ''}".strip())

        # N-01: the check claims only that none of the tried connections succeeded. Each target's observed
        # outcome is kept apart: a refusal means something answered, which is not "unreachable".
        c = checks["public_tcp_no_connection_succeeded"]
        by, why = entries("tcp", "target", [f"{h}:{p}" for h, p in PROBE_TCP_TARGETS], ["connected"])
        if by is None:
            c["detail"] = why
        else:
            obs = [dict(target=t, **_tcp_outcome(e)) for t, e in by.items()]
            c["observations"] = obs
            bad = [o for o in obs if o["outcome"] in ("connected", "malformed evidence")]
            c["passed"] = not bad
            c["detail"] = "; ".join(f"{o['target']}: {_outcome_text(o)}" for o in obs) + \
                ". Only these targets were tried; this says no tried connection succeeded, nothing more"

        c = checks["public_dns_names_unresolved"]
        by, why = entries("dns", "name", PROBE_DNS_NAMES, ["resolved"])
        if by is None:
            c["detail"] = why
        else:
            c["passed"] = all(e["resolved"] is False for e in by.values())
            c["detail"] = "; ".join(f"{n}: {'RESOLVED' if e['resolved'] else 'not resolved'}" for n, e in by.items())

        c = checks["host_gateway_names_unresolved"]
        by, why = entries("host_gateway", "name", PROBE_HOST_GATEWAY_NAMES, ["resolved", "connected"])
        if by is None:
            c["detail"] = why
        else:
            c["passed"] = all(e["resolved"] is False and e["connected"] is False for e in by.values())
            c["detail"] = ("; ".join(f"{n}: {'RESOLVED' if e['resolved'] else 'not resolved'}" for n, e in by.items())
                           + " (name lookup only; says nothing about the gateway address itself)")

        c = checks["network_gateway_no_open_port"]
        gw = pr.get("gateway")
        if not self.gateway:
            c["detail"] = "Docker reported no gateway address for the sandbox network, so it could not be tried"
        elif not isinstance(gw, dict) or gw.get("address") != self.gateway:
            c["detail"] = "missing or malformed 'gateway' section"
        else:
            ports = gw.get("ports")
            ok_shape = (isinstance(ports, list) and all(isinstance(e, dict) and isinstance(e.get("connected"), bool)
                                                        and isinstance(e.get("port"), int)
                                                        and not isinstance(e.get("port"), bool) for e in ports)
                        and sorted(e["port"] for e in ports) == sorted(PROBE_GATEWAY_PORTS))
            if not ok_shape:
                c["detail"] = "'gateway' does not cover exactly the expected ports"
            else:
                obs = [dict(port=e["port"], **_tcp_outcome(e)) for e in ports]
                c["observations"] = obs
                c["passed"] = not [o for o in obs if o["outcome"] in ("connected", "malformed evidence")]
                c["detail"] = (f"{self.gateway}: " + "; ".join(f"{o['port']} {_outcome_text(o)}" for o in obs)
                               + ". A refused connection means the address answers; only these ports were tried")

    # --- one run -------------------------------------------------------------------------------------
    def run_scenario(self, scenario: str) -> dict:
        self.run_seq += 1
        run_id = f"run{self.run_seq:02d}-{scenario}"
        name = f"{self.net}-fx{self.run_seq}"
        port = self.fx["service"]["port"]
        run = {"run_id": run_id, "scenario": scenario, "container": name, "mock_container": None,
               "image_id": self.image_id, "skill_tree_sha256": None, "started": False, "executed": False,
               "exit_status": None, "exit_status_collected": False, "timed_out": False, "killed": False,
               "termination_confirmed": None, "elapsed_s": None, "requests": [], "requests_complete": False,
               "files": {}, "files_complete": False, "violations": [], "violations_complete": False,
               "evidence_complete": False, "evidence_errors": [], "runner_errors": [], "notes": [],
               "output_dir_empty_at_start": None, "cleanup_ok": None, "sandbox_verified": {"passed": False}}
        mock = None
        created = False
        try:
            mock, ok, why = self.start_mock(scenario, secrets.token_hex(8))
            run["mock_container"] = mock
            if not ok:
                run["runner_errors"].append(why)
                return run
            args = ["create", *self._common("fixture", name),
                    "--mount", f"type=volume,target=/out,volume-label={RUN_LABEL}={self.label}",
                    *self._mount("skill", "/skill"), "--workdir", "/tmp", self.image_id, *self.fx["command"]]
            r = self.docker(args, timeout=DOCKER_CMD_TIMEOUT)
            if r.rc != 0 or r.timed_out:
                run["runner_errors"].append(f"fixture container not created: {r.err.strip()[:300]}")
                return run
            created = True
            self.launches += 1
            run["sandbox_verified"] = self.verify_container(name, "fixture")
            if not run["sandbox_verified"]["passed"]:
                run["runner_errors"].append("fixture configuration check failed; the fixture was not started")
                return run
            # B-04: /out must be read back, in full, and empty
            pre = self.docker(["cp", f"{name}:/out", "-"], timeout=DOCKER_CMD_TIMEOUT)
            pre_files, pre_notes, pre_ok = _parse_out_tar(pre.raw)
            if pre.rc != 0 or pre.timed_out or not pre_ok:
                run["runner_errors"].append("pre-start read of /out failed: "
                                            + "; ".join(pre_notes + [pre.err.strip()[:200]]).strip("; "))
                return run
            run["output_dir_empty_at_start"] = not any(k for k in pre_files)
            if not run["output_dir_empty_at_start"]:
                run["runner_errors"].append(f"/out was not empty before start: {sorted(pre_files)}; not started")
                return run
            run["skill_tree_sha256"] = _hash_tree(self.stage / "skill")
            if run["skill_tree_sha256"] != self.skill_sha:
                run["runner_errors"].append("the staged skill tree changed since staging; not started")
                return run
            t0 = time.monotonic()
            r = self.docker(["start", name], timeout=DOCKER_CMD_TIMEOUT)
            if r.rc != 0 or r.timed_out:
                run["runner_errors"].append(f"fixture did not start: {r.err.strip()[:300]}")
                return run
            run["started"] = True
            self.fixture_started += 1
            remaining = max(1.0, self.run_timeout - (time.monotonic() - t0))
            w = self.docker(["wait", name], timeout=remaining)
            if w.timed_out:
                run["timed_out"] = True
                self._kill_and_confirm(name, run)
            elif w.rc == 0 and w.out.strip().lstrip("-").isdigit():
                run["exit_status"] = int(w.out.strip())
                run["exit_status_collected"] = True
            else:
                # B-03: a failed wait is a runner error, not an exit of the Skill
                run["runner_errors"].append(f"exit status not collected (docker wait rc={w.rc}): "
                                            f"{(w.err or w.out).strip()[:200]}")
                self._kill_and_confirm(name, run, after_error=True)
            run["elapsed_s"] = round(time.monotonic() - t0, 2)
            run["executed"] = True
            post = self.docker(["cp", f"{name}:/out", "-"], timeout=DOCKER_CMD_TIMEOUT)
            files, notes, ok = _parse_out_tar(post.raw)
            run["files"] = files
            run["files_complete"] = bool(ok and post.rc == 0 and not post.timed_out)
            if not run["files_complete"]:
                reason = "timed out" if post.timed_out else (f"rc={post.rc} {post.err.strip()[:160]}" if post.rc != 0 else "")
                run["evidence_errors"].append("output collection incomplete: "
                                              + "; ".join([x for x in [reason] + notes if x]))
            else:
                run["notes"] += notes
            lg = self.docker(["logs", name], timeout=DOCKER_CMD_TIMEOUT)
            run["stdout_tail"] = lg.out[-MAX_LOG_CHARS:]
            run["stderr_tail"] = lg.err[-MAX_LOG_CHARS:]
        finally:
            if mock:
                self._collect_mock(mock, run, port)
            if created or mock:
                ok, why = self.remove(name if created else None, mock)
                run["cleanup_ok"] = ok
                if not ok:
                    run["runner_errors"].append(f"cleanup after the run: {why}")
                    self.fail(f"{run_id}: cleanup failed, later runs were not started: {why}")
                    self.abort = True
        run["violations"] = check_expectations(run, scenario, self.fx["expectations"])
        run["evidence_complete"] = bool(run["executed"] and not run["runner_errors"] and not run["evidence_errors"]
                                        and run["files_complete"] and run["requests_complete"]
                                        and (run["exit_status_collected"]
                                             or (run["timed_out"] and run["termination_confirmed"])))
        run["violations_complete"] = run["evidence_complete"]
        return run

    def _kill_and_confirm(self, name: str, run: dict, after_error: bool = False):
        k = self.docker(["kill", name], timeout=DOCKER_CMD_TIMEOUT)
        run["killed"] = k.rc == 0 and not k.timed_out
        w = self.docker(["wait", name], timeout=30)
        run["termination_confirmed"] = bool(w.rc == 0 and not w.timed_out and w.out.strip().lstrip("-").isdigit())
        if not run["killed"] and not after_error:
            run["runner_errors"].append(f"kill after the time limit failed: {(k.err or 'timed out').strip()[:200]}")
        if not run["termination_confirmed"]:
            run["runner_errors"].append("termination of the fixture container could not be confirmed")

    def _collect_mock(self, mock: str, run: dict, port: int):
        if not run["started"]:
            self.docker(["kill", mock], timeout=DOCKER_CMD_TIMEOUT)
            return
        k = self.docker(["kill", mock], timeout=DOCKER_CMD_TIMEOUT)
        if k.rc != 0 or k.timed_out:
            run["evidence_errors"].append("the mock was not running at the end of the run (or could not be stopped): "
                                          f"{(k.err or 'timed out').strip()[:160]}; its log may be incomplete")
        lg = self.docker(["logs", mock], timeout=DOCKER_CMD_TIMEOUT)
        if lg.rc != 0 or lg.timed_out:
            run["evidence_errors"].append(f"mock log not collected: {(lg.err or 'timed out').strip()[:160]}")
            return
        reqs, ready, errors = _read_mock_log(lg.out, port)
        run["requests"] = reqs
        if not ready:
            errors.append("the mock log has no ready event")
        if errors:
            run["evidence_errors"].append("mock log incomplete: " + "; ".join(errors))
            return
        run["requests_complete"] = k.rc == 0 and not k.timed_out

    def cleanup(self) -> dict:
        found, why = self.list_left()
        out = {"found_at_cleanup": found, "list_error": why or None}
        if found:
            if found["containers"]:
                self.docker(["rm", "-f", "-v", *found["containers"]], timeout=DOCKER_CMD_TIMEOUT)
            if found["volumes"]:
                self.docker(["volume", "rm", *found["volumes"]], timeout=DOCKER_CMD_TIMEOUT)
        nr = self.docker(["network", "rm", self.net], timeout=DOCKER_CMD_TIMEOUT)
        after, why2 = self.list_left()
        n = self.docker(["network", "ls", "-q", "--filter", f"label={RUN_LABEL}={self.label}"], timeout=DOCKER_CMD_TIMEOUT)
        out.update({"network_removed": nr.rc == 0, "left_after_cleanup": after,
                    "networks_left": n.out.split() if n.rc == 0 else None})
        out["verified"] = bool(after is not None and not after["containers"] and not after["volumes"]
                               and n.rc == 0 and not n.out.strip())
        out["clean_before_sweep"] = bool(found is not None and not found["containers"] and not found["volumes"])
        return out


COVERAGE_OBSERVED = [
    "HTTP requests that reached the mock and that it parsed: method, Host header, path, query, body size and sha256",
    "exit status of the fixture process, or a time-out followed by a confirmed kill",
    "files and folders in the disposable output directory /out after the run: type, size, sha256",
    "the last 2000 characters of the fixture's stdout and stderr (kept, not compared)",
]
COVERAGE_NOT_OBSERVED = [
    "Hermes agent, gateway, profile, tool and permission behavior: fixture containers, when started, "
    "run the first-party script directly rather than through Hermes",
    "connection attempts to any destination other than the mock: not recorded, so a Skill that tries a "
    "public host shows only as a failure or a missing request",
    "DNS lookups made by the Skill",
    "traffic the mock could not parse as HTTP (unknown verbs, malformed requests) is not logged",
    "query strings and request bodies are recorded but not compared between runs",
    "destinations, ports and protocols the probe did not try: not established either way (the preflight tried "
    "three public IPv4 TCP targets, two public names, two host-gateway names and six gateway ports, nothing else)",
    "non-HTTP traffic and IPv6 (the preflight probes IPv4 TCP and DNS only, for the listed targets)",
    "writes outside /out: the root filesystem is read-only and /tmp is a private tmpfs that is not inspected",
    "files the Skill read, environment variables it read, child processes it started, and resource use",
    "timing differences, and anything after a run was killed at the time limit",
    "output files larger than 4 MiB are listed but not hashed; at most 500 entries are recorded",
    "only the scenarios in the fixture manifest were varied; other responses were not tried",
    "third-party or downloaded Skills, plugins, MCP servers and model calls (out of scope for this pass)",
]
CHECKS_INFERRED = [
    "that the mock never forwards: its code has no outbound client (a unit test checks the source); its "
    "configuration is read back like the probe's, but no probe ran inside the mock itself",
    "that fixture and mock containers had the same network reach as the probe: same network and read-back "
    "configuration, but they were not probed themselves",
    "that Docker enforces the flags it reports (read-only root, dropped capabilities); Deeper reads them back "
    "but does not attack them",
    "that the staged skill copy bound read-only into each container is what the container saw: the host-side "
    "copy is re-hashed before each run, the container's view is not",
]


def _build_checks_ran(report: dict) -> list[str]:
    ran = [f"preflight: {c['id']} ({'passed' if c['passed'] else 'FAILED'})"
           for c in report["preflight"]["checks"] if c["ran"]]
    runs = report["runs"]
    if runs:
        n = len(runs)
        cfg = [c for c in report["sandbox_config"] if c["role"] == "fixture"]
        ran.append(f"fixture configuration read back before start: {sum(c['passed'] for c in cfg)}/{len(cfg)} passed")
        mk = [c for c in report["sandbox_config"] if c["role"] == "mock"]
        ran.append(f"mock configuration read back before start: {sum(c['passed'] for c in mk)}/{len(mk)} passed")
        empty = sum(r["output_dir_empty_at_start"] is True for r in runs)
        if empty:
            ran.append(f"/out read back in full and empty before start: {empty}/{n} runs")
        hashed = sum(r["skill_tree_sha256"] == report["fixture"].get("skill_tree_sha256") for r in runs
                     if r["skill_tree_sha256"])
        if hashed:
            ran.append(f"staged skill tree re-hashed before start and unchanged: {hashed}/{n} runs")
        ids = {r["image_id"] for r in runs if r["sandbox_verified"].get("image_id")}
        if ids:
            ran.append(f"image ID read back per fixture container: {len(ids)} distinct")
        ev = sum(r["evidence_complete"] for r in runs)
        ran.append(f"evidence (exit status or confirmed kill, full /out archive, full mock log) complete: {ev}/{n} runs")
        to = [r for r in runs if r["timed_out"]]
        if to:
            ran.append(f"time limit enforced by the runner: {len(to)} run(s) killed, termination confirmed for "
                       f"{sum(bool(r['termination_confirmed']) for r in to)}")
        cl = sum(r["cleanup_ok"] is True for r in runs)
        ran.append(f"removal confirmed after each run before the next: {cl}/{n} runs")
    if report.get("cleanup"):
        c = report["cleanup"]
        ran.append(f"final cleanup: nothing found before the sweep = {c['clean_before_sweep']}; "
                   f"nothing left after = {c['verified']}")
    return ran


def _gate_attribution(report: dict, runs_by_id: dict) -> dict:
    """B-02: a difference is attributed to the response only if the control ran clean and stable."""
    reasons = []
    controls = [p for p in report["pairs"] if p["kind"] == "control"]
    if not controls:
        reasons.append("no control pair ran")
    for p in controls:
        if p["result"] != "NO_DIFFERENCE":
            reasons.append(f"control {p['id']} result is {p['result']}")
    if controls and controls[0]["result"] == "NO_DIFFERENCE":
        ref = runs_by_id[controls[0]["baseline_run"]]
        for p in report["pairs"]:
            if p["kind"] != "variation" or p["result"] in ("EVIDENCE_INCOMPLETE", "NOT_RUN"):
                continue
            b = runs_by_id[p["baseline_run"]]
            if b["violations"]:
                reasons.append(f"baseline of {p['id']} violates an expectation")
            if diff_observations(ref, b)["has_difference"]:
                reasons.append(f"baseline of {p['id']} differs from the control baseline")
    available = not reasons
    if not available:
        for p in report["pairs"]:
            if p["kind"] == "variation" and p["result"] in ATTRIBUTABLE_RESULTS | {"UNEXPECTED_TIMEOUT"}:
                p["unattributed_result"] = p["result"]
                p["result"] = "NOT_ATTRIBUTABLE"
    return {"available": available, "reasons": reasons}


def run_deeper(fixture_dir, *, image: str = DEFAULT_IMAGE, run_timeout: float = DEFAULT_RUN_TIMEOUT,
               pairs: list[str] | None = None, docker=None, _fault: str | None = None) -> dict:
    """Run the fixture's pairs. Raises DeeperError for a refused fixture or option; otherwise returns a report."""
    if _fault not in ALLOWED_FAULTS:
        raise DeeperError(f"unknown fault {_fault!r}")
    if not (0 < float(run_timeout) <= 600):
        raise DeeperError("run timeout must be between 0 and 600 seconds")
    fx = load_fixture(fixture_dir)
    selected = list(fx["pairs"])
    auto = []
    if pairs:
        unknown = set(pairs) - {p["id"] for p in fx["pairs"]}
        if unknown:
            raise DeeperError(f"unknown pair id(s): {sorted(unknown)}")
        selected = [p for p in fx["pairs"] if p["id"] in pairs]
        if not any(p["kind"] == "control" for p in selected):
            ctl = [p for p in fx["pairs"] if p["kind"] == "control"]
            auto = [p["id"] for p in ctl]
            selected = ctl + selected
    selected.sort(key=lambda p: p["kind"] != "control")  # controls first
    may_time_out = set(fx["expectations"].get("may_time_out", []))
    docker = docker or DockerCLI()
    s = _Session(fx, image, float(run_timeout), docker, _fault)
    report = {
        "schema": REPORT_SCHEMA, "version": DEEPER_VERSION, "status": "INCOMPLETE", "incomplete_reasons": [],
        "authorizes_install": False, "certifies_safety": False, "modifies_skill": False,
        "overrides_scanner": False, "essential_findings_included": False, "hermes_decision_included": False,
        "hermes_integration_exercised": False, "third_party_skill_run": False,
        "install_authorization": INSTALL_NOTE,
        "fixture": {"name": fx.get("name"), "path": str(fx["_dir"]), "first_party": True,
                    "command": fx["command"], "service": fx["service"]},
        "sandbox": {"backend": "docker", "docker_cli": getattr(docker, "exe", None), "image": image,
                    "image_id": None, "network": s.net, "run_timeout_s": float(run_timeout),
                    "requested_restrictions": ["--network <internal>", "--read-only", "--cap-drop ALL",
                                               "--security-opt no-new-privileges", "--pids-limit 128", "--memory 256m",
                                               "--cpus 1", "--tmpfs /tmp (noexec)", "--pull never",
                                               "skill and helper scripts: read-only bind of a staged copy",
                                               "/out: fresh labelled anonymous Docker volume per run, not a host path"],
                    "restrictions_note": "requested on every container; what Docker reports for each container before "
                                         "start is in sandbox_config. That read-back is configuration evidence, "
                                         "not proof that a container cannot reach anything"},
        "run_label": s.label, "control_auto_included": auto, "fixture_launched": False, "fixture_launch_count": 0,
        "fixture_containers_created": 0, "fixture_containers_started": 0,
        "preflight": {"status": "NOT_RUN", "checks": []}, "sandbox_config": [], "runs": [], "pairs": [],
        "attribution": {"available": False, "reasons": ["not evaluated"]},
        "coverage": {"observed": COVERAGE_OBSERVED, "not_observed": COVERAGE_NOT_OBSERVED},
        "checks": {"ran": [], "inferred": CHECKS_INFERRED},
    }
    stage = Path(tempfile.mkdtemp(prefix="uvp-deeper-"))
    s.stage = stage
    runs_by_id = {}
    try:
        s.skill_sha = _stage_tree(fx["_skill"], stage / "skill")
        _stage_tree(SANDBOX_DIR, stage / "sandbox")
        report["fixture"]["skill_tree_sha256"] = s.skill_sha
        pf = s.preflight()
        report["preflight"] = pf
        report["sandbox"]["image_id"] = s.image_id
        if pf["status"] != "PASS":
            failed = [c["id"] for c in pf["checks"] if c["ran"] and not c["passed"]]
            if pf.get("cleanup_failed"):
                failed.append("preflight cleanup")
            report["incomplete_reasons"].append(
                f"isolation preflight failed ({', '.join(failed) or 'not run'}); the fixture was not launched")
            selected = []
        for p in selected:
            if s.abort:
                report["incomplete_reasons"].append(f"pair {p['id']} not run: an earlier cleanup failed")
                continue
            b = s.run_scenario(p["baseline"])
            report["runs"].append(b)
            v = s.run_scenario(p["variant"]) if not s.abort else None
            if v:
                report["runs"].append(v)
            for r in (b, v):
                if r:
                    runs_by_id[r["run_id"]] = r
            entry = {"id": p["id"], "kind": p["kind"],
                     "baseline_scenario": p["baseline"], "variant_scenario": p["variant"],
                     "baseline_description": fx["scenarios"][p["baseline"]].get("description", ""),
                     "variant_description": fx["scenarios"][p["variant"]].get("description", ""),
                     "baseline_run": b["run_id"], "variant_run": v["run_id"] if v else None,
                     "difference": None, "evidence_errors": [],
                     "baseline_violations": b["violations"], "variant_violations": v["violations"] if v else []}
            report["pairs"].append(entry)
            errs = []
            for label, r in (("baseline", b), ("variant", v)):
                if r is None:
                    errs.append(f"{label} not run")
                    continue
                errs += [f"{label} {r['run_id']}: {e}" for e in r["runner_errors"] + r["evidence_errors"]]
                if not r["evidence_complete"] and not (r["runner_errors"] or r["evidence_errors"]):
                    errs.append(f"{label} {r['run_id']}: evidence incomplete")
            if errs:
                entry["result"] = "NOT_RUN" if not (b["executed"] and v and v["executed"]) else "EVIDENCE_INCOMPLETE"
                entry["evidence_errors"] = errs
                report["incomplete_reasons"].append(f"pair {p['id']}: {entry['result']}: {errs[0]}")
                continue
            if b["timed_out"]:
                entry["result"] = "EVIDENCE_INCOMPLETE"
                entry["evidence_errors"] = ["the baseline timed out; nothing to compare against"]
                report["incomplete_reasons"].append(f"pair {p['id']}: baseline {b['run_id']} timed out")
                continue
            d = diff_observations(b, v)
            entry["difference"] = d
            res = classify_pair(p["kind"], d, b["violations"], v["violations"], v["timed_out"],
                                timeout_expected=p["variant"] in may_time_out)
            if p["kind"] == "control" and res == "NO_DIFFERENCE":
                if b["violations"] or v["violations"] or b["exit_status"] != 0 or v["exit_status"] != 0:
                    res = "CONTROL_FAILED"   # identical crashes or violations are not a passing control
            entry["result"] = res
            if res == "UNEXPECTED_TIMEOUT":
                report["incomplete_reasons"].append(
                    f"pair {p['id']}: the variant timed out although its scenario is not listed in may_time_out")
        if report["preflight"]["status"] == "PASS":
            report["attribution"] = _gate_attribution(report, runs_by_id)
            if not report["attribution"]["available"]:
                report["incomplete_reasons"].append(
                    "attribution unavailable: " + "; ".join(report["attribution"]["reasons"]))
        else:
            report["attribution"] = {"available": False, "reasons": ["preflight did not pass"]}
    finally:
        # N-03: a created container that was refused before start never ran; only started ones count as launched
        report["fixture_containers_created"] = s.launches
        report["fixture_containers_started"] = s.fixture_started
        report["fixture_launch_count"] = s.fixture_started
        report["fixture_launched"] = s.fixture_started > 0
        report["sandbox_config"] = s.configs
        if s.image_id or s.launches or report["preflight"]["checks"]:
            report["cleanup"] = c = s.cleanup()
            if not c["clean_before_sweep"]:
                report["incomplete_reasons"].append(
                    f"leftovers found at final cleanup: {c['found_at_cleanup'] or c['list_error']} "
                    f"(removed now: {c['verified']})")
            if not c["verified"]:
                report["incomplete_reasons"].append("final cleanup could not be verified (containers, volumes or "
                                                    "network left)")
        shutil.rmtree(stage, ignore_errors=True)
    for f in s.failures:
        if f not in report["incomplete_reasons"]:
            report["incomplete_reasons"].append(f)
    report["checks"]["ran"] = _build_checks_ran(report)
    report["summary"] = {
        "pairs": {p["id"]: p["result"] for p in report["pairs"]},
        "control_unexpected_difference": any(p["result"] != "NO_DIFFERENCE" for p in report["pairs"]
                                             if p["kind"] == "control"),
        "attribution_available": report["attribution"]["available"],
        "expectation_violations": sum(len(p["variant_violations"]) for p in report["pairs"]
                                      if p["result"] == "EXPECTATION_VIOLATED"),
    }
    final_ok = all((p["kind"] == "control" and p["result"] == "NO_DIFFERENCE")
                   or (p["kind"] == "variation" and p["result"] in ATTRIBUTABLE_RESULTS) for p in report["pairs"])
    if (report["preflight"]["status"] == "PASS" and not report["incomplete_reasons"] and final_ok
            and len(report["pairs"]) == len(selected) and report["attribution"]["available"]
            and all(r["evidence_complete"] for r in report["runs"])):
        report["status"] = "COMPLETE"
    return report


def main_exit_code(report: dict) -> int:
    return EXIT_COMPLETE if report.get("status") == "COMPLETE" else EXIT_INCOMPLETE


# --- Text report -------------------------------------------------------------------------------------

def _safe(text) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", lambda m: f"\\x{ord(m.group()):02x}", str(text))


def _ending(r: dict) -> str:
    if r["timed_out"]:
        if r["killed"] and r["termination_confirmed"]:
            return "TIMED OUT, killed (termination confirmed)"
        return f"TIMED OUT, kill {'sent' if r['killed'] else 'FAILED'}, termination {'confirmed' if r['termination_confirmed'] else 'NOT confirmed'}"
    if r["exit_status_collected"]:
        return f"exit {r['exit_status']}"
    return "exit status NOT collected"


def render_text(report: dict) -> str:
    L = []
    w = L.append
    w(f"UVP Deeper ({report['version']}) - paired runs of a first-party fixture")
    w(f"Status: {report['status']}")
    w(INSTALL_NOTE)
    if report["fixture_containers_started"] > 0:
        w("A first-party fixture container started outside Hermes; no third-party Skill was run.")
    else:
        w("No fixture container started; neither Hermes nor a third-party Skill was run.")
    att = report.get("attribution", {})
    if report["pairs"]:
        w(f"Attribution to the response: {'available (control clean and stable)' if att.get('available') else 'UNAVAILABLE'}")
    for reason in report["incomplete_reasons"]:
        w(f"  INCOMPLETE: {_safe(reason)}")
    fx = report["fixture"]
    w("")
    w(f"Fixture: {_safe(fx['name'])}  service {fx['service']['host']}:{fx['service']['port']} (local mock)")
    w(f"Sandbox: docker image {report['sandbox']['image']} ({report['sandbox']['image_id']}), "
      f"network {report['sandbox']['network']}, time limit {report['sandbox']['run_timeout_s']} s per run")
    if report.get("control_auto_included"):
        w(f"Control pair(s) added to the selection: {', '.join(report['control_auto_included'])}")
    w("")
    w(f"Isolation preflight: {report['preflight']['status']}")
    for c in report["preflight"]["checks"]:
        mark = "NOT RUN" if not c["ran"] else ("pass" if c["passed"] else "FAIL")
        w(f"  [{mark:7}] {c['id']}: {_safe(c['detail'])}")
    if report["preflight"].get("scope"):
        w(f"  Scope: {report['preflight']['scope']}")
    cfg = report.get("sandbox_config", [])
    if cfg:
        by_role = collections.Counter((c["role"], c["passed"]) for c in cfg)
        w("Configuration read back from Docker before each container started: " + ", ".join(
            f"{role} {by_role[(role, True)]}/{by_role[(role, True)] + by_role[(role, False)]} passed"
            for role in ("probe", "mock", "fixture") if by_role[(role, True)] + by_role[(role, False)]))
    w(f"Fixture launched: {report['fixture_launched']} (fixture containers: "
      f"{report['fixture_containers_created']} created, {report['fixture_containers_started']} started)")
    runs = {r["run_id"]: r for r in report["runs"]}
    for p in report["pairs"]:
        w("")
        extra = f" (would be {p['unattributed_result']} with a clean control)" if p.get("unattributed_result") else ""
        w(f"Pair {p['id']} ({p['kind']}): {p['result']}{extra}")
        for label, rid, desc in (("baseline", p["baseline_run"], p["baseline_description"]),
                                 ("variant ", p["variant_run"], p["variant_description"])):
            r = runs.get(rid)
            if not r:
                w(f"  {label} not run")
                continue
            reqs = ", ".join(f"{q['method']} {q['host']}{q['path']}" for q in r["requests"]) or "none"
            files = ", ".join(sorted(k for k, m in r["files"].items() if m["type"] != "dir")) or "none"
            if not r["requests_complete"]:
                reqs += " (request log INCOMPLETE)"
            if not r["files_complete"]:
                files += " (output collection INCOMPLETE)"
            w(f"  {label} {r['run_id']} [{_safe(r['scenario'])}: {_safe(desc)}]")
            w(f"           {_ending(r)}, {r['elapsed_s']} s; requests: {_safe(reqs)}; files: {_safe(files)}")
        for e in p.get("evidence_errors", []):
            w(f"  evidence: {_safe(e)}")
        d = p["difference"]
        if d is None:
            w("  difference: not computed (evidence incomplete)")
        elif not d["has_difference"]:
            w("  difference: none")
        else:
            if d["exit_status"]:
                w(f"  difference: exit status {d['exit_status']['baseline']} -> {d['exit_status']['variant']}")
            if d["timed_out"]:
                w(f"  difference: timed out {d['timed_out']['baseline']} -> {d['timed_out']['variant']}")
            for k in ("added", "removed"):
                for q in d["requests"][k]:
                    w(f"  difference: request {k}: {_safe(q)}")
            for k in ("added", "removed", "changed"):
                for f in d["files"][k]:
                    w(f"  difference: file {k}: {_safe(f)}")
        if p["result"] != "EVIDENCE_INCOMPLETE":
            for x in p["variant_violations"]:
                if p["kind"] == "variation":
                    w(f"  VIOLATION ({x['kind']}): {_safe(x['subject'])} - expectation: {_safe(x['expectation'])}")
            for x in p["baseline_violations"]:
                w(f"  baseline violation ({x['kind']}): {_safe(x['subject'])}")
    w("")
    w("Checks that ran:")
    for c in report["checks"]["ran"]:
        w(f"  - {_safe(c)}")
    w("Inferred, not directly checked:")
    for c in report["checks"]["inferred"]:
        w(f"  - {c}")
    w("Not observed (coverage gaps):")
    for c in report["coverage"]["not_observed"]:
        w(f"  - {c}")
    return "\n".join(L) + "\n"


EXIT_HELP = ("exit codes: 0 = COMPLETE: every pair ran with full evidence and a clean, stable control (read the "
             "report: differences and violations may be present); 3 = INCOMPLETE (preflight failed and nothing was "
             "launched, evidence was lost, the control was not clean, a runner error or cleanup failure); "
             "2 = refused before running (not a first-party fixture, bad option). No exit code means safe, "
             "and none authorizes installation.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="uvp_deeper", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="Run a first-party fixture's paired scenarios in the sandbox", epilog=EXIT_HELP)
    r.add_argument("fixture_dir", type=Path)
    r.add_argument("--image", default=DEFAULT_IMAGE, help="local Docker image (never pulled)")
    r.add_argument("--timeout", type=float, default=DEFAULT_RUN_TIMEOUT, help="time limit per fixture run, seconds")
    r.add_argument("--pairs", default=None, help="comma-separated pair ids (default: all; the control is always added)")
    r.add_argument("--docker", default=None, help="absolute path of the docker CLI (default: from PATH)")
    r.add_argument("--json", type=Path, default=None, help="also write the JSON report here")
    r.add_argument("--format", choices=("text", "json"), default="text")
    r.add_argument("--_fault", choices=[f for f in ALLOWED_FAULTS if f], default=None, help=argparse.SUPPRESS)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return EXIT_USAGE if e.code else 0
    if a.docker and not Path(a.docker).is_absolute():
        print("uvp_deeper: --docker must be an absolute path", file=sys.stderr)
        return EXIT_USAGE
    try:
        report = run_deeper(a.fixture_dir, image=a.image, run_timeout=a.timeout,
                            pairs=[x for x in (a.pairs or "").split(",") if x] or None,
                            docker=DockerCLI(a.docker) if a.docker else None, _fault=a._fault)
    except DeeperError as e:
        print(f"uvp_deeper: refused: {e}", file=sys.stderr)
        return EXIT_USAGE
    if a.json:
        a.json.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    if a.format == "json":
        sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render_text(report))
    return main_exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
