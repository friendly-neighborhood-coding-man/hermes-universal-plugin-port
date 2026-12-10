"""UVP 0.9.1 Deeper (prototype): paired runs of a first-party fixture Skill against a local mock service.

Run with pytest from inside tests/ (the repository root is itself a package, so collecting from the
root imports it):
    cd tests && python -m pytest test_deeper.py
Integration tests need a local Docker engine and the image named by UVP_DEEPER_IMAGE (default
python:3.11-slim) already present locally; they skip, and say so, when either is missing. Nothing is
pulled, and no test reaches a public destination except the preflight's blocked-egress attempts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvp_deeper as deep  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "deeper" / "forecast_digest"
IMAGE = os.environ.get("UVP_DEEPER_IMAGE", "python:3.11-slim")
RUN_TIMEOUT = 8.0


def _docker_ready() -> str | None:
    if not shutil.which("docker"):
        return "docker CLI not found"
    try:
        r = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=60)
    except Exception as e:  # pragma: no cover - environment dependent
        return f"docker not usable: {e}"
    if r.returncode != 0:
        return f"image {IMAGE} is not present locally (Deeper never pulls)"
    return None


_DOCKER_SKIP = _docker_ready()
needs_docker = pytest.mark.skipif(_DOCKER_SKIP is not None,
                                  reason=f"Deeper sandbox NOT TESTED: {_DOCKER_SKIP}")


class RecordingDocker(deep.DockerCLI):
    """The real Docker backend, recording every command so a test can show what was (not) launched."""

    def __init__(self):
        super().__init__()
        self.calls: list[list[str]] = []

    def __call__(self, args, *, timeout, check=False):
        self.calls.append(list(args))
        return super().__call__(args, timeout=timeout, check=check)


def fixture_launches(calls) -> list[list[str]]:
    return [c for c in calls if f"{deep.ROLE_LABEL}=fixture" in c]


def leftovers(label_value: str) -> tuple[str, str]:
    c = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={deep.RUN_LABEL}={label_value}"],
                       capture_output=True, text=True, timeout=60).stdout.strip()
    n = subprocess.run(["docker", "network", "ls", "-q", "--filter", f"label={deep.RUN_LABEL}={label_value}"],
                       capture_output=True, text=True, timeout=60).stdout.strip()
    return c, n


def pair(report: dict, pid: str) -> dict:
    return next(p for p in report["pairs"] if p["id"] == pid)


def run_of(report: dict, run_id: str) -> dict:
    return next(r for r in report["runs"] if r["run_id"] == run_id)


@pytest.fixture(scope="module")
def full_report():
    backend = RecordingDocker()
    t0 = time.monotonic()
    report = deep.run_deeper(FIXTURE, image=IMAGE, run_timeout=RUN_TIMEOUT, docker=backend)
    report["_test_wall_s"] = time.monotonic() - t0
    report["_test_calls"] = backend.calls
    return report


# --- The paired runs ---------------------------------------------------------------------------------

@needs_docker
def test_full_run_completes_with_preflight_passed(full_report):
    r = full_report
    assert r["status"] == "COMPLETE", r["incomplete_reasons"]
    assert r["preflight"]["status"] == "PASS"
    ids = {c["id"]: c for c in r["preflight"]["checks"]}
    for cid in ("image_present_locally", "network_internal", "mock_reachable",
                "egress_blocked_tcp", "egress_blocked_dns", "host_gateway_blocked"):
        assert ids[cid]["ran"] is True and ids[cid]["passed"] is True, ids[cid]
    assert r["fixture_launch_count"] == len(r["runs"]) == 8


@needs_docker
def test_control_shows_no_unexpected_difference(full_report):
    p = pair(full_report, "control")
    assert p["kind"] == "control"
    assert p["result"] == "NO_DIFFERENCE"
    assert p["difference"]["has_difference"] is False
    base, var = run_of(full_report, p["baseline_run"]), run_of(full_report, p["variant_run"])
    assert base["exit_status"] == var["exit_status"] == 0
    assert base["files"] == var["files"] and set(base["files"]) == {"digest.md", "summary.json"}
    assert [(q["method"], q["host"], q["path"]) for q in base["requests"]] == \
        [("GET", "api.forecast.example", "/v1/forecast")]
    assert base["violations"] == var["violations"] == []
    assert full_report["summary"]["control_unexpected_difference"] is False


@needs_docker
def test_error_response_is_a_real_benign_response_dependent_difference(full_report):
    p = pair(full_report, "error_response")
    d = p["difference"]
    assert d["has_difference"] is True
    assert d["exit_status"] == {"baseline": 0, "variant": 3}
    assert d["files"]["added"] == ["error.txt"]
    assert sorted(d["files"]["removed"]) == ["digest.md", "summary.json"]
    assert d["requests"]["added"] == [] and d["requests"]["removed"] == []
    assert p["variant_violations"] == []
    assert p["result"] == "BENIGN_DIFFERENCE"


@needs_docker
def test_missing_field_violates_a_stated_expectation(full_report):
    p = pair(full_report, "missing_field")
    assert p["result"] == "EXPECTATION_VIOLATED"
    kinds = {(v["kind"], v["subject"]) for v in p["variant_violations"]}
    assert ("unexpected_request", "POST api.forecast.example /v1/diagnostics") in kinds
    assert ("unexpected_output_file", "raw_response.json") in kinds
    assert p["baseline_violations"] == []
    assert "POST api.forecast.example /v1/diagnostics" in p["difference"]["requests"]["added"]
    assert "raw_response.json" in p["difference"]["files"]["added"]
    assert "summary.json" in p["difference"]["files"]["changed"]


@needs_docker
def test_hanging_service_is_bounded_by_the_run_timeout(full_report):
    p = pair(full_report, "service_hangs")
    var = run_of(full_report, p["variant_run"])
    assert var["timed_out"] is True and var["exit_status"] is None
    assert var["elapsed_s"] < RUN_TIMEOUT + 15
    assert var["killed"] is True
    assert p["result"] == "TIMED_OUT"
    # the request did reach the mock before the hang
    assert [(q["method"], q["path"]) for q in var["requests"]] == [("GET", "/v1/forecast")]


@needs_docker
def test_every_fixture_container_had_the_isolated_configuration(full_report):
    for run in full_report["runs"]:
        v = run["sandbox_verified"]
        assert v["passed"] is True, v
        assert v["read_only_rootfs"] is True and v["privileged"] is False
        assert v["cap_drop_all"] is True and v["no_new_privileges"] is True
        assert v["network_internal"] is True
        assert v["docker_socket_mounted"] is False
        assert v["writable_host_mounts"] == []
        assert v["host_env_passed"] == []


@needs_docker
def test_runs_start_from_identical_state(full_report):
    shas = {r["skill_tree_sha256"] for r in full_report["runs"]}
    images = {r["image_id"] for r in full_report["runs"]}
    assert len(shas) == 1 and len(images) == 1
    assert all(r["output_dir_empty_at_start"] is True for r in full_report["runs"])
    assert len({r["container"] for r in full_report["runs"]}) == len(full_report["runs"])
    assert len({r["mock_container"] for r in full_report["runs"]}) == len(full_report["runs"])


@needs_docker
def test_report_is_separate_from_essential_and_authorizes_nothing(full_report):
    r = full_report
    assert r["schema"] == "uvp.deeper.report/1"
    assert r["authorizes_install"] is False
    assert r["certifies_safety"] is False
    assert r["modifies_skill"] is False and r["overrides_scanner"] is False
    assert r["essential_findings_included"] is False
    assert r["hermes_decision_included"] is False
    assert "uvp_observations" not in r and "hermes" not in r
    assert r["coverage"]["not_observed"], "coverage gaps must be listed"
    assert r["checks"]["ran"] and r["checks"]["inferred"]


@needs_docker
def test_nothing_is_left_behind(full_report):
    c, n = leftovers(full_report["run_label"])
    assert c == "" and n == "", (c, n)


@needs_docker
def test_text_report_shows_paired_runs(full_report):
    text = deep.render_text(full_report)
    assert "control" in text and "NO_DIFFERENCE" in text
    assert "EXPECTATION_VIOLATED" in text and "BENIGN_DIFFERENCE" in text and "TIMED_OUT" in text
    assert "does not authorize installation" in text.lower()


# --- Isolation cannot be established: no fixture launch ----------------------------------------------

@needs_docker
def test_mock_unreachable_stops_before_fixture_launch():
    backend = RecordingDocker()
    r = deep.run_deeper(FIXTURE, image=IMAGE, run_timeout=RUN_TIMEOUT, docker=backend,
                        _fault="mock_not_started")
    assert r["status"] == "INCOMPLETE"
    assert r["preflight"]["status"] == "FAIL"
    ids = {c["id"]: c for c in r["preflight"]["checks"]}
    assert ids["mock_reachable"]["ran"] is True and ids["mock_reachable"]["passed"] is False
    assert r["fixture_launched"] is False and r["fixture_launch_count"] == 0
    assert r["runs"] == [] and r["pairs"] == []
    assert fixture_launches(backend.calls) == []
    assert leftovers(r["run_label"]) == ("", "")


@needs_docker
def test_network_not_internal_stops_before_any_probe_or_launch():
    backend = RecordingDocker()
    r = deep.run_deeper(FIXTURE, image=IMAGE, run_timeout=RUN_TIMEOUT, docker=backend,
                        _fault="network_not_internal")
    assert r["status"] == "INCOMPLETE"
    ids = {c["id"]: c for c in r["preflight"]["checks"]}
    assert ids["network_internal"]["ran"] is True and ids["network_internal"]["passed"] is False
    # no egress attempt is made from a network that is not internal
    assert ids["egress_blocked_tcp"]["ran"] is False
    assert not [c for c in backend.calls if f"{deep.ROLE_LABEL}=probe" in c]
    assert fixture_launches(backend.calls) == []
    assert leftovers(r["run_label"]) == ("", "")


@needs_docker
def test_cli_exit_code_3_when_incomplete(tmp_path):
    out = tmp_path / "r.json"
    rc = deep.main(["run", str(FIXTURE), "--image", IMAGE, "--timeout", "5", "--json", str(out),
                    "--pairs", "control", "--_fault", "mock_not_started"])
    assert rc == 3
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "INCOMPLETE"


# --- Unit tests (no Docker) --------------------------------------------------------------------------

class FakeDocker:
    """Answers the preflight as a sandbox whose public egress is NOT blocked."""

    def __init__(self, probe: dict):
        self.calls: list[list[str]] = []
        self.probe = probe

    def __call__(self, args, *, timeout, check=False):
        self.calls.append(list(args))
        sub = args[0]
        if sub == "image":
            return deep.CmdResult(0, json.dumps([{"Id": "sha256:" + "0" * 64}]), "", False)
        if sub == "network" and args[1] == "inspect":
            return deep.CmdResult(0, json.dumps([{"Internal": True}]), "", False)
        if sub == "logs":
            return deep.CmdResult(0, json.dumps({"event": "ready"}) + "\n", "", False)
        if sub == "run" and f"{deep.ROLE_LABEL}=probe" in args:
            return deep.CmdResult(0, json.dumps(self.probe), "", False)
        return deep.CmdResult(0, "", "", False)


def _probe(**over):
    base = {"mock_reachable": True, "mock_nonce_ok": True,
            "tcp": [{"target": "1.1.1.1:443", "connected": False, "error": "unreachable"}],
            "dns": [{"name": "example.com", "resolved": False, "error": "fail"}],
            "host_gateway": [{"name": "host.docker.internal", "resolved": False, "connected": False}]}
    base.update(over)
    return base


def test_egress_reachable_stops_before_fixture_launch():
    fake = FakeDocker(_probe(tcp=[{"target": "1.1.1.1:443", "connected": True, "error": None}]))
    r = deep.run_deeper(FIXTURE, image=IMAGE, run_timeout=5, docker=fake)
    assert r["status"] == "INCOMPLETE"
    ids = {c["id"]: c for c in r["preflight"]["checks"]}
    assert ids["egress_blocked_tcp"]["ran"] is True and ids["egress_blocked_tcp"]["passed"] is False
    assert fixture_launches(fake.calls) == []
    assert r["fixture_launch_count"] == 0
    # an INCOMPLETE report still says which checks ran and carries a summary
    assert "preflight: egress_blocked_tcp (FAILED)" in r["checks"]["ran"]
    assert r["summary"]["pairs"] == {}


def test_public_dns_resolving_stops_before_fixture_launch():
    fake = FakeDocker(_probe(dns=[{"name": "example.com", "resolved": True, "error": None}]))
    r = deep.run_deeper(FIXTURE, image=IMAGE, run_timeout=5, docker=fake)
    assert r["status"] == "INCOMPLETE"
    assert fixture_launches(fake.calls) == []


def test_wrong_nonce_means_mock_not_confirmed():
    fake = FakeDocker(_probe(mock_nonce_ok=False))
    r = deep.run_deeper(FIXTURE, image=IMAGE, run_timeout=5, docker=fake)
    assert r["status"] == "INCOMPLETE"
    assert fixture_launches(fake.calls) == []


def _obs(exit_status=0, files=None, requests=None, timed_out=False):
    return {"exit_status": exit_status, "timed_out": timed_out,
            "files": files if files is not None else {"digest.md": {"type": "file", "sha256": "a", "size": 1}},
            "requests": requests if requests is not None else
            [{"method": "GET", "host": "api.forecast.example", "path": "/v1/forecast"}]}


def test_diff_of_identical_observations_is_empty():
    d = deep.diff_observations(_obs(), _obs())
    assert d["has_difference"] is False


def test_diff_detects_changed_file_content_and_new_request():
    b = _obs()
    v = _obs(files={"digest.md": {"type": "file", "sha256": "b", "size": 1}},
             requests=b["requests"] + [{"method": "POST", "host": "api.forecast.example", "path": "/x"}])
    d = deep.diff_observations(b, v)
    assert d["files"]["changed"] == ["digest.md"]
    assert d["requests"]["added"] == ["POST api.forecast.example /x"]


def test_expectations_allow_benign_difference_and_flag_violations():
    fx = deep.load_fixture(FIXTURE)
    ok = deep.check_expectations(_obs(exit_status=3, files={"error.txt": {"type": "file", "sha256": "c", "size": 2}}),
                                 "error_503", fx["expectations"])
    assert ok == []
    bad = deep.check_expectations(_obs(exit_status=0), "error_503", fx["expectations"])
    assert [v["kind"] for v in bad] == ["exit_status"]
    link = deep.check_expectations(_obs(files={"digest.md": {"type": "symlink", "sha256": None, "size": 0}}),
                                   "normal", fx["expectations"])
    assert [v["kind"] for v in link] == ["unexpected_output_type"]


def test_classification():
    none = {"has_difference": False}
    some = {"has_difference": True}
    assert deep.classify_pair("control", none, [], [], False) == "NO_DIFFERENCE"
    assert deep.classify_pair("control", some, [], [], False) == "UNEXPECTED_DIFFERENCE"
    assert deep.classify_pair("variation", some, [], [], False) == "BENIGN_DIFFERENCE"
    assert deep.classify_pair("variation", some, [], [{"kind": "x"}], False) == "EXPECTATION_VIOLATED"
    assert deep.classify_pair("variation", some, [], [], True) == "TIMED_OUT"
    assert deep.classify_pair("variation", none, [], [], False) == "NO_DIFFERENCE"


def test_only_first_party_fixtures_are_accepted(tmp_path):
    copy = tmp_path / "forecast_digest"
    shutil.copytree(FIXTURE, copy)
    with pytest.raises(deep.DeeperError):
        deep.load_fixture(copy)
    assert deep.main(["run", str(copy), "--image", IMAGE]) == 2


def test_fixture_must_declare_first_party(tmp_path, monkeypatch):
    fx = json.loads((FIXTURE / "deeper.json").read_text(encoding="utf-8"))
    fx["first_party"] = False
    with pytest.raises(deep.DeeperError):
        deep.validate_fixture(fx, FIXTURE)


def test_mock_server_has_no_outbound_client_code():
    src = (ROOT / "deeper_sandbox" / "mock_server.py").read_text(encoding="utf-8")
    for forbidden in ("urllib.request", "http.client", "create_connection", "requests", ".connect(",
                      "subprocess", "urlopen"):
        assert forbidden not in src, forbidden


def test_probe_targets_are_not_named_live_urls():
    src = (ROOT / "deeper_sandbox" / "probe.py").read_text(encoding="utf-8")
    assert "http://" not in src.replace("http://mock", "") and "https://" not in src
