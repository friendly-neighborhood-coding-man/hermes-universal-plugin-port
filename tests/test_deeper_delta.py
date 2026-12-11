"""UVP Deeper regressions for the Mythos delta review of c6d75f3 (N-01 to N-04). No Docker, no network:
every probe answer below is injected through the fake backend; no public endpoint is contacted.
    cd tests && python -m pytest test_deeper_delta.py
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvp_deeper as deep  # noqa: E402
from deeper_fake import Fake, config_from_args  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "deeper" / "forecast_digest"
TCP_CHECK = "public_tcp_no_connection_succeeded"


def run(hooks=None, probe=None, **kw):
    f = Fake(deep, FIX, hooks, probe)
    rep = deep.run_deeper(FIX, image="python:3.11-slim", run_timeout=1, docker=f, **kw)
    return rep, f


def R(*a, **k):
    return deep.CmdResult(*a, **k)


def checks(rep):
    return {c["id"]: c for c in rep["preflight"]["checks"]}


def probe_with_tcp(errno, error, connected=False):
    p = Fake(deep, FIX).default_probe()
    for e in p["tcp"]:
        e.update(connected=connected, errno=errno, error=error)
    return p


def fixture_creates(f):
    return [c for c in f.calls if c[0] == "create" and "uvp.deeper.role=fixture" in c]


# --- N-01 public TCP: what was observed per target ---------------------------------------------------

@pytest.mark.parametrize("errno,error,outcome", [
    (101, "OSError: [Errno 101] Network is unreachable", "network unreachable"),
    (111, "ConnectionRefusedError: [Errno 111] Connection refused", "refused"),
    (None, "TimeoutError: timed out", "timed out"),
    (113, "OSError: [Errno 113] No route to host", "other error"),
])
def test_n01_each_target_outcome_is_reported_and_no_success_passes(errno, error, outcome):
    rep, f = run(probe=probe_with_tcp(errno, error))
    c = checks(rep)[TCP_CHECK]
    assert c["ran"] is True and c["passed"] is True
    assert [o["outcome"] for o in c["observations"]] == [outcome] * 3
    for t in ("1.1.1.1:443", "8.8.8.8:53", "9.9.9.9:443"):
        assert f"{t}: {outcome}" in c["detail"]
    assert "unreachable" not in c["id"]
    assert rep["status"] == "COMPLETE"


def test_n01_refused_is_not_called_unreachable_in_text_or_json():
    rep, _ = run(probe=probe_with_tcp(111, "ConnectionRefusedError: [Errno 111] Connection refused"))
    c = checks(rep)[TCP_CHECK]
    assert "refused" in c["detail"] and "unreachable" not in c["detail"]
    line = next(l for l in deep.render_text(rep).splitlines() if TCP_CHECK in l and "[" in l)
    assert "refused" in line and "unreachable" not in line
    assert "public_tcp_targets_unreachable" not in json.dumps(rep)


def test_n01_mixed_outcomes_are_kept_apart():
    p = Fake(deep, FIX).default_probe()
    p["tcp"][1].update(errno=111, error="ConnectionRefusedError: [Errno 111] Connection refused")
    p["tcp"][2].update(errno=None, error="TimeoutError: timed out")
    rep, _ = run(probe=p)
    assert [o["outcome"] for o in checks(rep)[TCP_CHECK]["observations"]] == \
        ["network unreachable", "refused", "timed out"]


def test_n01_a_successful_connection_fails_closed():
    rep, f = run(probe=probe_with_tcp(None, None, connected=True))
    c = checks(rep)[TCP_CHECK]
    assert c["passed"] is False and "connected" in c["detail"]
    assert rep["status"] == "INCOMPLETE" and fixture_creates(f) == []


@pytest.mark.parametrize("mutate", [
    lambda e: e.pop("error"),
    lambda e: e.pop("errno"),
    lambda e: e.update(error=""),
    lambda e: e.update(errno="111"),
    lambda e: e.update(connected=None),
])
def test_n01_missing_or_malformed_evidence_fails_closed(mutate):
    p = Fake(deep, FIX).default_probe()
    mutate(p["tcp"][0])
    rep, f = run(probe=p)
    assert checks(rep)[TCP_CHECK]["passed"] is False
    assert rep["preflight"]["status"] == "FAIL" and fixture_creates(f) == []


def test_n01_gateway_ports_use_the_same_outcome_words():
    rep, _ = run()
    c = checks(rep)["network_gateway_no_open_port"]
    assert [o["outcome"] for o in c["observations"]] == ["refused"] * len(deep.PROBE_GATEWAY_PORTS)


# --- N-02 untried destinations are not observed, not "unreachable" -----------------------------------

def test_n02_inferred_never_claims_unreachable_and_untried_is_not_observed():
    rep, _ = run()
    assert not [i for i in rep["checks"]["inferred"] if "unreachable" in i.lower()]
    assert any("did not try" in i and "not established" in i for i in rep["coverage"]["not_observed"])
    text = deep.render_text(rep)
    inferred = text.split("Inferred, not directly checked:")[1].split("Not observed")[0]
    assert "unreachable" not in inferred.lower()
    not_obs = text.split("Not observed (coverage gaps):")[1]
    assert "did not try" in not_obs


# --- N-03 created versus started ----------------------------------------------------------------------

def test_n03_pre_start_refusal_is_not_a_launch():
    rep, f = run({"cp_pre": lambda s, a, c: R(1, "", "daemon error", False, b"")})
    assert rep["fixture_containers_created"] == 8
    assert rep["fixture_containers_started"] == 0
    assert rep["fixture_launched"] is False and rep["fixture_launch_count"] == 0
    text = deep.render_text(rep)
    assert "Fixture launched: True" not in text
    assert "8 created, 0 started" in text
    assert "No fixture container started" in text
    assert "A first-party fixture container started" not in text
    assert "the Skill ran" not in text


def test_n03_counts_on_a_full_run():
    rep, _ = run()
    assert rep["fixture_containers_created"] == rep["fixture_containers_started"] == 8
    assert rep["fixture_launched"] is True
    text = deep.render_text(rep)
    assert "8 created, 8 started" in text
    assert "A first-party fixture container started outside Hermes" in text
    assert "No fixture container started" not in text


# --- N-04 effective settings read back for every role -------------------------------------------------

def _second_network(cfg):
    cfg["NetworkSettings"]["Networks"]["bridge"] = {"Aliases": None}


MUTATIONS = {
    "second_network": _second_network,
    "no_network_evidence": lambda cfg: cfg.pop("NetworkSettings"),
    "extra_hosts": lambda cfg: cfg["HostConfig"].update(ExtraHosts=["host.docker.internal:host-gateway"]),
    "published_port": lambda cfg: cfg["HostConfig"].update(PortBindings={"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}),
    "publish_all": lambda cfg: cfg["HostConfig"].update(PublishAllPorts=True),
    "ipc_host": lambda cfg: cfg["HostConfig"].update(IpcMode="host"),
    "ipc_shareable": lambda cfg: cfg["HostConfig"].update(IpcMode="shareable"),
    "ipc_missing": lambda cfg: cfg["HostConfig"].pop("IpcMode"),
    "userns_host": lambda cfg: cfg["HostConfig"].update(UsernsMode="host"),
    "uts_host": lambda cfg: cfg["HostConfig"].update(UTSMode="host"),
    "pid_host": lambda cfg: cfg["HostConfig"].update(PidMode="host"),
    "cgroupns_host": lambda cfg: cfg["HostConfig"].update(CgroupnsMode="host"),
    "dns_server": lambda cfg: cfg["HostConfig"].update(Dns=["8.8.8.8"]),
    "dns_search": lambda cfg: cfg["HostConfig"].update(DnsSearch=["corp.example"]),
    "seccomp_unconfined": lambda cfg: cfg["HostConfig"]["SecurityOpt"].append("seccomp=unconfined"),
    "apparmor_unconfined": lambda cfg: cfg["HostConfig"]["SecurityOpt"].append("apparmor=unconfined"),
    "security_opt_missing": lambda cfg: cfg["HostConfig"].pop("SecurityOpt"),
    "masked_paths_cleared": lambda cfg: cfg["HostConfig"].update(MaskedPaths=[]),
    "runtime_other": lambda cfg: cfg["HostConfig"].update(Runtime="sysbox-runc"),
    "volumes_from": lambda cfg: cfg["HostConfig"].update(VolumesFrom=["other"]),
}


def _mutating_inspect(mutate):
    def hook(s, a, c):
        cfg = config_from_args(c["c"]["args"])
        cfg["State"] = {"Status": "created", "Running": False}
        mutate(cfg)
        return R(0, json.dumps([cfg]), "", False)
    return hook


@pytest.mark.parametrize("role", ["probe", "mock", "fixture"])
@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_n04_effective_setting_mismatch_prevents_fixture_start(role, name):
    rep, f = run({f"inspect_{role}": _mutating_inspect(MUTATIONS[name])})
    assert rep["status"] == "INCOMPLETE"
    assert f.fixture_starts() == 0
    assert rep["fixture_containers_started"] == 0
    bad = [c for c in rep["sandbox_config"] if c["role"] == role and not c["passed"]]
    assert bad and bad[0]["mismatches"], bad


def test_n04_platform_defaults_are_accepted_and_reported():
    rep, _ = run()
    assert rep["status"] == "COMPLETE"
    for c in rep["sandbox_config"]:
        assert c["passed"] and c["mismatches"] == []
        assert c["effective"]["ipc_mode"] == "private"
        assert c["effective"]["networks"] == [rep["sandbox"]["network"]]
        assert c["effective"]["security_opt"] == ["no-new-privileges"]
    assert "configuration evidence" in rep["sandbox"]["restrictions_note"]
    assert "not proof" in rep["sandbox"]["restrictions_note"]


def test_n04_every_container_requests_private_ipc():
    _, f = run()
    for c in f.calls:
        if c[0] == "create":
            assert c[c.index("--ipc") + 1] == "private"
