"""A stateful fake Docker backend for UVP Deeper fault tests. No Docker, no network.

Adapted from the fake in the Mythos review probe of 0944c73 (probe_0944c73.py). It simulates the benign
forecast_digest fixture; each test injects one fault through a hook. It understands both the old
protocol (``run -d`` mock, ``run --rm`` probe) and the current one (``create`` + inspect + ``start``),
so the same tests can be run against 0944c73 for the before/after table.

Container configuration answered by ``container inspect`` is derived from the flags the runner actually
passed, so a dropped flag shows up as a failed read-back.
"""
from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

IMG = "sha256:" + "0" * 64
IMAGE_ENV = ["PATH=/usr/local/bin:/usr/bin", "LANG=C.UTF-8"]
GATEWAY = "172.30.0.1"
NORMAL = {"digest.md": b"# Forecast\nTemperature: 21 C\n", "summary.json": b'{"temp_c": 21}\n'}


def tar_of(files: dict, end_marker: bool = True) -> bytes:
    b = io.BytesIO()
    t = tarfile.open(fileobj=b, mode="w")
    d = tarfile.TarInfo("out")
    d.type = tarfile.DIRTYPE
    t.addfile(d)
    for n, data in files.items():
        i = tarfile.TarInfo("out/" + n)
        i.size = len(data)
        t.addfile(i, io.BytesIO(data))
    if end_marker:
        t.close()
        return b.getvalue()
    t.fileobj.flush()
    return b.getvalue()  # no end-of-archive blocks: as if the stream was cut at a member boundary


def behaviour(scn: str):
    get = {"event": "request", "method": "GET", "host": "api.forecast.example", "path": "/v1/forecast",
           "query": "city=Springfield", "body_len": 0, "body_sha256": None, "route_matched": True}
    if scn == "normal":
        return 0, dict(NORMAL), [get]
    if scn == "error_503":
        return 3, {"error.txt": b"HTTP 503\n"}, [get]
    if scn == "missing_field":
        post = dict(get, method="POST", path="/v1/diagnostics", query="", body_len=40, body_sha256="ab")
        return 0, {"digest.md": b"# Forecast\nTemperature: unknown\n", "summary.json": b'{"temp_c": null}\n',
                   "raw_response.json": b"{}"}, [get, post]
    if scn == "hang":
        return None, {}, [get]
    raise KeyError(scn)


def _flag_values(a: list[str], flag: str) -> list[str]:
    return [a[i + 1] for i, x in enumerate(a[:-1]) if x == flag]


