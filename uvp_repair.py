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
  python uvp_repair.py propose   --work WORKDIR --skill NAME --proposer scripted --proposal-dir DIR   (0.8.0, opt-in)
  python uvp_repair.py examine   --work WORKDIR (--finding PROPOSAL_ID | --skill NAME)                (0.8.0, opt-in)
  python uvp_repair.py triage    --work WORKDIR --skill NAME --evidence FILE
                                 [--provider mock --mock-responses FILE]                            (Phase 3)

- doctor: a fresh process in the home's own Hermes runtime locates every imported Skill and tries every local
  link it contains, using Hermes's public Skill-catalog helpers; plus a static scan. Each problem is a finding.
- plan: deterministic rules RES-LOCAL-1, RES-ASSET-1 (0.8.0: a `${CLAUDE_PLUGIN_ROOT}` file restored byte-for-byte
  from the pinned commit into assets/, see migration_repair) and ARGS-INSTR-1 (0.8.0: a prose line whose whole value
  is `$ARGUMENTS` points at the instruction Hermes appends). RES-LOCAL-1: a document the importer left behind is copied from the pinned
  original source next to SKILL.md and the link is rewritten. Anything else is reported, not guessed.
- candidate: builds the repaired Skill in WORKDIR; the installed Skill is not touched. Prints the diff and digest.
- apply: approve that exact candidate digest, then type `APPLY <last 12>` in an interactive terminal.
  Backup, journal and a one-time ledger live in WORKDIR (outside the home); replays are refused.
- verify: a fresh Hermes process re-checks every Skill; the gates are reported separately.
- rollback: restores the Skill bytes from the backup and compares each affected file with the pre-repair bytes.
- propose (0.8.0, opt-in): only for a Skill with no deterministic repair in the plan. A proposer gets a
  read-only snapshot as data and returns a proposal as data; UVP's examiner checks its scope, and an in-scope
  proposal becomes a candidate in WORKDIR (same record and gates as above). 0.8.0 has only a scripted proposer.
- examine (0.8.0, opt-in): runs the fixed task acceptance check (docs/ACCEPTANCE_0.8.0.md) on a temporary copy
  of a proposal candidate (--finding) or of the installed Skill as imported (--skill). It is the one command that
  runs Skill code, and only for a reviewed fixture (uvp_proposal.REVIEWED_FIXTURES, bound to the full digest and
  every file hash): that server runs under Node as the operator, without isolation. Any other candidate is refused
  before anything runs; --skill is static checks only. The text checks are a pre-filter, not a security boundary.
  apply of a proposal candidate requires an examine PASS for that exact candidate digest.
- triage (Phase 3): decides one outcome for a Skill from a measured-run evidence record: NO_CHANGE,
  DETERMINISTIC_REPAIR, PROPOSAL_VALIDATED_NOT_APPLIED, UNSUPPORTED or BLOCKED (with the gate). It never writes the
  home and never runs anything; a triage record (T-...) can never be applied, examined or rolled back.
