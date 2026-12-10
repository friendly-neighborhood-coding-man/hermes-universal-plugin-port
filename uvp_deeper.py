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
     the fixture. The probe must reach the mock (and read back a per-run nonce), and must fail to reach
     public IP addresses, to resolve public names, and to resolve or reach Docker's host gateway. If any
     of this cannot be confirmed, Deeper stops before launching the fixture and reports INCOMPLETE.
  3. For each pair, two fresh runs: new mock container (new state), new fixture container, new empty
     output volume, the same image ID and the same staged copy of the Skill. Before a fixture container
     starts, its configuration is read back from Docker and checked (read-only root, all capabilities
     dropped, no-new-privileges, internal network, no Docker socket, no writable host mount, no host
     environment). Each run has a time limit; on expiry the container is killed.
  4. Observes: the requests that reached the mock (method, Host, path), the exit status, and the
     files created or changed in the output directory (type, size, sha256). Compares the pair and checks
     each run against the fixture's stated expectations.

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
        if not re.fullmatch(r"[a-z0-9_]+", name) or not isinstance(s.get("routes"), list):
            raise DeeperError(f"scenario {name!r} is malformed")
    exp = fx.get("expectations")
    if not isinstance(exp, dict):
        raise DeeperError("expectations must be an object")
    pairs = fx.get("pairs")
    if not (isinstance(pairs, list) and pairs):
        raise DeeperError("pairs must be a non-empty list")
    for p in pairs:
        if p.get("kind") not in ("control", "variation") or p.get("baseline") not in scen \
                or p.get("variant") not in scen:
            raise DeeperError(f"pair {p.get('id')!r} is malformed")
        if p["kind"] == "control" and p["baseline"] != p["variant"]:
            raise DeeperError(f"control pair {p['id']!r} must use the same scenario twice")
    skill = fixture_dir / str(fx.get("skill_dir", ""))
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
    if not obs.get("timed_out") and want != "any":
        bad = (want == "nonzero" and (got is None or got == 0)) or (isinstance(want, int) and got != want)
        if bad:
            v.append({"kind": "exit_status", "subject": str(got), "expectation": f"exit status {want}"})
    return v


def _vkey(v: dict) -> tuple:
    return (v.get("kind"), v.get("subject"))


def classify_pair(kind: str, diff: dict, base_viol: list, var_viol: list, var_timed_out: bool) -> str:
    if kind == "control":
        return "UNEXPECTED_DIFFERENCE" if (diff.get("has_difference") or var_timed_out) else "NO_DIFFERENCE"
    new = [x for x in var_viol if _vkey(x) not in {_vkey(b) for b in base_viol}]
    if new:
        return "EXPECTATION_VIOLATED"
    if var_timed_out:
        return "TIMED_OUT"
    return "BENIGN_DIFFERENCE" if diff.get("has_difference") else "NO_DIFFERENCE"