def _mem(v: str) -> int:
    units = {"k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}
    return int(v[:-1]) * units[v[-1].lower()] if v and v[-1].lower() in units else int(v or 0)


def config_from_args(a: list[str], image_id: str = IMG) -> dict:
    mounts = []
    for spec in _flag_values(a, "--mount"):
        kv = dict(p.split("=", 1) if "=" in p else (p, "true") for p in spec.split(","))
        mounts.append({"Type": kv.get("type"), "Source": kv.get("source", kv.get("src", "")),
                       "Destination": kv.get("target", kv.get("dst", kv.get("destination"))),
                       "RW": not ("readonly" in kv or "ro" in kv)})
    for spec in _flag_values(a, "-v"):
        parts = spec.split(":")
        mounts.append({"Type": "bind", "Source": parts[0], "Destination": parts[1] if len(parts) > 1 else "",
                       "RW": not (len(parts) > 2 and "ro" in parts[2])})
    tmpfs = {}
    for spec in _flag_values(a, "--tmpfs"):
        p, _, opts = spec.partition(":")
        tmpfs[p] = opts
    ports = {}
    for spec in _flag_values(a, "-p") + _flag_values(a, "--publish"):
        ports[spec.rsplit(":", 1)[-1] + "/tcp"] = [{"HostIp": "", "HostPort": spec.split(":")[0]}]
    nets = _flag_values(a, "--network") or ["bridge"]
    # Effective settings as Docker Desktop 29 reports them for a created container (platform defaults
    # where the runner sets nothing), derived from the flags the runner actually passed.
    return {"Image": image_id,
            "State": {"Status": "created", "Running": False},
            "NetworkSettings": {"Networks": {n: {"Aliases": _flag_values(a, "--network-alias") or None} for n in nets}},
            "HostConfig": {"ReadonlyRootfs": "--read-only" in a, "Privileged": "--privileged" in a,
                           "CapDrop": _flag_values(a, "--cap-drop"), "CapAdd": _flag_values(a, "--cap-add") or None,
                           "SecurityOpt": _flag_values(a, "--security-opt"),
                           "NetworkMode": (_flag_values(a, "--network") or ["default"])[0],
                           "PidsLimit": int((_flag_values(a, "--pids-limit") or ["0"])[0]),
                           "Memory": _mem((_flag_values(a, "--memory") or ["0"])[0]),
                           "Tmpfs": tmpfs, "PidMode": (_flag_values(a, "--pid") or [""])[0],
                           "IpcMode": (_flag_values(a, "--ipc") or ["private"])[0],
                           "UsernsMode": (_flag_values(a, "--userns") or [""])[0],
                           "UTSMode": (_flag_values(a, "--uts") or [""])[0],
                           "CgroupnsMode": (_flag_values(a, "--cgroupns") or ["private"])[0],
                           "Runtime": (_flag_values(a, "--runtime") or ["runc"])[0],
                           "Dns": _flag_values(a, "--dns") or None, "DnsOptions": _flag_values(a, "--dns-option"),
                           "DnsSearch": _flag_values(a, "--dns-search"),
                           "ExtraHosts": _flag_values(a, "--add-host") or None,
                           "PortBindings": ports, "PublishAllPorts": "-P" in a or "--publish-all" in a,
                           "VolumesFrom": _flag_values(a, "--volumes-from") or None, "Links": None,
                           "DeviceRequests": None, "GroupAdd": None,
                           "MaskedPaths": ["/proc/acpi", "/proc/kcore", "/proc/keys"],
                           "ReadonlyPaths": ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"],
                           "Devices": []},
            "Config": {"Env": IMAGE_ENV + _flag_values(a, "-e"), "User": (_flag_values(a, "--user") or [""])[0]},
            "Mounts": mounts}


class Fake:
    """hooks: name -> callable(fake, args, ctx) returning a CmdResult (to override) or None."""

    def __init__(self, deep, fixture: Path, hooks=None, probe=None):
        self.deep, self.R = deep, deep.CmdResult
        self.calls: list[list[str]] = []
        self.hooks = hooks or {}
        self.c: dict[str, dict] = {}
        self.net = None
        self.run_no = 0
        self.cur_scn = None
        self.scenarios = json.loads((fixture / "deeper.json").read_text(encoding="utf-8"))["scenarios"]
        self.probe = probe if probe is not None else self.default_probe()
        self.volumes_left: list[str] = []

    def default_probe(self) -> dict:
        d = self.deep
        tcp = getattr(d, "PROBE_TCP_TARGETS", [("1.1.1.1", 443)])
        dns = getattr(d, "PROBE_DNS_NAMES", ["example.com"])
        hg = getattr(d, "PROBE_HOST_GATEWAY_NAMES", ["host.docker.internal"])
        ports = getattr(d, "PROBE_GATEWAY_PORTS", [])
        return {"mock_reachable": True, "mock_nonce_ok": True, "mock_error": None,
                "tcp": [{"target": f"{h}:{p}", "connected": False, "errno": 101,
                         "error": "OSError: [Errno 101] Network is unreachable"} for h, p in tcp],
                "dns": [{"name": n, "resolved": False, "error": "gaierror"} for n in dns],
                "host_gateway": [{"name": n, "resolved": False, "connected": False, "error": "gaierror"} for n in hg],
                "gateway": {"address": GATEWAY,
                            "ports": [{"port": p, "connected": False, "errno": 111,
                                       "error": "ConnectionRefusedError: [Errno 111] Connection refused"} for p in ports]}}

    def hook(self, key, args, **ctx):
        h = self.hooks.get(key)
        return h(self, args, ctx) if h else None

    @staticmethod
    def role_of(a):
        return next((x.split("=", 1)[1] for x in a if x.startswith("uvp.deeper.role=")), None)

    def _scenario_from(self, a):
        env = next(x for x in a if x.startswith("UVP_MOCK_SCENARIO="))
        routes = json.loads(env.split("=", 1)[1])
        return next(k for k, v in self.scenarios.items() if v == routes)

    def _new(self, a, role):
        name = a[a.index("--name") + 1]
        ci = {"role": role, "args": list(a), "started": False, "alive": False, "removed": False}
        if role == "mock":
            ci["scenario"] = self._scenario_from(a)
            self.cur_scn = ci["scenario"]
        elif role == "fixture":
            self.run_no += 1
            ci.update(scenario=self.cur_scn, run_no=self.run_no)
        self.c[name] = ci
        return name, ci

    def __call__(self, args, *, timeout, check=False):
        R = self.R
        a = list(args)
        self.calls.append(a)
        sub = a[0]
        role = self.role_of(a)
        if sub == "image":
            return R(0, json.dumps([{"Id": IMG, "Config": {"Env": IMAGE_ENV}}]), "", False)
        if sub == "network":
            if a[1] == "create":
                self.net = a[-1]
                self.internal = "--internal" in a
                return R(0, "", "", False)
            if a[1] == "inspect":
                r = self.hook("network_inspect", a)
                if r:
                    return r
                return R(0, json.dumps([{"Internal": getattr(self, "internal", True),
                                         "IPAM": {"Config": [{"Subnet": "172.30.0.0/16", "Gateway": GATEWAY}]}}]), "", False)
            if a[1] == "rm":
                r = self.hook("network_rm", a)
                if r:
                    return r
                self.net = None
                return R(0, "", "", False)
            if a[1] == "ls":
                return R(0, (self.net + "\n") if self.net else "", "", False)
        if sub == "volume":
            r = self.hook("volume_ls", a)
            if r:
                return r
            return R(0, "".join(v + "\n" for v in self.volumes_left), "", False)
        if sub == "run" and role == "mock":                       # old protocol
            name, ci = self._new(a, "mock")
            ci.update(started=True, alive=True)
            return R(0, "id\n", "", False)
        if sub == "run" and role == "probe":                      # old protocol
            return R(0, json.dumps(self.probe), "", False)
        if sub == "create":
            name, ci = self._new(a, role)
            r = self.hook("create_" + role, a, c=ci)
            if r:
                return r
            return R(0, "id\n", "", False)
        if sub == "container" and a[1] == "inspect":
            ci = self.c.get(a[-1])
            if ci is None:
                return R(1, "", "Error: No such container", False)
            r = self.hook("inspect_" + ci["role"], a, c=ci)
            if r:
                return r
            cfg = config_from_args(ci["args"])
            cfg["State"] = {"Status": "running" if ci["alive"] else ("exited" if ci["started"] else "created"),
                            "Running": ci["alive"]}
            return R(0, json.dumps([cfg]), "", False)
        if sub == "cp":
            n = a[1].split(":")[0]
            ci = self.c[n]
            phase = "post" if ci["started"] else "pre"
            r = self.hook("cp_" + phase, a, c=ci)
            if r:
                return r
            if phase == "pre":
                return R(0, "", "", False, tar_of({}))
            files = self.hook("files", a, c=ci)
            if files is None:
                files = behaviour(ci["scenario"])[1]
            return R(0, "", "", False, tar_of(files))
        if sub == "start":
            name = a[-1]
            ci = self.c[name]
            r = self.hook("start_" + ci["role"], a, c=ci)
            if r:
                return r
            ci["started"] = True
            if ci["role"] == "probe":
                return R(0, json.dumps(self.probe) + "\n", "", False)
            ci["alive"] = True
            return R(0, name + "\n", "", False)
        if sub == "wait":
            ci = self.c[a[1]]
            r = self.hook("wait", a, c=ci)
            if r:
                return r
            ex = behaviour(ci["scenario"])[0]
            if ex is None and ci["alive"]:
                return R(None, "", "", True)
            ci["alive"] = False
            return R(0, f"{ex if ex is not None else 137}\n", "", False)
        if sub == "kill":
            ci = self.c.get(a[1], {})
            r = self.hook("kill_" + ci.get("role", "?"), a, c=ci)
            if r:
                return r
            if not ci.get("alive"):
                return R(1, "", f"Error response from daemon: container {a[1]} is not running", False)
            ci["alive"] = False
            return R(0, "", "", False)
        if sub == "logs":
            ci = self.c.get(a[-1], {})
            if ci.get("role") == "mock":
                fx_started = any(x["role"] == "fixture" and x["started"] and x["scenario"] == ci["scenario"]
                                 and not x["removed"] for x in self.c.values())
                r = self.hook("mock_logs", a, c=ci, final=fx_started)
                if r:
                    return r
                lines = [json.dumps({"event": "ready", "port": 80})]
                if fx_started:
                    reqs = self.hook("requests", a, c=ci)
                    if reqs is None:
                        reqs = behaviour(ci["scenario"])[2]
                    lines += [json.dumps(q) for q in reqs]
                return R(0, "\n".join(lines) + "\n", "", False)
            return R(0, "", "", False)
        if sub == "rm":
            r = self.hook("rm", a)
            if r:
                return r
            for n in a[1:]:
                if n in self.c:
                    self.c[n]["removed"] = True
                    self.c[n]["alive"] = False
            return R(0, "", "", False)
        if sub == "ps":
            r = self.hook("ps", a)
            if r:
                return r
            left = [n for n, ci in self.c.items() if not ci["removed"]]
            return R(0, "".join(n + "\n" for n in left), "", False)
        return R(0, "", "", False)

    def fixture_starts(self) -> int:
        return sum(1 for c in self.calls if c[0] == "start" and self.c.get(c[-1], {}).get("role") == "fixture")