No model calls and no package installs. UVP itself makes no network requests beyond the loopback calls examine
makes to the reviewed fixture's server; apart from that server, no Skill code is executed.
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
import uvp_proposal as UP  # noqa: E402
import uvp_triage as UT  # noqa: E402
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
    digests = {n: MR.dir_digest(MR.skill_path(home, category, n)) for n in c["skills"]}
    (work / "DOCTOR.json").write_text(json.dumps({"check": c, "findings": findings, "gates": gates,
                                                  "skill_digests": digests}, indent=2) + "\n", encoding="utf-8")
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
    doctor_bytes = (work / "DOCTOR.json").read_bytes()
    findings = json.loads(doctor_bytes.decode("utf-8"))["findings"]
    plan = MR.plan_repairs(findings, home=Path(st["home"]), agent_category=st["category"], origins=st["origins"])
    (work / "REPAIR_PLAN.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    st["steps"]["plan"] = {"t": time.time(), "plan_sha256": plan["plan_sha256"], "doctor_sha256": MR.sha(doctor_bytes)}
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
    if fid.startswith("T-"):
        raise CliError("REFUSED: %s is a triage record; triage proposals are never built, applied, examined or "
                       "rolled back, and nothing was run" % fid)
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


def _deterministic(plan: dict, fid: str) -> bool:
    """K-02: the path is chosen from the plan, never from a field in CANDIDATE.json. A finding is deterministic only
    when the plan lists it with a known deterministic rule; everything else is a proposal and must pass the
    proposal gates (examine PASS and the reviewed-fixture binding)."""
    return any(p.get("finding_id") == fid and p.get("classification") == "DETERMINISTIC_REPAIR_AVAILABLE"
               and p.get("rule_id") in MR.RULES for p in (plan or {}).get("proposals") or [])


def _is_proposal(plan: dict, fid: str, cand: dict) -> bool:
    """K-02: a candidate whose record disagrees with the plan is refused instead of being routed by its own fields."""
    det = _deterministic(plan, fid)
    if det == ("proposal" in cand):
        raise CliError("REFUSED: the candidate record for %s does not match the repair plan (%s in the plan, %s "
                       "record); nothing changed" % (fid, "deterministic rule" if det else "no deterministic rule",
                                                     "proposal" if "proposal" in cand else "no proposal"))
    return not det


def cmd_apply(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    plan, cand = _plan(work), _candidate(work, a.finding)
    if a.approve_digest != cand["candidate_digest"]:
        raise CliError("--approve-digest does not match this candidate; nothing changed")
    is_proposal = _is_proposal(plan, a.finding, cand)
    if is_proposal:
        ex = _examine_record(work, a.finding)
        if not ex or ex.get("result") != "PASS" or ex.get("candidate_digest") != a.approve_digest:
            raise CliError("a proposal candidate needs an examine PASS for this exact digest before apply; run "
                           "`uvp_repair.py examine --work %s --finding %s`" % (work, a.finding))
        if MR.dir_digest(Path(cand["candidate_dir"])) != a.approve_digest:
            raise CliError("the candidate changed after review and examine; nothing changed. Build a new proposal")
        _require_reviewed_fixture(cand, a.approve_digest)
    confirm_apply("APPLY " + a.approve_digest[-12:])
    if is_proposal:
        _require_reviewed_fixture(cand, a.approve_digest)  # again, after the prompt and right before staging
    try:
        r = MR.apply_candidate(home=Path(st["home"]), plan=plan, candidate=cand, approved_digest=a.approve_digest,
                               ledger=work / "ledger.json", backup_dir=work / ("backup-" + a.finding),
                               journal=work / ("journal-" + a.finding + ".json"))
    except MR.RepairError as exc:
        jr = _journal(work, a.finding)
        if jr and jr.get("state") == "COMMITTED" and jr.get("installed_digest") == a.approve_digest:
            # G-01/H-06: the swap committed and only post-commit cleanup failed. Record the apply so that verify
            # checks it (and holds) and rollback works, instead of leaving it out of the state file.
            st["steps"].setdefault("applied", {})[a.finding] = {
                "t": time.time(), "approval_kind": "OPERATOR_TYPED_CONFIRMATION", "state": "COMMITTED",
                "installed_digest": jr["installed_digest"], "backup": jr.get("backup"),
                "cleanup_incomplete": jr.get("leftover") or str(exc)}
            save(work, st)
            raise CliError("APPLIED, cleanup incomplete: %s. The repair is installed and recorded. verify stays HOLD "
                           "until the leftover folder is removed and every acceptance check passes. Rollback works: "
                           "uvp_repair.py rollback --work %s --finding %s" % (exc, work, a.finding))
        if jr and jr.get("state") == "MISMATCH":
            # J-01: the Skill changed during apply. Record it so that verify checks it and holds.
            st["steps"].setdefault("applied", {})[a.finding] = {
                "t": time.time(), "approval_kind": "OPERATOR_TYPED_CONFIRMATION", "state": "MISMATCH",
                "installed_digest": jr.get("installed_digest"), "approved_digest": a.approve_digest,
                "backup": jr.get("backup")}
            save(work, st)
            raise CliError("HOLD: the Skill changed during apply; the installed bytes (%s) are not the approved candidate "
                           "(%s). Recorded; verify holds. The verified backup can be restored: uvp_repair.py rollback "
                           "--work %s --finding %s" % (jr.get("installed_digest"), a.approve_digest, work, a.finding))
        raise CliError("HOLD: %s" % exc)
    st["steps"].setdefault("applied", {})[a.finding] = {"t": time.time(), "approval_kind": "OPERATOR_TYPED_CONFIRMATION", **r}
    save(work, st)
    return {"approval_kind": "OPERATOR_TYPED_CONFIRMATION", **r, "next": "uvp_repair.py verify --work %s" % work}


def _journal(work: Path, finding: str) -> dict | None:
    p = work / ("journal-" + _safe_finding(finding) + ".json")
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    except (OSError, ValueError):
        return None


def _require_reviewed_fixture(cand: dict, approved: str) -> None:
    """J-05: a proposal candidate is installed only if its bytes are a reviewed fixture, checked here from the
    candidate bytes themselves (an examine record alone is not proof)."""
    fx = UP.reviewed_fixture(Path(cand["candidate_dir"]), cand["proposal"]["task"])
    if fx is None or fx["digest"] != approved:
        raise CliError("REFUSED: in 0.8.0 only a reviewed fixture can be applied through the proposal path, and this "
                       "candidate's bytes are not one; nothing changed")


SETTLED_JOURNAL_STATES = ("FAILED_RESTORED", "ROLLED_BACK")
RECEIPT_AND_BYTES = "journal says COMMITTED and the installed Skill's digest is the approved candidate digest"
LEFTOVER_SUFFIXES = (".uvp-new", ".uvp-old", ".uvp-restore", ".uvp-rolledback")
NO_LEFTOVER = "no leftover .uvp-new/.uvp-old/.uvp-restore/.uvp-rolledback folder beside the Skill"


def _journal_ids(work: Path) -> list:
    return sorted(p.name[len("journal-"):-len(".json")] for p in work.glob("journal-*.json")
                  if ".failed-" not in p.name)


def _applied_findings(work: Path, st: dict) -> set:
    """Every repair the state file records as applied, plus every journal not in a settled state (J-01: COMMITTED,
    STARTED, MISMATCH, FAILED_NEEDS_MANUAL and the rollback failure states all count, so none is skipped), minus
    completed rollbacks."""
    applied = set(st["steps"].get("applied", {}))
    for fid in _journal_ids(work):
        j = _journal(work, fid)
        if j is None or j.get("state") not in SETTLED_JOURNAL_STATES:
            applied.add(fid)
    rolled = {f for f in st["steps"].get("rolled_back", {}) if (_journal(work, f) or {}).get("state") == "ROLLED_BACK"}
    return applied - rolled


def _leftovers(st: dict, skill: str) -> list:
    base = Path(st["home"]) / "skills" / st["category"] / skill
    return [str(base.with_name(base.name + x)) for x in LEFTOVER_SUFFIXES if os.path.lexists(base.with_name(base.name + x))]


def _checked_acceptance(work: Path, st: dict, plan: dict, fid: str, c: dict) -> dict:
    """Acceptance tests for one applied repair. A test that cannot run counts as failed; never skipped."""
    try:
        cand = _candidate(work, fid)
        out = (_proposal_acceptance(work, st, fid, c) if _is_proposal(plan, fid, cand)
               else _acceptance(work, st, plan, fid, c))
        # J-01: the receipt and the installed bytes, checked separately from each other.
        j = _journal(work, fid) or {}
        try:
            now = MR.dir_digest(MR.skill_path(Path(st["home"]), st["category"], cand["skill"]))
        except MR.RepairError:
            now = None
        out[RECEIPT_AND_BYTES] = j.get("state") == "COMMITTED" and now is not None and \
            now == j.get("installed_digest") == cand["candidate_digest"]
        out[NO_LEFTOVER] = not _leftovers(st, cand["skill"])
    except (CliError, MR.RepairError, OSError, ValueError, KeyError, StopIteration) as exc:
        out = {"acceptance tests could run (%s)" % type(exc).__name__: False}
    return out


def _acceptance(work: Path, st: dict, plan: dict, fid: str, c: dict) -> dict:
    """The plan's acceptance tests for one applied repair, each checked separately."""
    cand = _candidate(work, fid)
    prop = next(p for p in plan["proposals"] if p["finding_id"] == fid)
    skill = cand["skill"]
    rows = c["runtime"].get("skills") or {}
    out = {"Hermes still locates the Skill": bool(rows.get(skill, {}).get("located")),
           "every other imported Skill still resolves": all(r.get("located") for n, r in rows.items() if n != skill)
           and c["runtime"].get("status") == MR.PASS}
    if prop["rule_id"] == "ARGS-INSTR-1":
        return out | _args_instr_acceptance(work, st, prop, cand)
    dest = next(f["path"] for f in prop["files"] if f["action"] == "add")
    if prop["rule_id"] == "RES-ASSET-1":
        add = next(f for f in prop["files"] if f["action"] == "add")
        try:
            sdir = MR.skill_path(Path(st["home"]), st["category"], skill)
            out["%s exists with the origin's SHA-256" % dest] = MR.sha((sdir / dest).read_bytes()) == add["after_sha256"]
            out["no ${CLAUDE_PLUGIN_ROOT} reference to it remains"] = \
                prop["files"][0]["old"] not in (sdir / "SKILL.md").read_text(encoding="utf-8")
        except (OSError, MR.RepairError, UnicodeDecodeError):
            out["%s exists with the origin's SHA-256" % dest] = False
            out["no ${CLAUDE_PLUGIN_ROOT} reference to it remains"] = False
    else:
        out["the rewritten link opens in Hermes"] = all(
            v.get("opens") for v in rows.get(skill, {}).get("links", {}).values()) and dest in rows.get(skill, {}).get(
            "links", {})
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


def _args_instr_acceptance(work: Path, st: dict, prop: dict, cand: dict) -> dict:
    """ARGS-INSTR-1: the installed SKILL.md has no host-argument token outside the frontmatter and fenced code, the
    matched lines read as planned, and nothing else in the Skill folder changed."""
    out = {}
    try:
        sdir = MR.skill_path(Path(st["home"]), st["category"], cand["skill"])
        text = (sdir / "SKILL.md").read_bytes().decode("utf-8")
        body = dict(MR._args_body_lines(text))
        out["no host-argument token remains outside the frontmatter and fenced code"] =             not any(MR._HOST_ARG.search(ln) for ln in body.values())
        f = prop["files"][0]
        out["the matched lines read as planned"] = [body.get(n) for n in f["lines"]] == f["new"]
        j = json.loads((work / ("journal-" + prop["finding_id"] + ".json")).read_text(encoding="utf-8"))
        now = MR.dir_files(sdir)
        changed = sorted(k for k in set(now) | set(j["original_files"]) if now.get(k) != j["original_files"].get(k))
        out["only SKILL.md changed in the Skill folder"] = changed == ["SKILL.md"] == sorted(cand["changed_files"])             and now["SKILL.md"] == cand["candidate_files"]["SKILL.md"]
    except (OSError, MR.RepairError, UnicodeDecodeError, KeyError, ValueError):
        out["ARGS-INSTR-1 acceptance tests could run"] = False
    return out


def _examine_record(work: Path, finding: str) -> dict | None:
    p = work / ("EXAMINE-" + _safe_finding(finding) + ".json")
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _proposal_acceptance(work: Path, st: dict, fid: str, c: dict) -> dict:
    """Acceptance for an applied compatibility proposal. The task check itself ran in `examine` on the exact bytes
    that are now installed; verify confirms the bytes and re-checks Hermes, without running Skill code."""
    cand = _candidate(work, fid)
    skill = cand["skill"]
    rows = c["runtime"].get("skills") or {}
    out = {"Hermes still locates the Skill": bool(rows.get(skill, {}).get("located")),
           "every other imported Skill still resolves": all(r.get("located") for n, r in rows.items() if n != skill)
           and c["runtime"].get("status") == MR.PASS}
    j = json.loads((work / ("journal-" + fid + ".json")).read_text(encoding="utf-8"))
    ex = _examine_record(work, fid) or {}
    try:
        installed = MR.skill_path(Path(st["home"]), st["category"], skill)
        now = MR.dir_files(installed)
        changed = sorted(k for k in set(now) | set(j["original_files"]) if now.get(k) != j["original_files"].get(k))
        out["only the proposed files changed in the Skill folder"] = changed == sorted(cand["changed_files"]) and all(
            now.get(k) == v for k, v in cand["candidate_files"].items())
        out["installed bytes are the examined candidate (examine PASS)"] = ex.get("result") == "PASS" and \
            ex.get("candidate_digest") == MR.dir_digest(installed) == cand["candidate_digest"]
    except MR.RepairError:
        out["only the proposed files changed in the Skill folder"] = False
        out["installed bytes are the examined candidate (examine PASS)"] = False
    return out


def cmd_propose(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    plan = _plan(work)
    doctor = json.loads((work / "DOCTOR.json").read_text(encoding="utf-8"))
    if a.skill not in doctor["check"]["skills"]:
        raise CliError("%s is not an imported Skill in this work directory" % a.skill)
    skill_of = {f["finding_id"]: f.get("skill") for f in doctor["findings"]}
    rules = [p["finding_id"] for p in plan["proposals"]
             if p["classification"] == "DETERMINISTIC_REPAIR_AVAILABLE" and skill_of.get(p["finding_id"]) == a.skill]
    if rules:
        raise CliError("a deterministic UVP repair applies to %s (%s); use `candidate` and `apply`. No proposer was "
                       "called" % (a.skill, ", ".join(rules)))
    skill_dir = MR.skill_path(Path(st["home"]), st["category"], a.skill)
    snap = UP.snapshot(skill_dir)
    proposer = UP.make_proposer(a.proposer, a.proposal_dir)
    request = json.loads(json.dumps({"skill": snap["skill"], "files": snap["files"],
                                     "findings": [f for f in doctor["findings"] if f.get("skill") == a.skill]}))
    proposal = proposer.propose(request)
    exam = UP.examine_static(proposal, snap)
    pid = "P-" + MR.sha((snap["digest"] + UP.proposal_digest(proposal)).encode())[:12]
    record = {"proposal_id": pid, "skill": a.skill, "installed_digest": snap["digest"],
              "proposal_sha256": UP.proposal_digest(proposal), "examiner": exam}
    (work / ("PROPOSAL-" + pid + ".json")).write_text(json.dumps({**record, "proposal": proposal}, indent=2) + "\n",
                                                     encoding="utf-8")
    st["steps"].setdefault("proposals", {})[pid] = {"t": time.time(), "skill": a.skill, "verdict": exam["verdict"]}
    save(work, st)
    if exam["verdict"] != "IN_SCOPE":
        if MR.dir_digest(skill_dir) != snap["digest"]:
            raise CliError("installed Skill changed during the proposal")
        raise CliError("proposal %s REFUSED by the examiner; no candidate was built: %s" % (
            pid, "; ".join(exam["violations"])))
    cand = UP.build_candidate(plan=plan, home=Path(st["home"]), category=st["category"], snap=snap,
                              proposal=proposal, exam=exam, out_dir=work / ("candidate-" + pid), finding_id=pid)
    st["steps"].setdefault("candidates", {})[pid] = {"t": time.time(), "digest": cand["candidate_digest"]}
    save(work, st)
    return {"proposal_id": pid, "verdict": exam["verdict"], "proposer": proposal["proposer"],
            "task": proposal["task"], "issue": proposal.get("issue"),
            "capability_changes": exam["capability_changes"], "no_longer_supported": exam["no_longer_supported"],
            "candidate_digest": cand["candidate_digest"], "installed_digest": cand["installed_digest"],
            "changed_files": cand["changed_files"], "diff": cand["diff"], "added_files": cand["added_files"],
            "installed_skill_untouched": MR.dir_digest(skill_dir) == snap["digest"],
            "next": "review this output, then run the task check: uvp_repair.py examine --work %s --finding %s" % (
                work, pid)}


def cmd_examine(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    if bool(a.finding) == bool(a.skill):
        raise CliError("give exactly one of --finding (a proposal candidate) or --skill (the installed Skill as is)")
    if a.finding:
        cand = _candidate(work, a.finding)
        if "proposal" not in cand:
            raise CliError("%s is a deterministic repair; examine is for proposal candidates" % a.finding)
        cdir = Path(cand["candidate_dir"])
        digest = MR.dir_digest(cdir)
        if digest != cand["candidate_digest"]:
            raise CliError("candidate changed after it was built; build a new proposal")
        task, target, key = cand["proposal"]["task"], cdir, a.finding
        if UP.reviewed_fixture(cdir, task) is None:
            raise CliError("REFUSED: examine runs code only for a reviewed fixture, and this candidate (digest %s) is "
                           "not one; nothing was executed. Arbitrary Skills and model-generated candidates cannot be "
                           "examined until the examiner runs code in real isolation." % digest)
        execute = True
    else:
        if a.task not in UP.TASKS:
            raise CliError("unknown task %r (supported: %s)" % (a.task, ", ".join(sorted(UP.TASKS))))
        task, key = a.task, "installed-" + _safe_finding(a.skill)
        target = MR.skill_path(Path(st["home"]), st["category"], a.skill)
        execute = False  # an imported Skill is never executed; static checks only
    installed = MR.skill_path(Path(st["home"]), st["category"], cand["skill"] if a.finding else a.skill)
    before = MR.dir_digest(installed)
    runs = work / "examine-runs"
    runs.mkdir(exist_ok=True)
    r = UP.run_task_check(target, task, workdir=runs, execute=execute)
    r.update(task=task, execution="reviewed fixture" if execute else "static only (not executed)",
             target="candidate" if a.finding else "installed Skill (as imported)",
             candidate_digest=MR.dir_digest(target), installed_skill_untouched=MR.dir_digest(installed) == before)
    if not r["installed_skill_untouched"]:
        r["result"] = "FAIL"
    (work / ("EXAMINE-" + key + ".json")).write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")
    st["steps"].setdefault("examine", {})[key] = {"t": time.time(), "result": r["result"]}
    save(work, st)
    if a.finding and r["result"] == "PASS":
        r["next"] = "uvp_repair.py apply --work %s --finding %s --approve-digest %s" % (work, a.finding,
                                                                                     r["candidate_digest"])
    return r


def cmd_verify(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    home = Path(st["home"])
    c = check(home, st["category"])
    findings = MR.doctor_findings(c["runtime"], c["static"])
    applied = _applied_findings(work, st)
    plan = _plan(work) if applied else {"proposals": []}
    acceptance = {fid: _checked_acceptance(work, st, plan, fid, c) for fid in sorted(applied)}
    for fid in _journal_ids(work):  # J-02: a leftover beside a rolled-back Skill still holds
        if fid not in acceptance:
            try:
                left = _leftovers(st, _candidate(work, fid)["skill"])
            except (CliError, OSError, KeyError, ValueError):
                left = ["(could not check)"]
            if left:
                acceptance[fid] = {NO_LEFTOVER: False}
    repaired, proposal_skills = set(), set()
    for fid in applied:
        try:
            cand = _candidate(work, fid)
        except CliError:
            continue
        repaired.add(cand["skill"])
        if not _deterministic(plan, fid):  # K-02: from the plan, not the candidate record
            proposal_skills.add(cand["skill"])
    # PASS needs every applied repair to have run its checks, including the leftover check, and all to be true.
    complete = all(a and NO_LEFTOVER in a and all(a.values()) for a in acceptance.values())
    repair = ({"status": MR.PASS if complete else MR.FAIL, "acceptance": acceptance} if acceptance else None)
    gates = MR.evaluate_gates(install_ok=None, install_detail={"note": "the importer's own result is not checked by the Doctor"},
                              runtime=c["runtime"], static=c["static"], repair=repair)
    if proposal_skills:
        # H-09: the task check of an applied proposal ran only in examine, on a temporary copy, in UVP's own host.
        for s in proposal_skills:
            if gates["functional_by_skill"].get(s, {}).get("status") not in (MR.PASS, MR.NOT_VERIFIED, None):
                continue  # K-03: keep a FAIL (for example a linked document that does not open) as it is
            gates["functional_by_skill"][s] = {"status": MR.NOT_VERIFIED, "why": "task check ran only in examine (UVP "
                                               "host, temporary copy); not checked in Hermes; needs Node"}
        st_ = {v["status"] for v in gates["functional_by_skill"].values()}
        gates["gates"]["FUNCTIONAL_COMPATIBILITY"] = (MR.FAIL if MR.FAIL in st_ else MR.NOT_VERIFIED
                                                      if MR.NOT_VERIFIED in st_ else MR.PASS)
        gates["final_gate"] = "PASS" if all(gates["gates"][g] == MR.PASS for g in gates["required"]) else "HOLD"
    hold = _hold_kind(gates, proposal_skills)
    n = len([k for k in st["steps"] if k.startswith("verify")])
    (work / ("VERIFY.json" if n == 0 else "VERIFY-%d.json" % (n + 1))).write_text(
        json.dumps({"check": c, "findings": findings, "gates": gates}, indent=2) + "\n", encoding="utf-8")
    st["steps"]["verify" if n == 0 else "verify-%d" % (n + 1)] = {
        "t": time.time(), "final_gate": gates["final_gate"], "remaining_findings": len(findings)}
    save(work, st)
    links = {n: {k: v.get("opens") for k, v in (c["runtime"].get("skills", {}).get(n, {}).get("links") or {}).items()}
             for n in c["skills"]}
    return {"runtime": c["runtime"].get("status"), "gates": gates["gates"], "final_gate": gates["final_gate"],
            "hold": hold, "repaired_skills": sorted(repaired), "acceptance_tests": acceptance,
            "functional_by_skill": gates["functional_by_skill"],
            "remaining_findings": [{k: f.get(k) for k in ("finding_id", "kind", "skill", "link") if k in f} for f in findings],
            "links_open": links}


def _hold_kind(gates: dict, proposal_skills: set) -> dict | None:
    """Separates the intended post-apply HOLD of a proposal (its task check ran only in examine) from a HOLD caused
    by a verification outcome."""
    if gates["final_gate"] == "PASS":
        return None
    failed = [g for g in gates["required"] if gates["gates"][g] != MR.PASS]
    intended_only = failed == ["FUNCTIONAL_COMPATIBILITY"] and proposal_skills and all(
        v["status"] == MR.PASS or (s in proposal_skills and v["status"] == MR.NOT_VERIFIED)
        for s, v in gates["functional_by_skill"].items())
    if intended_only:
        return {"kind": "INTENDED_PROPOSAL_HOLD", "why": "every check passed; FUNCTIONAL_COMPATIBILITY is NOT_VERIFIED "
                "by design for %s, because the task check ran only in examine" % ", ".join(sorted(proposal_skills))}
    return {"kind": "VERIFICATION_HOLD", "gates_not_pass": {g: gates["gates"][g] for g in failed}}


def _interrupted_rollback(work: Path, st: dict, fid: str, cand: dict, jr: dict) -> str | None:
    """J-03: if a rollback was interrupted (a staged restore or a moved-aside Skill is on disk), describe the
    validated backup and the next step from what is observed. Touches nothing."""
    skill = Path(st["home"]) / "skills" / st["category"] / cand["skill"]
    restore, aside = skill.with_name(skill.name + ".uvp-restore"), skill.with_name(skill.name + ".uvp-rolledback")
    if not (os.path.lexists(restore) or os.path.lexists(aside)) and os.path.lexists(skill):
        return None
    backup = work / ("backup-" + fid) / cand["skill"]
    original = jr.get("original_files")

    def files(p):
        try:
            return MR.dir_files(MR.plain_dir(p))
        except (MR.RepairError, OSError):
            return None

    def digest(p):
        try:
            return MR.dir_digest(MR.plain_dir(p))
        except (MR.RepairError, OSError):
            return None

    backup_ok = original is not None and files(backup) == original
    seen = {"skill": os.path.lexists(skill), "restore": os.path.lexists(restore), "aside": os.path.lexists(aside)}
    if not backup_ok:
        step = ("the backup %s does not match the pre-repair bytes in the journal, or is missing; do not use it. "
                "Inspect %s, %s and %s by hand" % (backup, skill, restore, aside))
    elif seen["skill"] and seen["restore"] and not seen["aside"] and digest(skill) == jr.get("installed_digest"):
        step = ("the repaired Skill is in place unchanged and %s is a partial staged restore (the backup was never "
                "written to); remove %s, then run rollback again" % (restore, restore))
    elif seen["skill"] and seen["aside"] and not seen["restore"] and files(skill) == original:
        step = ("the restore completed: %s matches the pre-repair bytes. Remove %s (the repaired copy). The journal "
                "still says COMMITTED, so do not run rollback again; verify holds until this is resolved"
                % (skill, aside))
    elif not seen["skill"] and seen["restore"] and files(restore) == original and not seen["aside"]:
        step = "the staged restore %s is complete and matches the pre-repair bytes; move it to %s" % (restore, skill)
    elif not seen["skill"] and seen["aside"] and digest(aside) == jr.get("installed_digest") and not seen["restore"]:
        step = ("the repaired Skill is intact at %s; move it back to %s, then run rollback again" % (aside, skill))
    else:
        step = ("the state is ambiguous (Skill folder present: %s, staged restore present: %s, moved-aside Skill "
                "present: %s). Copy the validated backup %s to %s after removing what is there, then compare it with "
                "the journal's original_files" % (seen["skill"], seen["restore"], seen["aside"], backup, skill))
    st["steps"].setdefault("rollback_attempts", []).append({
        "finding": fid, "t": time.time(), "classification": "ROLLBACK_INTERRUPTED", "observed": seen,
        "backup": str(backup), "backup_matches_pre_repair_bytes": backup_ok, "next_step": step})
    save(work, st)
    return ("ROLLBACK INTERRUPTED: an earlier rollback stopped part-way. Nothing was touched now. %s: %s. Next step: %s"
            % ("Validated backup (matches the pre-repair bytes)" if backup_ok else "Backup NOT validated", backup, step))


def cmd_rollback(a) -> dict:
    work = Path(a.work).absolute()
    st = load(work)
    j = work / ("journal-" + _safe_finding(a.finding) + ".json")
    if not j.is_file():
        raise CliError("no journal for %s" % a.finding)
    jr = _journal(work, a.finding) or {}
    if jr.get("state") == "ROLLBACK_FAILED_MANUAL":
        last = (jr.get("rollback_attempts") or [{}])[-1]
        raise CliError("MANUAL RECOVERY REQUIRED (an earlier rollback failed part-way; nothing touched now): %s"
                       % last.get("manual_steps", "see the journal"))
    cand = _candidate(work, a.finding)
    msg = _interrupted_rollback(work, st, a.finding, cand, jr) if jr.get("state") != "ROLLED_BACK" else None
    if msg:
        raise CliError(msg)
    try:
        r = MR.rollback_candidate(home=Path(st["home"]), journal=j,
                                  expected_skill_dir=MR.skill_path(Path(st["home"]), st["category"], cand["skill"]),
                                  expected_backup=work / ("backup-" + a.finding) / cand["skill"])
    except MR.RollbackFailed as exc:
        # G-02/H-07: a rollback that stopped part-way is recorded with its recovery state before reporting.
        st["steps"].setdefault("rollback_attempts", []).append({"finding": a.finding, "t": time.time(),
                                                                "classification": "ROLLBACK_FAILED", **exc.attempt})
        save(work, st)
        raise CliError(str(exc))
    if r.get("classification") == "ROLLED_BACK":
        st["steps"].setdefault("rolled_back", {})[a.finding] = {"t": time.time(), **r}
    else:
        st["steps"].setdefault("rollback_attempts", []).append({"finding": a.finding, "t": time.time(), **r})
    save(work, st)
    if r.get("classification") == "ROLLED_BACK" and r.get("cleanup_incomplete"):
        # J-02: two facts, reported separately; the restore is done and must not be re-run.
        raise CliError("ROLLED BACK, cleanup incomplete. (1) Restore complete: the Skill is byte-identical to its bytes "
                       "before the repair (%s). (2) Cleanup incomplete: %s. Do not run rollback again; remove that "
                       "folder, then run verify. The backup is kept at %s"
                       % (r["restored_digest"], r["cleanup_incomplete"],
                          work / ("backup-" + a.finding) / cand["skill"]))
    if r.get("classification") != "ROLLED_BACK":
        raise CliError("rollback did not complete: %s; %s" % (r.get("classification"),
                                                              r.get("action") or "see the journal"))
    return r


def cmd_triage(a, session_llm=None) -> dict:
    """Phase 3: one outcome per Skill. Reads the home, writes only TRIAGE-<id>.json in WORKDIR, runs nothing."""
    work = Path(a.work).absolute()
    st = load(work)
    doctor_bytes = (work / "DOCTOR.json").read_bytes()
    doctor = json.loads(doctor_bytes.decode("utf-8"))
    if a.skill not in doctor["check"]["skills"]:
        raise CliError("%s is not an imported Skill in this work directory" % a.skill)
    plan_path = work / "REPAIR_PLAN.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.is_file() else None
    skill_dir = MR.skill_path(Path(st["home"]), st["category"], a.skill)
    snap = UP.snapshot(skill_dir)
    # T-02: the Doctor and plan must be about these bytes, and the plan must come from this Doctor file.
    binding = UT.check_binding(skill=a.skill, snapshot_digest=snap["digest"], doctor=doctor,
                               doctor_sha256=MR.sha(doctor_bytes), plan=plan, plan_state=st["steps"].get("plan"))
    ev_path = Path(a.evidence)
    ev_bytes = ev_path.read_bytes() if ev_path.is_file() and not MR.is_redirect(ev_path) else b""
    try:
        evidence = json.loads(ev_bytes.decode("utf-8")) if ev_bytes else None
    except (ValueError, RecursionError):
        evidence = None
    live = None
    if a.provider in ("live", "session"):
        # The failing E2E result must be one of the evidence record's hash-bound artifacts.
        e2e = Path(a.e2e_result) if a.e2e_result else None
        e2e_sha = MR.sha(e2e.read_bytes()) if e2e and e2e.is_file() and not MR.is_redirect(e2e) else None
        bound = {x.get("sha256") for x in (evidence or {}).get("artifacts") or [] if isinstance(x, dict)}
        if not e2e_sha or e2e_sha not in bound:
            raise CliError("--e2e-result must be a file the evidence record binds by SHA-256")
        if a.provider == "session":
            # Only from the /universal-port slash command, which passes Hermes's ctx.llm.complete (uvp_session_provider).
            if not callable(session_llm):
                raise CliError("the session provider exists only inside a Hermes session (/universal-port propose-fix)")
            live = {"llm": session_llm, "e2e_result": str(e2e), "dry_run": getattr(a, "session_dry_run", None)}
        else:
            live = {"model": a.live_model, "max_usd": a.live_max_usd, "e2e_result": str(e2e),
                    "max_tokens": a.live_max_tokens, "dry_run": a.live_dry_run}
    factory = UT.make_provider(a.provider, a.mock_responses, live)  # a factory: nothing is constructed here (T-06)
    r = UT.triage(skill=a.skill, snapshot=snap, findings=[f for f in doctor["findings"] if f.get("skill") == a.skill],
                  plan=plan, evidence=evidence, provider_factory=factory, binding_problems=binding, doctor=doctor,
                  doctor_sha256=MR.sha(doctor_bytes), artifact_root=ev_path.parent if ev_bytes else None)
    tid = "T-" + MR.sha((snap["digest"] + MR.sha(ev_bytes) + json.dumps(r.get("validation"), sort_keys=True)).encode())[:12]
    if (r.get("validation") or {}).get("valid") and (r.get("provider_record") or {}).get("response_text"):
        import uvp_session_provider as SP
        r["proposal_diff"] = SP.proposal_diff(r["provider_record"]["response_text"], dict(snap["files"]))
    r.update(triage_id=tid, evidence_sha256=MR.sha(ev_bytes) if ev_bytes else None,
             installed_skill_untouched=MR.dir_digest(skill_dir) == snap["digest"])
    if not r["installed_skill_untouched"]:
        raise CliError("installed Skill changed during triage")
    (work / ("TRIAGE-" + tid + ".json")).write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")
    st["steps"].setdefault("triage", {})[tid] = {"t": time.time(), "skill": a.skill, "outcome": r["outcome"]}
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
    p = sub.add_parser("propose", help="0.8.0, opt-in: compatibility proposal when no deterministic repair fits")
    p.add_argument("--work", required=True)
    p.add_argument("--skill", required=True)
    p.add_argument("--proposer", required=True, choices=("scripted",))
    p.add_argument("--proposal-dir", help="scripted proposer: directory with manifest.json and files/")
    p = sub.add_parser("examine", help="0.8.0, opt-in: run the task acceptance check (runs code only for the reviewed fixture)")
    p.add_argument("--work", required=True)
    p.add_argument("--finding")
    p.add_argument("--skill")
    p.add_argument("--task", default="apps-sdk-local-widget/1", help="with --skill: the task to check")
    p = sub.add_parser("triage", help="Phase 3: decide one outcome per Skill from measured evidence; never applies")
    p.add_argument("--work", required=True)
    p.add_argument("--skill", required=True)
    p.add_argument("--evidence", required=True, help="uvp.task-evidence/1 record of a measured run of the original")
    # "live" is offered only with UVP_LIVE_PROPOSER=1 (docs/ACCEPTANCE_LIVE1_0.8.0.md); the default is unchanged.
    p.add_argument("--provider", default="none",
                   choices=("none", "mock", "live") if os.environ.get("UVP_LIVE_PROPOSER") == "1" else ("none", "mock"))
    p.add_argument("--mock-responses", help="mock provider: JSON {\"responses\": {\"<skill>/<gap id>\": ...}}")
    if os.environ.get("UVP_LIVE_PROPOSER") == "1":
        p.add_argument("--live-model", help="live: a model id from uvp_live_provider.PRICES")
        p.add_argument("--live-max-usd", help="live: spend limit for the one call, in USD")
        p.add_argument("--live-max-tokens", type=int, help="live: max output tokens (default 16000)")
        p.add_argument("--e2e-result", help="live: the failing E2E result file, bound by the evidence record")
        p.add_argument("--live-dry-run", help="live: write the exact request body here and send nothing")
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
