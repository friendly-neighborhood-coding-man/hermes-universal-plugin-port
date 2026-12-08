"""UVP Migration Doctor: diagnose -> plan -> review the candidate -> approve and apply -> verify -> rollback.

Works on Skills that the official Hermes `agent-importers` plugin (`hermes import-agent`) already copied into a
disposable Hermes home (a home carrying UVP's `.uvp-disposable` marker). UVP does not modify the importer.

  python uvp_repair.py doctor    --home HOME --work WORKDIR [--agent claude-code|codex|cursor]
                                 [--origin SKILL=SOURCE_DIR::PATH/TO/SKILL ...]
  python uvp_repair.py plan      --work WORKDIR
  python uvp_repair.py candidate --work WORKDIR --finding ID
  python uvp_repair.py apply     --work WORKDIR --finding ID --approve-digest CANDIDATE_DIGEST
  python uvp_repair.py verify    --work WORKDIR
  python uvp_repair.py rollback  --work WORKDIR --finding ID
  python uvp_repair.py status    --work WORKDIR

- doctor: a fresh process in the home's own Hermes runtime locates every imported Skill and tries every local
  link it contains, using Hermes's public Skill-catalog helpers; plus a static scan. Each problem is a finding.
- plan: one deterministic rule (RES-LOCAL-1: a document the importer left behind is copied from the pinned
  original source next to SKILL.md and the link is rewritten). Anything else is reported, not guessed.
- candidate: builds the repaired Skill in WORKDIR; the installed Skill is not touched. Prints the diff and digest.
- apply: approve that exact candidate digest, then type `APPLY <last 12>` in an interactive terminal.
  Backup, journal and a one-time ledger live in WORKDIR (outside the home); replays are refused.
- verify: a fresh Hermes process re-checks every Skill; the gates are reported separately.
- rollback: restores the Skill bytes from the backup and compares each affected file with the pre-repair bytes.
No model calls, no network, no package installs, no Skill code executed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import migration_repair as MR  # noqa: E402
from install_ops import MARKER  # noqa: E402

CATEGORY = {"claude-code": "claude-code-imports", "codex": "codex-imports", "cursor": "cursor-imports"}
STATE = "uvp-repair.json"


class CliError(RuntimeError):
    pass


def hermes_exe() -> str:
    exe = os.environ.get("HERMES_EXE") or shutil.which("hermes")
    if not exe:
        raise CliError("Hermes CLI not found on PATH (or set HERMES_EXE)")
    return exe


def hermes_runtime(home: Path) -> tuple[str, str]:
    """(Hermes source dir, this home's runtime Python), resolved the same way as uvp_guided.hermes_runtime."""
    env = {**os.environ, "HERMES_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    p = subprocess.run([hermes_exe(), "--version"], env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=600, stdin=subprocess.DEVNULL)
    src = next((l.split(":", 1)[1].strip() for l in (p.stdout + p.stderr).splitlines()
                if l.startswith("Install directory:")), None)
    py = None
    for f in sorted(Path(home, "installs").glob("*/facts.json")):
        venv = json.loads(f.read_text(encoding="utf-8")).get("packages", {}).get("venv", {}).get("environment")
        for cand in (Path(venv or "") / "Scripts" / "python.exe", Path(venv or "") / "bin" / "python"):
            if venv and cand.is_file():
                py = str(cand)
    if not src or not py:
        raise CliError("could not resolve the Hermes runtime for this home (run `hermes --version` with HERMES_HOME set once)")
    return src, py


def load(work: Path) -> dict:
    p = work / STATE
    if not p.is_file():
        raise CliError("not a UVP repair work directory; run `doctor` first")
    return json.loads(p.read_text(encoding="utf-8"))


def save(work: Path, st: dict) -> None:
    (work / STATE).write_text(json.dumps(st, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def skills_in(home: Path, category: str) -> list[str]:
    d = home / "skills" / category
    if not os.path.lexists(d):
        return []
    try:
        d = MR.plain_dir(d)
    except MR.RepairError as exc:
        raise CliError("import folder or a folder above it is a link or junction: %s" % exc)
    out = []
    for p in sorted(d.iterdir()):
        if MR.is_redirect(p):
            raise CliError("imported Skill is a link or junction: %s" % p.name)
        if p.is_dir() and (p / "SKILL.md").is_file():
            out.append(p.name)
    return out


def check(home: Path, category: str) -> dict:
    names = skills_in(home, category)
    if not names:
        raise CliError("no imported Skills under %s; run the official Hermes importer first" % (home / "skills" / category))
    static = {n: MR.static_scan(home / "skills" / category / n) for n in names}
    src, py = hermes_runtime(home)
    runtime = MR.run_hermes_verifier(home, {n: static[n]["links"] for n in names}, py, src,
                                     skills_root=home / "skills" / category)
    return {"skills": names, "runtime": runtime, "static": static}


def parse_origin(spec: str) -> tuple[str, dict]:
    try:
        skill, rest = spec.split("=", 1)
        root, rel = rest.split("::", 1)
    except ValueError:
        raise CliError("--origin must look like SKILL=SOURCE_DIR::PATH/TO/SKILL")
    try:
        root_p = MR.plain_dir(Path(root))
    except MR.RepairError as exc:
        raise CliError("origin %s: %s" % (skill, exc))
    if ".." in Path(rel).parts or Path(rel).is_absolute() or not (root_p / rel / "SKILL.md").is_file():
        raise CliError("origin %s has no SKILL.md at %s" % (skill, rel))
    git = shutil.which("git")
    commit = subprocess.run([git, "-C", str(root_p), "rev-parse", "HEAD"], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL).stdout.strip() if git else ""
    return skill, {"root": str(root_p), "skill_rel": rel, "commit": commit or None}


def cmd_doctor(a) -> dict:
    try:
        home = MR.plain_dir(Path(a.home))
    except MR.RepairError as exc:
        raise CliError("--home: %s" % exc)
    if not (home / MARKER).is_file():
        raise CliError("the Doctor only works on a disposable Hermes home marked with %s" % MARKER)
    work = Path(a.work).absolute()
    if work.resolve().is_relative_to(home.resolve()):
        raise CliError("the work directory must be outside the Hermes home")
    if work.exists() and (any(work.iterdir()) or MR.is_redirect(work)):
        raise CliError("work directory already used; choose a new, empty one")
    category = CATEGORY[a.agent]
    if not skills_in(home, category):
        raise CliError("no imported Skills under %s; run the official Hermes importer first" % (home / "skills" / category))
    origins = dict(parse_origin(s) for s in (a.origin or []))
    work.mkdir(parents=True, exist_ok=True)
    MR.plain_dir(work)
    c = check(home, category)
    findings = MR.doctor_findings(c["runtime"], c["static"])
    gates = MR.evaluate_gates(install_ok=None, install_detail={"note": "the importer's own result is not checked by the Doctor"},
                              runtime=c["runtime"], static=c["static"])
    (work / "DOCTOR.json").write_text(json.dumps({"check": c, "findings": findings, "gates": gates}, indent=2) + "\n",
                                      encoding="utf-8")
    st = {"schema": "uvp.repair/1", "home": str(home), "agent": a.agent, "category": category, "origins": origins,
          "work": str(work), "steps": {"doctor": {"t": time.time(), "findings": len(findings)}}}
    save(work, st)
    return {"skills": c["skills"], "runtime": c["runtime"].get("status"), "final_gate": gates["final_gate"],
            "findings": [{k: f[k] for k in ("finding_id", "kind", "skill", "link", "hermes_error", "dependencies") if k in f}
                         for f in findings],
            "next": "uvp_repair.py plan --work %s" % work if findings else "nothing to repair"}


def cmd_plan(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    findings = json.loads((work / "DOCTOR.json").read_text(encoding="utf-8"))["findings"]
    plan = MR.plan_repairs(findings, home=Path(st["home"]), agent_category=st["category"], origins=st["origins"])
    (work / "REPAIR_PLAN.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    st["steps"]["plan"] = {"t": time.time(), "plan_sha256": plan["plan_sha256"]}
    save(work, st)
    return {"plan_sha256": plan["plan_sha256"],
            "proposals": [{k: p[k] for k in ("finding_id", "classification", "rule_id", "root_cause", "expected_after",
                                             "unresolved") if p.get(k)} for p in plan["proposals"]],
            "next": "uvp_repair.py candidate --work %s --finding <ID with DETERMINISTIC_REPAIR_AVAILABLE>" % work}


def _plan(work: Path) -> dict:
    p = work / "REPAIR_PLAN.json"
    if not p.is_file():
        raise CliError("no repair plan; run `plan` first")
    return json.loads(p.read_text(encoding="utf-8"))


def _safe_finding(fid: str) -> str:
    if not fid or not all(c.isalnum() or c in "-_" for c in fid):
        raise CliError("unexpected finding ID")
    return fid


def cmd_candidate(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    plan = _plan(work)
    out = work / ("candidate-" + _safe_finding(a.finding))
    if out.exists():
        raise CliError("candidate already built: %s" % out)
    cand = MR.build_candidate(plan, a.finding, home=Path(st["home"]), origins=st["origins"], out_dir=out)
    st["steps"].setdefault("candidates", {})[a.finding] = {"t": time.time(), "digest": cand["candidate_digest"]}
    save(work, st)
    return {k: cand[k] for k in ("finding_id", "rule", "skill", "candidate_digest", "installed_digest", "changed_files", "diff",
                                 "added_files")} | {
        "installed_skill_untouched": True,
        "next": "review the diff, then: uvp_repair.py apply --work %s --finding %s --approve-digest %s" % (
            work, a.finding, cand["candidate_digest"])}


def _candidate(work: Path, finding: str) -> dict:
    p = work / ("candidate-" + _safe_finding(finding)) / "CANDIDATE.json"
    if not p.is_file():
        raise CliError("no candidate for %s; run `candidate` first" % finding)
    return json.loads(p.read_text(encoding="utf-8"))


def confirm_apply(expected: str) -> None:
    """The operator types the expected phrase in an interactive terminal. There is no flag that skips this."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise CliError("apply needs an interactive terminal (operator confirmation); refused")
    if input("Approve this exact repair by typing %s: " % expected).strip() != expected:
        raise CliError("confirmation did not match; nothing changed")


def cmd_apply(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    plan, cand = _plan(work), _candidate(work, a.finding)
    if a.approve_digest != cand["candidate_digest"]:
        raise CliError("--approve-digest does not match this candidate; nothing changed")
    confirm_apply("APPLY " + a.approve_digest[-12:])
    try:
        r = MR.apply_candidate(home=Path(st["home"]), plan=plan, candidate=cand, approved_digest=a.approve_digest,
                               ledger=work / "ledger.json", backup_dir=work / ("backup-" + a.finding),
                               journal=work / ("journal-" + a.finding + ".json"))
    except MR.RepairError as exc:
        raise CliError("HOLD: %s" % exc)
    st["steps"].setdefault("applied", {})[a.finding] = {"t": time.time(), "approval_kind": "OPERATOR_TYPED_CONFIRMATION", **r}
    save(work, st)
    return {"approval_kind": "OPERATOR_TYPED_CONFIRMATION", **r, "next": "uvp_repair.py verify --work %s" % work}


def _acceptance(work: Path, st: dict, plan: dict, fid: str, c: dict) -> dict:
    """The plan's acceptance tests for one applied repair, each checked separately."""
    cand = _candidate(work, fid)
    prop = next(p for p in plan["proposals"] if p["finding_id"] == fid)
    skill = cand["skill"]
    rows = c["runtime"].get("skills") or {}
    dest = next(f["path"] for f in prop["files"] if f["action"] == "add")
    out = {"Hermes still locates the Skill": bool(rows.get(skill, {}).get("located")),
           "the rewritten link opens in Hermes": all(v.get("opens") for v in rows.get(skill, {}).get("links", {}).values())
           and dest in rows.get(skill, {}).get("links", {}),
           "every other imported Skill still resolves": all(r.get("located") for n, r in rows.items() if n != skill)
           and c["runtime"].get("status") == MR.PASS}
    j = json.loads((work / ("journal-" + fid + ".json")).read_text(encoding="utf-8"))
    try:
        now = MR.dir_files(MR.skill_path(Path(st["home"]), st["category"], skill))
        changed = sorted(k for k in set(now) | set(j["original_files"]) if now.get(k) != j["original_files"].get(k))
        out["only the planned files changed in the Skill folder"] = changed == sorted(cand["changed_files"]) and all(
            now.get(k) == v for k, v in cand["candidate_files"].items())
    except MR.RepairError:
        out["only the planned files changed in the Skill folder"] = False
    origin = st["origins"].get(skill) or {}
    pre = next(x for x in prop["preconditions"] if x["check"] == "origin file digest")
    try:
        data = (MR.plain_dir(Path(origin["root"])) / pre["path"]).read_bytes()
        out["origin source byte-identical"] = MR.sha(data) == pre["sha256"]
    except (KeyError, OSError, MR.RepairError):
        out["origin source byte-identical"] = False
    return out


def cmd_verify(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    home = Path(st["home"])
    c = check(home, st["category"])
    findings = MR.doctor_findings(c["runtime"], c["static"])
    applied = {f for f in st["steps"].get("applied", {}) if f not in st["steps"].get("rolled_back", {})}
    plan = _plan(work) if applied else {"proposals": []}
    acceptance = {fid: _acceptance(work, st, plan, fid, c) for fid in sorted(applied)}
    repaired = {_candidate(work, fid)["skill"] for fid in applied}
    repair = ({"status": MR.PASS if all(all(a.values()) for a in acceptance.values()) else MR.FAIL,
               "acceptance": acceptance} if applied else None)
    gates = MR.evaluate_gates(install_ok=None, install_detail={"note": "the importer's own result is not checked by the Doctor"},
                              runtime=c["runtime"], static=c["static"], repair=repair)
    n = len([k for k in st["steps"] if k.startswith("verify")])
    (work / ("VERIFY.json" if n == 0 else "VERIFY-%d.json" % (n + 1))).write_text(
        json.dumps({"check": c, "findings": findings, "gates": gates}, indent=2) + "\n", encoding="utf-8")
    st["steps"]["verify" if n == 0 else "verify-%d" % (n + 1)] = {
        "t": time.time(), "final_gate": gates["final_gate"], "remaining_findings": len(findings)}
    save(work, st)
    links = {n: {k: v.get("opens") for k, v in (c["runtime"].get("skills", {}).get(n, {}).get("links") or {}).items()}
             for n in c["skills"]}
    return {"runtime": c["runtime"].get("status"), "gates": gates["gates"], "final_gate": gates["final_gate"],
            "repaired_skills": sorted(repaired), "acceptance_tests": acceptance,
            "functional_by_skill": gates["functional_by_skill"],
            "remaining_findings": [{k: f.get(k) for k in ("finding_id", "kind", "skill", "link") if k in f} for f in findings],
            "links_open": links}


def cmd_rollback(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    j = work / ("journal-" + _safe_finding(a.finding) + ".json")
    if not j.is_file():
        raise CliError("no journal for %s" % a.finding)
    cand = _candidate(work, a.finding)
    r = MR.rollback_candidate(home=Path(st["home"]), journal=j,
                              expected_skill_dir=MR.skill_path(Path(st["home"]), st["category"], cand["skill"]),
                              expected_backup=work / ("backup-" + a.finding) / cand["skill"])
    if r.get("classification") == "ROLLED_BACK":
        st["steps"].setdefault("rolled_back", {})[a.finding] = {"t": time.time(), **r}
    else:
        st["steps"].setdefault("rollback_attempts", []).append({"finding": a.finding, "t": time.time(), **r})
    save(work, st)
    return r


def cmd_status(a) -> dict:
    return load(Path(a.work).absolute())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="UVP Migration Doctor and approved deterministic repair for officially imported Skills")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor")
    d.add_argument("--home", required=True, help="disposable Hermes home the official importer wrote into")
    d.add_argument("--work", required=True, help="new work directory outside the home (reports, candidates, backups)")
    d.add_argument("--agent", default="claude-code", choices=tuple(CATEGORY))
    d.add_argument("--origin", action="append", help="SKILL=SOURCE_DIR::PATH/TO/SKILL for the pinned original source")
    for name in ("plan", "verify", "status"):
        sub.add_parser(name).add_argument("--work", required=True)
    for name in ("candidate", "rollback"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True)
        p.add_argument("--finding", required=True)
    p = sub.add_parser("apply")
    p.add_argument("--work", required=True)
    p.add_argument("--finding", required=True)
    p.add_argument("--approve-digest", required=True)
    a = ap.parse_args(argv)
    try:
        out = globals()["cmd_" + a.cmd](a)
    except (CliError, MR.RepairError, OSError, ValueError, KeyError) as exc:
        print("UVP REPAIR HOLD: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
