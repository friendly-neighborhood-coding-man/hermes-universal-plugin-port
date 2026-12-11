"""UVP Deeper fault regressions for the Mythos review of 0944c73 (B-01 to B-06). No Docker needed.

Each test injects one fault into a stateful fake Docker backend (tests/deeper_fake.py, adapted from the
review's probe_0944c73.py) and checks that the runner fails closed:
    cd tests && python -m pytest test_deeper_faults.py
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvp_deeper as deep  # noqa: E402
from deeper_fake import Fake, NORMAL, behaviour, tar_of  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "deeper" / "forecast_digest"
VARIATION_OK = {"BENIGN_DIFFERENCE", "EXPECTATION_VIOLATED", "NO_DIFFERENCE", "EXPECTED_TIMEOUT"}


def run(hooks=None, probe=None, **kw):
    f = Fake(deep, FIX, hooks, probe)
    rep = deep.run_deeper(FIX, image="python:3.11-slim", run_timeout=1, docker=f, **kw)
    return rep, f


def R(*a, **k):
    return deep.CmdResult(*a, **k)


def pair(rep, pid):
    return next(p for p in rep["pairs"] if p["id"] == pid)


def runrec(rep, n):
    return rep["runs"][n - 1]


def checks(rep):
    return {c["id"]: c for c in rep["preflight"]["checks"]}


# --- sanity: the fake reproduces the four sample outcomes ---------------------------------------------

def test_fake_happy_path_is_complete_with_four_outcomes():
    rep, f = run()
    assert rep["status"] == "COMPLETE", rep["incomplete_reasons"]
    assert rep["summary"]["pairs"] == {"control": "NO_DIFFERENCE", "error_response": "BENIGN_DIFFERENCE",
                                       "missing_field": "EXPECTATION_VIOLATED", "service_hangs": "EXPECTED_TIMEOUT"}
    assert rep["attribution"]["available"] is True
    assert all(r["evidence_complete"] for r in rep["runs"])
    hang = runrec(rep, 8)
    assert hang["timed_out"] and hang["killed"] and hang["termination_confirmed"]
    assert rep["cleanup"]["verified"] is True and rep["cleanup"]["found_at_cleanup"] == {"containers": [], "volumes": []}


# --- B-01 evidence ------------------------------------------------------------------------------------

def _assert_evidence_incomplete(rep, pid):
    assert rep["status"] == "INCOMPLETE"
    p = pair(rep, pid)
    assert p["result"] == "EVIDENCE_INCOMPLETE"
    assert p["result"] not in VARIATION_OK
    assert p["evidence_errors"]
    assert deep.main_exit_code(rep) == 3


def test_b01_f1_output_collection_fails():
    rep, _ = run({"cp_post": lambda s, a, c: R(1, "", "Error response from daemon", False, b"")
                  if c["c"]["run_no"] == 6 else None})
    _assert_evidence_incomplete(rep, "missing_field")
    r6 = runrec(rep, 6)
    assert r6["files_complete"] is False and any("output" in e for e in r6["evidence_errors"])


def test_b01_f2_truncated_archive_on_timeout():
    rep, _ = run({"cp_post": lambda s, a, c: R(None, "", "", True, tar_of(NORMAL)[:700])
                  if c["c"]["run_no"] == 1 else None})
    _assert_evidence_incomplete(rep, "control")


def test_b01_archive_without_end_marker_is_incomplete():
    rep, _ = run({"cp_post": lambda s, a, c: R(0, "", "", False, tar_of(behaviour("missing_field")[1], end_marker=False))
                  if c["c"]["run_no"] == 6 else None})
    _assert_evidence_incomplete(rep, "missing_field")


def test_b01_f3_mock_log_read_fails():
    rep, _ = run({"mock_logs": lambda s, a, c: R(1, "", "daemon error", False)
                  if c["final"] and c["c"]["scenario"] == "missing_field" else None})
    _assert_evidence_incomplete(rep, "missing_field")
    assert runrec(rep, 6)["requests_complete"] is False


def test_b01_f4_mock_log_cut_mid_line():
    cut = (json.dumps({"event": "ready"}) + "\n" + json.dumps(behaviour("missing_field")[2][0])
           + '\n{"event": "request", "method": "POST", "pa')
    rep, _ = run({"mock_logs": lambda s, a, c: R(0, cut, "", False)
                  if c["final"] and c["c"]["scenario"] == "missing_field" else None})
    _assert_evidence_incomplete(rep, "missing_field")


def test_b01_f5_mock_dead_at_end_of_run():
    rep, _ = run({"kill_mock": lambda s, a, c: R(1, "", "container is not running", False)
                  if c["c"]["scenario"] == "error_503" else None,
                  "requests": lambda s, a, c: [] if c["c"]["scenario"] == "error_503" else None})
    _assert_evidence_incomplete(rep, "error_response")


def test_b01_f15_lost_output_and_log_never_turn_the_flaw_benign():
    rep, _ = run({"cp_post": lambda s, a, c: R(1, "", "daemon error", False, b"") if c["c"]["run_no"] == 6 else None,
                  "mock_logs": lambda s, a, c: R(1, "", "daemon error", False)
                  if c["final"] and c["c"]["scenario"] == "missing_field" else None})
    _assert_evidence_incomplete(rep, "missing_field")
    assert pair(rep, "missing_field")["result"] != "BENIGN_DIFFERENCE"
    # partial evidence is kept, with the reason
    r6 = runrec(rep, 6)
    assert r6["files_complete"] is False and r6["requests_complete"] is False


def test_b01_f16_all_mock_logs_time_out():
    rep, _ = run({"mock_logs": lambda s, a, c: R(None, "", "", True) if c["final"] else None})
    assert rep["status"] == "INCOMPLETE"
    assert {p["result"] for p in rep["pairs"]} == {"EVIDENCE_INCOMPLETE"}


# --- B-02 control -------------------------------------------------------------------------------------

def test_b02_c1_unstable_control_blocks_attribution():
    rep, _ = run({"files": lambda s, a, c: ({**NORMAL, "digest.md": b"random 123\n"} if c["c"]["run_no"] == 2 else None)})
    assert rep["status"] == "INCOMPLETE"
    assert pair(rep, "control")["result"] == "UNEXPECTED_DIFFERENCE"
    assert rep["attribution"]["available"] is False
    for pid in ("error_response", "missing_field", "service_hangs"):
        p = pair(rep, pid)
        assert p["result"] == "NOT_ATTRIBUTABLE"
        assert p["unattributed_result"] in VARIATION_OK  # diagnostics kept
    assert "attribution" in deep.render_text(rep).lower()


def test_b02_c2_pair_selection_without_control_includes_it():
    rep, f = run(pairs=["missing_field"])
    assert rep["control_auto_included"] == ["control"]
    assert [p["id"] for p in rep["pairs"]] == ["control", "missing_field"]
    assert rep["status"] == "COMPLETE"
    assert rep["fixture_launch_count"] == 4


def test_b02_c3_identical_crashes_are_not_a_passing_control():
    rep, _ = run({"wait": lambda s, a, c: (R(0, "1\n", "", False) if c["c"]["run_no"] in (1, 2) else None),
                  "files": lambda s, a, c: ({} if c["c"]["run_no"] in (1, 2) else None)})
    assert rep["status"] == "INCOMPLETE"
    assert pair(rep, "control")["result"] == "CONTROL_FAILED"
    assert rep["attribution"]["available"] is False
    assert pair(rep, "missing_field")["result"] == "NOT_ATTRIBUTABLE"


def test_b02_variation_baseline_differing_from_control_blocks_attribution():
    rep, _ = run({"files": lambda s, a, c: ({**NORMAL, "digest.md": b"other\n"} if c["c"]["run_no"] == 3 else None)})
    assert rep["status"] == "INCOMPLETE"
    assert rep["attribution"]["available"] is False
    assert pair(rep, "error_response")["result"] == "NOT_ATTRIBUTABLE"


def test_b02_manifest_without_control_is_refused(tmp_path):
    d = deep.FIRST_PARTY_DIR / "zz_no_control_tmp"
    try:
        shutil.copytree(FIX, d)
        m = json.loads((FIX / "deeper.json").read_text(encoding="utf-8"))
        m["pairs"] = [p for p in m["pairs"] if p["kind"] != "control"]
        (d / "deeper.json").write_text(json.dumps(m), encoding="utf-8")
        with pytest.raises(deep.DeeperError):
            deep.load_fixture(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- B-03 time-out and runner errors ------------------------------------------------------------------

def test_b03_f6_wait_error_is_not_a_skill_violation():
    rep, _ = run({"wait": lambda s, a, c: R(1, "", "Error response from daemon: connection refused", False)
                  if c["c"]["run_no"] == 4 else None})
    _assert_evidence_incomplete(rep, "error_response")
    r4 = runrec(rep, 4)
    assert r4["exit_status"] is None and r4["runner_errors"]
    assert not [v for v in r4["violations"] if v["kind"] == "exit_status"]


def test_b03_f7_unexpected_timeout_is_incomplete():
    rep, _ = run({"wait": lambda s, a, c: R(None, "", "", True)
                  if c["c"]["run_no"] == 4 and c["c"]["alive"] else None})
    assert rep["status"] == "INCOMPLETE"
    assert pair(rep, "error_response")["result"] == "UNEXPECTED_TIMEOUT"
    assert pair(rep, "service_hangs")["result"] == "EXPECTED_TIMEOUT"


def test_b03_f8_failed_kill_is_incomplete_and_not_printed_as_killed():
    rep, _ = run({"kill_fixture": lambda s, a, c: R(1, "", "cannot kill", False)})
    assert rep["status"] == "INCOMPLETE"
    r8 = runrec(rep, 8)
    assert r8["killed"] is False and r8["termination_confirmed"] is False
    assert pair(rep, "service_hangs")["result"] == "EVIDENCE_INCOMPLETE"
    assert "(killed)" not in deep.render_text(rep)


def test_b03_kill_accepted_but_stop_not_confirmed():
    state = {"n": 0}

    def wait(s, a, c):
        if c["c"]["run_no"] == 8:
            state["n"] += 1
            return R(None, "", "", True)  # never reports the exit, not even after kill
        return None
    rep, _ = run({"wait": wait})
    assert rep["status"] == "INCOMPLETE"
    r8 = runrec(rep, 8)
    assert r8["killed"] is True and r8["termination_confirmed"] is False


# --- B-04 starting state ------------------------------------------------------------------------------

def test_b04_f10_unreadable_out_prevents_start():
    rep, f = run({"cp_pre": lambda s, a, c: R(1, "", "daemon error", False, b"")})
    assert rep["status"] == "INCOMPLETE"
    assert f.fixture_starts() == 0
    assert all(r["output_dir_empty_at_start"] is not True for r in rep["runs"])
    assert not [c for c in rep["checks"]["ran"] if "empty before" in c]


def test_b04_f11_dirty_out_prevents_start():
    rep, f = run({"cp_pre": lambda s, a, c: R(0, "", "", False, tar_of({"stale.txt": b"x"}))})
    assert rep["status"] == "INCOMPLETE"
    assert f.fixture_starts() == 0
    assert all(r["output_dir_empty_at_start"] is False for r in rep["runs"])


def test_b04_checks_ran_come_from_evidence():
    rep, _ = run()
    ran = rep["checks"]["ran"]
    assert any("8/8" in c and "empty before" in c for c in ran)
    assert any("8/8" in c and "re-hashed" in c for c in ran)


def test_b04_changed_staged_skill_is_detected():
    def tamper(s, a, c):
        if c["c"]["run_no"] == 3:
            src = next(m for m in deep_fake_mounts(a) if m.endswith("skill"))
            (Path(src) / "scripts" / "digest.py").write_text("tampered\n", encoding="utf-8")
        return None
    rep, f = run({"create_fixture": tamper})
    assert rep["status"] == "INCOMPLETE"
    assert any("skill tree" in e for e in runrec(rep, 3)["runner_errors"])


def deep_fake_mounts(a):
    return [spec.split("source=", 1)[1].split(",", 1)[0] for spec in
            (a[i + 1] for i, x in enumerate(a[:-1]) if x == "--mount") if "source=" in spec]


# --- B-05 cleanup -------------------------------------------------------------------------------------

def test_b05_f9_removal_failure_stops_and_is_not_erased():
    state = {"n": 0}

    def rm_fail(s, a, c):
        state["n"] += 1
        return R(1, "", "removal in progress", False) if state["n"] <= 3 else None
    rep, f = run({"rm": rm_fail})
    assert rep["status"] == "INCOMPLETE"
    assert rep["fixture_launch_count"] < 8
    assert any("remov" in r for r in rep["incomplete_reasons"])
    assert rep["cleanup"]["found_at_cleanup"]["containers"]
    assert any("found" in r and "cleanup" in r for r in rep["incomplete_reasons"])


def test_b05_container_still_listed_after_rm_stops_the_run():
    def ps(s, a, c):
        if any(ci["role"] == "fixture" and ci["run_no"] == 1 for ci in s.c.values()):
            return R(0, "ghost-container\n", "", False)
        return None
    rep, f = run({"ps": ps})
    assert rep["status"] == "INCOMPLETE"
    assert rep["fixture_launch_count"] == 1


def test_b05_volume_left_is_incomplete():
    # a volume is left only once a fixture container has existed
    rep, f = run({"volume_ls": lambda s, a, c: R(0, "leftover-volume\n", "", False)
                  if any(ci["role"] == "fixture" for ci in s.c.values()) else None})
    assert rep["status"] == "INCOMPLETE"
    assert rep["fixture_launch_count"] == 1


# --- B-06 isolation -----------------------------------------------------------------------------------

def _assert_preflight_fail(rep, f):
    assert rep["status"] == "INCOMPLETE"
    assert rep["preflight"]["status"] == "FAIL"
    assert rep["fixture_launch_count"] == 0
    assert not [c for c in f.calls if "uvp.deeper.role=fixture" in c]


def test_b06_p1_empty_probe_entries_fail():
    rep, f = run(probe={"mock_reachable": True, "mock_nonce_ok": True, "tcp": [{}], "dns": [{}], "host_gateway": [{}],
                        "gateway": {}})
    _assert_preflight_fail(rep, f)


def test_b06_p2_unrelated_targets_fail():
    rep, f = run(probe={"mock_reachable": True, "mock_nonce_ok": True,
                        "tcp": [{"target": "x", "connected": False}], "dns": [{"name": "x", "resolved": False}],
                        "host_gateway": [{"name": "x", "resolved": False, "connected": False}],
                        "gateway": {"address": "172.30.0.1", "ports": []}})
    _assert_preflight_fail(rep, f)


def test_b06_p3_malformed_probe_entries_fail_without_exception():
    rep, f = run(probe={"mock_reachable": True, "mock_nonce_ok": True, "tcp": ["x"], "dns": [], "host_gateway": []})
    _assert_preflight_fail(rep, f)


def test_b06_missing_probe_section_fails():
    f0 = Fake(deep, FIX)
    p = f0.default_probe()
    del p["dns"]
    rep, f = run(probe=p)
    _assert_preflight_fail(rep, f)


def test_b06_open_gateway_port_fails():
    f0 = Fake(deep, FIX)
    p = f0.default_probe()
    p["gateway"]["ports"][0]["connected"] = True
    rep, f = run(probe=p)
    _assert_preflight_fail(rep, f)
    assert checks(rep)["network_gateway_no_open_port"]["passed"] is False


def test_b06_gateway_address_unknown_fails():
    rep, f = run({"network_inspect": lambda s, a, c: R(0, json.dumps([{"Internal": True, "IPAM": {"Config": []}}]), "", False)})
    _assert_preflight_fail(rep, f)


def test_b06_check_names_say_what_was_observed():
    rep, _ = run()
    ids = set(checks(rep))
    assert {"public_tcp_no_connection_succeeded", "public_dns_names_unresolved", "host_gateway_names_unresolved",
            "network_gateway_no_open_port", "network_internal_flag", "mock_reachable"} <= ids
    assert "host_gateway_blocked" not in ids and "egress_blocked_tcp" not in ids
    text = deep.render_text(rep)
    assert "no gateway out of the Docker host" not in text
    assert "not resolved" in checks(rep)["host_gateway_names_unresolved"]["detail"]


def test_b06_probe_config_is_verified_before_it_runs():
    def bad(s, a, c):
        cfg = json.loads(json.dumps([{"Image": "sha256:" + "0" * 64, "HostConfig": {"ReadonlyRootfs": False}, "Config": {}, "Mounts": []}]))
        return R(0, json.dumps(cfg), "", False)
    rep, f = run({"inspect_probe": bad})
    _assert_preflight_fail(rep, f)
    assert not [c for c in f.calls if c[0] == "start" and "probe" in c[-1]]


def test_b06_mock_config_is_verified_before_fixture_executes():
    def bad(s, a, c):
        if c["c"]["scenario"] == "error_503":
            from deeper_fake import config_from_args
            cfg = config_from_args(c["c"]["args"])
            cfg["Mounts"].append({"Type": "bind", "Source": "C:/Users", "Destination": "/host", "RW": True})
            return R(0, json.dumps([cfg]), "", False)
        return None
    rep, f = run({"inspect_mock": bad})
    assert rep["status"] == "INCOMPLETE"
    assert not any(ci["role"] == "fixture" and ci["scenario"] == "error_503" and ci["started"] for ci in f.c.values())


def test_b06_config_inspect_unavailable_fails_closed():
    rep, f = run({"inspect_fixture": lambda s, a, c: R(1, "", "daemon error", False)})
    assert rep["status"] == "INCOMPLETE"
    assert f.fixture_starts() == 0


def test_b06_report_lists_config_per_container_role():
    rep, _ = run()
    roles = [c["role"] for c in rep["sandbox_config"]]
    assert roles.count("probe") == 1 and roles.count("mock") == 9 and roles.count("fixture") == 8
    assert all(c["passed"] for c in rep["sandbox_config"])