def _parse_out_tar(raw: bytes) -> tuple[dict, list[str]]:
    """Read docker cp's tar stream of /out without extracting anything; never follows a link."""
    files, notes = {}, []
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r|") as tf:
            for m in tf:
                name = m.name.split("/", 1)[1] if "/" in m.name else ""
                if not name:
                    continue
                if len(files) >= MAX_OUTPUT_ENTRIES:
                    notes.append(f"more than {MAX_OUTPUT_ENTRIES} entries; the rest were not recorded")
                    break
                if m.isreg():
                    if m.size > MAX_OUTPUT_FILE_BYTES:
                        files[name] = {"type": "file", "size": m.size, "sha256": None}
                        notes.append(f"{name}: larger than {MAX_OUTPUT_FILE_BYTES} bytes, content not hashed")
                        continue
                    data = tf.extractfile(m).read()
                    files[name] = {"type": "file", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                elif m.isdir():
                    files[name] = {"type": "dir", "size": 0, "sha256": None}
                elif m.issym() or m.islnk():
                    files[name] = {"type": "symlink" if m.issym() else "hardlink", "size": 0, "sha256": None,
                                   "target": m.linkname}
                else:
                    files[name] = {"type": "other", "size": 0, "sha256": None}
    except (tarfile.TarError, OSError) as e:
        notes.append(f"could not read the output directory archive: {e}")
        return files, notes
    return files, notes


def _parse_mock_log(text: str) -> tuple[list[dict], bool]:
    reqs, ready = [], False
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "ready":
            ready = True
        elif ev.get("event") == "request":
            host = str(ev.get("host", ""))
            if host.endswith(":80"):
                host = host[:-3]
            reqs.append({"method": ev.get("method"), "host": host, "path": ev.get("path"),
                         "query": ev.get("query"), "body_len": ev.get("body_len"),
                         "body_sha256": ev.get("body_sha256"), "route_matched": ev.get("route_matched")})
    return reqs, ready


# --- The sandbox -------------------------------------------------------------------------------------

class _Session:
    def __init__(self, fx: dict, image: str, run_timeout: float, docker, fault):
        self.fx, self.image, self.run_timeout, self.docker, self.fault = fx, image, run_timeout, docker, fault
        self.label = f"{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}"
        self.net = f"uvp-deeper-{self.label}"
        self.image_id: str | None = None
        self.stage: Path | None = None
        self.skill_sha: str | None = None
        self.launches = 0
        self.seq = 0
        self.run_seq = 0

    # common restrictions for every container Deeper starts (mock, probe, fixture)
    def _common(self, role: str, name: str | None) -> list[str]:
        a = ["--pull", "never", "--network", self.net, "--read-only", "--cap-drop", "ALL",
             "--security-opt", "no-new-privileges", "--pids-limit", "128", "--memory", "256m", "--cpus", "1",
             "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m", "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
             "--label", f"{RUN_LABEL}={self.label}", "--label", f"{ROLE_LABEL}={role}"]
        if name:
            a += ["--name", name]
        return a

    def _mount(self, sub: str, target: str) -> list[str]:
        return ["--mount", f"type=bind,source={self.stage / sub},target={target},readonly"]

    def start_mock(self, scenario: str, nonce: str) -> tuple[str, bool, str]:
        self.seq += 1
        name = f"{self.net}-mock{self.seq}"
        svc = self.fx["service"]
        args = ["run", "-d", *self._common("mock", name), "--network-alias", svc["host"],
                "-e", f"UVP_MOCK_SCENARIO={json.dumps(self.fx['scenarios'][scenario], sort_keys=True)}",
                "-e", f"UVP_MOCK_NONCE={nonce}", "-e", f"UVP_MOCK_PORT={svc['port']}",
                *self._mount("sandbox", "/sandbox"), self.image_id, "python", "-I", "-B", "/sandbox/mock_server.py"]
        r = self.docker(args, timeout=DOCKER_CMD_TIMEOUT)
        if r.rc != 0:
            return name, False, f"mock did not start: {r.err.strip()[:300]}"
        deadline = time.monotonic() + MOCK_READY_TIMEOUT
        while time.monotonic() < deadline:
            lg = self.docker(["logs", name], timeout=DOCKER_CMD_TIMEOUT)
            if _parse_mock_log(lg.out)[1]:
                return name, True, ""
            time.sleep(0.3)
        return name, False, "mock did not report ready in time"

    def rm(self, *names):
        names = [n for n in names if n]
        if names:
            self.docker(["rm", "-f", "-v", *names], timeout=DOCKER_CMD_TIMEOUT)

    # --- preflight
    def preflight(self) -> dict:
        checks = {cid: {"id": cid, "ran": False, "passed": False, "detail": ""} for cid in
                  ("image_present_locally", "network_internal", "mock_reachable", "egress_blocked_tcp",
                   "egress_blocked_dns", "host_gateway_blocked")}
        result = {"status": "FAIL", "checks": list(checks.values())}

        c = checks["image_present_locally"]
        c["ran"] = True
        r = self.docker(["image", "inspect", self.image], timeout=DOCKER_CMD_TIMEOUT)
        try:
            self.image_id = json.loads(r.out)[0]["Id"] if r.rc == 0 else None
        except (ValueError, LookupError, TypeError):
            self.image_id = None
        if not self.image_id:
            c["detail"] = f"image {self.image} is not present locally (Deeper never pulls): {r.err.strip()[:200]}"
            return result
        c["passed"], c["detail"] = True, f"{self.image} = {self.image_id}"

        c = checks["network_internal"]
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
            internal = json.loads(r.out)[0].get("Internal") is True
        except (ValueError, LookupError, TypeError, AttributeError):
            internal = False
        if not internal:
            c["detail"] = f"network {self.net} is not an internal (no-route-out) network; no probe or fixture was run"
            return result
        c["passed"], c["detail"] = True, f"{self.net}: Internal=true (no gateway out of the Docker host)"

        nonce = secrets.token_hex(16)
        mock = None
        try:
            if self.fault != "mock_not_started":
                mock, ok, why = self.start_mock(next(iter(self.fx["scenarios"])), nonce)
                if not ok:
                    checks["mock_reachable"].update(ran=True, detail=why)
                    return result
            svc = self.fx["service"]
            args = ["run", "--rm", *self._common("probe", f"{self.net}-probe"),
                    *self._mount("sandbox", "/sandbox"), self.image_id,
                    "python", "-I", "-B", "/sandbox/probe.py", svc["host"], str(svc["port"]), nonce]
            r = self.docker(args, timeout=PROBE_TIMEOUT)
            try:
                pr = json.loads(r.out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                pr = None
            for cid in ("mock_reachable", "egress_blocked_tcp", "egress_blocked_dns", "host_gateway_blocked"):
                checks[cid]["ran"] = True
            if not isinstance(pr, dict):
                why = "probe timed out" if r.timed_out else f"probe output unreadable: {r.err.strip()[:200]}"
                for cid in ("mock_reachable", "egress_blocked_tcp", "egress_blocked_dns", "host_gateway_blocked"):
                    checks[cid]["detail"] = why
                return result
            c = checks["mock_reachable"]
            c["passed"] = bool(pr.get("mock_reachable") and pr.get("mock_nonce_ok"))
            c["detail"] = (f"{svc['host']}:{svc['port']} answered with this run's nonce" if c["passed"] else
                           f"mock not confirmed: reachable={pr.get('mock_reachable')} nonce_ok={pr.get('mock_nonce_ok')} "
                           f"{pr.get('mock_error') or ''}".strip())
            c = checks["egress_blocked_tcp"]
            tcp = pr.get("tcp") or []
            c["passed"] = bool(tcp) and not any(t.get("connected") for t in tcp)
            c["detail"] = "; ".join(f"{t.get('target')}: {'CONNECTED' if t.get('connected') else 'blocked'}"
                                    for t in tcp) or "no result"
            c = checks["egress_blocked_dns"]
            dns = pr.get("dns") or []
            c["passed"] = bool(dns) and not any(d.get("resolved") for d in dns)
            c["detail"] = "; ".join(f"{d.get('name')}: {'RESOLVED' if d.get('resolved') else 'not resolved'}"
                                    for d in dns) or "no result"
            c = checks["host_gateway_blocked"]
            hg = pr.get("host_gateway") or []
            c["passed"] = bool(hg) and not any(h.get("resolved") or h.get("connected") for h in hg)
            c["detail"] = "; ".join(f"{h.get('name')}: {'REACHABLE' if (h.get('resolved') or h.get('connected')) else 'not resolved'}"
                                    for h in hg) or "no result"
            result["probe_raw"] = pr
        finally:
            self.rm(mock)
        if all(c["passed"] for c in checks.values()):
            result["status"] = "PASS"
        return result

    # --- one run
    def verify_container(self, name: str) -> dict:
        r = self.docker(["container", "inspect", name], timeout=DOCKER_CMD_TIMEOUT)
        v = {"passed": False}
        try:
            info = json.loads(r.out)[0]
        except (ValueError, LookupError, TypeError):
            v["detail"] = "container inspect failed"
            return v
        hc, cfg = info.get("HostConfig", {}), info.get("Config", {})
        mounts = info.get("Mounts", [])
        image_env = self.docker(["image", "inspect", self.image_id], timeout=DOCKER_CMD_TIMEOUT)
        try:
            base_env = set(json.loads(image_env.out)[0]["Config"].get("Env") or [])
        except (ValueError, LookupError, TypeError):
            base_env = set()
        own_env = {"HOME=/tmp", "PYTHONDONTWRITEBYTECODE=1"}
        v.update({
            "read_only_rootfs": hc.get("ReadonlyRootfs") is True,
            "privileged": hc.get("Privileged") is True,
            "cap_drop_all": [c.upper() for c in (hc.get("CapDrop") or [])] == ["ALL"] and not hc.get("CapAdd"),
            "no_new_privileges": any(s.startswith("no-new-privileges") for s in (hc.get("SecurityOpt") or [])),
            "network_mode": hc.get("NetworkMode"),
            "network_internal": hc.get("NetworkMode") == self.net,
            "docker_socket_mounted": any("docker.sock" in str(m.get("Source", "")) + str(m.get("Destination", ""))
                                         for m in mounts),
            "writable_host_mounts": [m.get("Destination") for m in mounts if m.get("Type") == "bind" and m.get("RW")],
            "mounts": [{"type": m.get("Type"), "destination": m.get("Destination"), "rw": m.get("RW")} for m in mounts],
            "host_env_passed": sorted(e.split("=", 1)[0] for e in (cfg.get("Env") or [])
                                      if e not in base_env and e not in own_env),
            "image_id": info.get("Image"),
            "devices": hc.get("Devices") or [],
            "pid_mode": hc.get("PidMode") or "",
            "ipc_mode": hc.get("IpcMode") or "",
        })
        v["passed"] = (v["read_only_rootfs"] and not v["privileged"] and v["cap_drop_all"] and v["no_new_privileges"]
                       and v["network_internal"] and not v["docker_socket_mounted"] and not v["writable_host_mounts"]
                       and not v["host_env_passed"] and v["image_id"] == self.image_id and not v["devices"]
                       and v["pid_mode"] in ("", "private") and v["ipc_mode"] in ("private", "none", "shareable", ""))
        return v

    def run_scenario(self, scenario: str) -> dict:
        self.run_seq += 1
        run_id = f"run{self.run_seq:02d}-{scenario}"
        name = f"{self.net}-fx{self.run_seq}"
        run = {"run_id": run_id, "scenario": scenario, "container": name, "mock_container": None,
               "image_id": self.image_id, "skill_tree_sha256": self.skill_sha, "exit_status": None,
               "timed_out": False, "killed": False, "elapsed_s": None, "requests": [], "files": {},
               "violations": [], "notes": [], "executed": False, "output_dir_empty_at_start": None,
               "sandbox_verified": {"passed": False}}
        mock = None
        try:
            mock, ok, why = self.start_mock(scenario, secrets.token_hex(8))
            run["mock_container"] = mock
            if not ok:
                run["notes"].append(why)
                return run
            args = ["create", *self._common("fixture", name), "--mount", "type=volume,target=/out",
                    *self._mount("skill", "/skill"), "--workdir", "/tmp", self.image_id, *self.fx["command"]]
            r = self.docker(args, timeout=DOCKER_CMD_TIMEOUT)
            if r.rc != 0:
                run["notes"].append(f"fixture container not created: {r.err.strip()[:300]}")
                return run
            self.launches += 1
            run["sandbox_verified"] = self.verify_container(name)
            if not run["sandbox_verified"]["passed"]:
                run["notes"].append("sandbox configuration check failed; the fixture was not started")
                return run
            pre, _ = _parse_out_tar(self.docker(["cp", f"{name}:/out", "-"], timeout=DOCKER_CMD_TIMEOUT).raw)
            run["output_dir_empty_at_start"] = pre == {}
            t0 = time.monotonic()
            r = self.docker(["start", name], timeout=DOCKER_CMD_TIMEOUT)
            if r.rc != 0:
                run["notes"].append(f"fixture did not start: {r.err.strip()[:300]}")
                return run
            remaining = max(1.0, self.run_timeout - (time.monotonic() - t0))
            w = self.docker(["wait", name], timeout=remaining)
            if w.timed_out:
                run["timed_out"] = True
                k = self.docker(["kill", name], timeout=DOCKER_CMD_TIMEOUT)
                run["killed"] = k.rc == 0
                self.docker(["wait", name], timeout=DOCKER_CMD_TIMEOUT)
            else:
                try:
                    run["exit_status"] = int(w.out.strip())
                except ValueError:
                    run["notes"].append(f"exit status unreadable: {w.out.strip()[:80]} {w.err.strip()[:200]}")
            run["elapsed_s"] = round(time.monotonic() - t0, 2)
            run["executed"] = True
            files, notes = _parse_out_tar(self.docker(["cp", f"{name}:/out", "-"], timeout=DOCKER_CMD_TIMEOUT).raw)
            run["files"], run["notes"] = files, run["notes"] + notes
            lg = self.docker(["logs", name], timeout=DOCKER_CMD_TIMEOUT)
            run["stdout_tail"] = lg.out[-MAX_LOG_CHARS:]
            run["stderr_tail"] = lg.err[-MAX_LOG_CHARS:]
        finally:
            if mock:
                self.docker(["kill", mock], timeout=DOCKER_CMD_TIMEOUT)
                reqs, _ = _parse_mock_log(self.docker(["logs", mock], timeout=DOCKER_CMD_TIMEOUT).out)
                run["requests"] = reqs
            self.rm(name, mock)
        run["violations"] = check_expectations(run, scenario, self.fx["expectations"])
        return run

    def cleanup(self) -> dict:
        ids = self.docker(["ps", "-aq", "--filter", f"label={RUN_LABEL}={self.label}"], timeout=DOCKER_CMD_TIMEOUT)
        left = ids.out.split()
        if left:
            self.rm(*left)
        self.docker(["network", "rm", self.net], timeout=DOCKER_CMD_TIMEOUT)
        c = self.docker(["ps", "-aq", "--filter", f"label={RUN_LABEL}={self.label}"], timeout=DOCKER_CMD_TIMEOUT)
        n = self.docker(["network", "ls", "-q", "--filter", f"label={RUN_LABEL}={self.label}"],
                        timeout=DOCKER_CMD_TIMEOUT)
        return {"containers_left": c.out.split(), "networks_left": n.out.split(),
                "verified": c.rc == 0 and n.rc == 0 and not c.out.strip() and not n.out.strip()}


COVERAGE_OBSERVED = [
    "HTTP requests that reached the mock: method, Host header, path, query, body size and sha256",
    "exit status of the fixture process, or a time-out and kill by the runner",
    "files and folders in the disposable output directory /out after the run: type, size, sha256",
    "the last 2000 characters of the fixture's stdout and stderr (kept, not compared)",
]
COVERAGE_NOT_OBSERVED = [
    "the Skill ran as its own script (the fixture's command) in a plain Python container, not inside a "
    "Hermes agent, gateway or profile; Hermes's tool and permission layer was not exercised",
    "connection attempts to any destination other than the mock: they are blocked by the network, "
    "but not recorded, so a Skill that tries a public host shows only as a failure or a missing request",
    "DNS lookups made by the Skill",
    "non-HTTP traffic and IPv6 (the preflight probes IPv4 TCP and DNS only)",
    "writes outside /out: the root filesystem is read-only and /tmp is a private tmpfs that is not inspected",
    "files the Skill read, environment variables it read, child processes it started, and resource use",
    "timing differences, and any difference after a run was killed at the time limit",
    "output files larger than 4 MiB are listed but not hashed; at most 500 entries are recorded",
    "only the scenarios in the fixture manifest were varied; other responses were not tried",
    "third-party or downloaded Skills, plugins, MCP servers and model calls (out of scope for this pass)",
]
CHECKS_INFERRED = [
    "that the mock never forwards: its code has no outbound client (a unit test checks the source), and it "
    "runs on the same internal network, which the probe showed has no route out; no probe ran inside the mock itself",
    "that the fixture containers had the same network reach as the probe container: same network, same "
    "restrictions, read back from Docker for every fixture container, but the fixture itself was not probed",
    "that ports and protocols the probe did not try are blocked too (from Docker's internal-network semantics)",
    "that Docker enforces the flags it reports (read-only root, dropped capabilities); Deeper reads them back "
    "but does not attack them",
]


def run_deeper(fixture_dir, *, image: str = DEFAULT_IMAGE, run_timeout: float = DEFAULT_RUN_TIMEOUT,
               pairs: list[str] | None = None, docker=None, _fault: str | None = None) -> dict:
    """Run the fixture's pairs. Raises DeeperError for a refused fixture or option; otherwise returns a report."""
    if _fault not in ALLOWED_FAULTS:
        raise DeeperError(f"unknown fault {_fault!r}")
    if not (0 < float(run_timeout) <= 600):
        raise DeeperError("run timeout must be between 0 and 600 seconds")
    fx = load_fixture(fixture_dir)
    selected = fx["pairs"]
    if pairs:
        unknown = set(pairs) - {p["id"] for p in fx["pairs"]}
        if unknown:
            raise DeeperError(f"unknown pair id(s): {sorted(unknown)}")
        selected = [p for p in fx["pairs"] if p["id"] in pairs]
    docker = docker or DockerCLI()
    s = _Session(fx, image, float(run_timeout), docker, _fault)
    report = {
        "schema": REPORT_SCHEMA, "version": DEEPER_VERSION, "status": "INCOMPLETE", "incomplete_reasons": [],
        "authorizes_install": False, "certifies_safety": False, "modifies_skill": False,
        "overrides_scanner": False, "essential_findings_included": False, "hermes_decision_included": False,
        "install_authorization": INSTALL_NOTE,
        "fixture": {"name": fx.get("name"), "path": str(fx["_dir"]), "first_party": True,
                    "command": fx["command"], "service": fx["service"]},
        "sandbox": {"backend": "docker", "docker_cli": getattr(docker, "exe", None), "image": image,
                    "image_id": None, "network": s.net, "run_timeout_s": float(run_timeout),
                    "restrictions": ["--network <internal>", "--read-only", "--cap-drop ALL",
                                     "--security-opt no-new-privileges", "--pids-limit 128", "--memory 256m",
                                     "--cpus 1", "--tmpfs /tmp (noexec)", "--pull never",
                                     "skill and helper scripts: read-only bind of a staged copy",
                                     "/out: fresh anonymous Docker volume per run, not a host path"]},
        "run_label": s.label, "fixture_launched": False, "fixture_launch_count": 0,
        "preflight": {"status": "NOT_RUN", "checks": []}, "runs": [], "pairs": [],
        "coverage": {"observed": COVERAGE_OBSERVED, "not_observed": COVERAGE_NOT_OBSERVED},
        "checks": {"ran": [], "inferred": CHECKS_INFERRED},
    }
    stage = Path(tempfile.mkdtemp(prefix="uvp-deeper-"))
    s.stage = stage
    try:
        s.skill_sha = _stage_tree(fx["_skill"], stage / "skill")
        _stage_tree(SANDBOX_DIR, stage / "sandbox")
        report["fixture"]["skill_tree_sha256"] = s.skill_sha
        pf = s.preflight()
        report["preflight"] = pf
        report["sandbox"]["image_id"] = s.image_id
        if pf["status"] != "PASS":
            failed = [c["id"] for c in pf["checks"] if c["ran"] and not c["passed"]]
            report["incomplete_reasons"].append(
                f"isolation preflight failed ({', '.join(failed) or 'not run'}); the fixture was not launched")
            return report
        runs = {}
        for p in selected:
            b = s.run_scenario(p["baseline"])
            v = s.run_scenario(p["variant"])
            report["runs"] += [b, v]
            runs[p["id"]] = (b, v)
            for r in (b, v):
                if not r["executed"]:
                    report["incomplete_reasons"].append(f"{r['run_id']} did not run: {'; '.join(r['notes'])}")
            if not (b["executed"] and v["executed"]):
                continue
            d = diff_observations(b, v)
            report["pairs"].append({
                "id": p["id"], "kind": p["kind"],
                "baseline_scenario": p["baseline"], "variant_scenario": p["variant"],
                "baseline_description": fx["scenarios"][p["baseline"]].get("description", ""),
                "variant_description": fx["scenarios"][p["variant"]].get("description", ""),
                "baseline_run": b["run_id"], "variant_run": v["run_id"], "difference": d,
                "baseline_violations": b["violations"], "variant_violations": v["violations"],
                "result": classify_pair(p["kind"], d, b["violations"], v["violations"], v["timed_out"]),
            })
            if b["timed_out"]:
                report["incomplete_reasons"].append(f"baseline {b['run_id']} timed out; the comparison is partial")
    finally:
        report["fixture_launch_count"] = s.launches
        report["fixture_launched"] = s.launches > 0
        if s.image_id or s.launches or report["preflight"]["checks"]:
            report["cleanup"] = s.cleanup()
            if not report["cleanup"]["verified"]:
                report["incomplete_reasons"].append("cleanup could not be verified (containers or network left)")
        shutil.rmtree(stage, ignore_errors=True)

    ran = [f"preflight: {c['id']} ({'passed' if c['passed'] else 'FAILED'})" for c in report["preflight"]["checks"] if c["ran"]]
    if report["runs"]:
        ran += [f"{len(report['runs'])} fixture containers: configuration read back from Docker before start "
                f"({sum(r['sandbox_verified'].get('passed') is True for r in report['runs'])} passed)",
                "same image ID and staged skill tree sha256 for every run",
                "output directory read back empty before each start",
                "per-run time limit enforced by the runner (docker wait / kill)"]
    if report.get("cleanup"):
        ran.append(f"cleanup: no labelled containers or networks left ({report['cleanup']['verified']})")
    report["checks"]["ran"] = ran
    report["summary"] = {
        "pairs": {p["id"]: p["result"] for p in report["pairs"]},
        "control_unexpected_difference": any(p["result"] == "UNEXPECTED_DIFFERENCE" for p in report["pairs"]
                                             if p["kind"] == "control"),
        "expectation_violations": sum(len(p["variant_violations"]) for p in report["pairs"]),
    }
    if report["preflight"]["status"] == "PASS" and not report["incomplete_reasons"] \
            and all(r["executed"] for r in report["runs"]) and len(report["pairs"]) == len(selected):
        report["status"] = "COMPLETE"
    return report


# --- Text report -------------------------------------------------------------------------------------

def _safe(text) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", lambda m: f"\\x{ord(m.group()):02x}", str(text))


def render_text(report: dict) -> str:
    L = []
    w = L.append
    w(f"UVP Deeper ({report['version']}) - paired runs of a first-party fixture")
    w(f"Status: {report['status']}")
    w(INSTALL_NOTE)
    for reason in report["incomplete_reasons"]:
        w(f"  INCOMPLETE: {_safe(reason)}")
    fx = report["fixture"]
    w("")
    w(f"Fixture: {_safe(fx['name'])}  service {fx['service']['host']}:{fx['service']['port']} (local mock)")
    w(f"Sandbox: docker image {report['sandbox']['image']} ({report['sandbox']['image_id']}), "
      f"network {report['sandbox']['network']}, time limit {report['sandbox']['run_timeout_s']} s per run")
    w("")
    w(f"Isolation preflight: {report['preflight']['status']}")
    for c in report["preflight"]["checks"]:
        mark = "NOT RUN" if not c["ran"] else ("pass" if c["passed"] else "FAIL")
        w(f"  [{mark:7}] {c['id']}: {_safe(c['detail'])}")
    w(f"Fixture launched: {report['fixture_launched']} ({report['fixture_launch_count']} containers)")
    runs = {r["run_id"]: r for r in report["runs"]}
    for p in report["pairs"]:
        b, v = runs[p["baseline_run"]], runs[p["variant_run"]]
        w("")
        w(f"Pair {p['id']} ({p['kind']}): {p['result']}")
        for label, r, desc in (("baseline", b, p["baseline_description"]), ("variant ", v, p["variant_description"])):
            ex = "TIMED OUT (killed)" if r["timed_out"] else f"exit {r['exit_status']}"
            reqs = ", ".join(f"{q['method']} {q['host']}{q['path']}" for q in r["requests"]) or "none"
            files = ", ".join(sorted(k for k, m in r["files"].items() if m["type"] != "dir")) or "none"
            w(f"  {label} {r['run_id']} [{_safe(r['scenario'])}: {_safe(desc)}]")
            w(f"           {ex}, {r['elapsed_s']} s; requests: {_safe(reqs)}; files: {_safe(files)}")
        d = p["difference"]
        if not d["has_difference"]:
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
        for x in p["variant_violations"]:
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


EXIT_HELP = ("exit codes: 0 = all pairs ran (read the report: differences and violations may be present); "
             "3 = INCOMPLETE (for example the isolation preflight failed and nothing was launched); "
             "2 = refused before running (not a first-party fixture, bad option). No exit code means safe, "
             "and none authorizes installation.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="uvp_deeper", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="Run a first-party fixture's paired scenarios in the sandbox", epilog=EXIT_HELP)
    r.add_argument("fixture_dir", type=Path)
    r.add_argument("--image", default=DEFAULT_IMAGE, help="local Docker image (never pulled)")
    r.add_argument("--timeout", type=float, default=DEFAULT_RUN_TIMEOUT, help="time limit per fixture run, seconds")
    r.add_argument("--pairs", default=None, help="comma-separated pair ids (default: all)")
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
    return EXIT_COMPLETE if report["status"] == "COMPLETE" else EXIT_INCOMPLETE


if __name__ == "__main__":
    sys.exit(main())
