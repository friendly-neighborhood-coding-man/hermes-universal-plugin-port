"""`/universal-port propose-fix WORK SKILL EVIDENCE E2E_RESULT` (0.8.0, docs/ACCEPTANCE_SESSION1_0.8.0.md).

Runs UVP triage on a disposable home's work directory with the in-session provider: the request goes to the model the
user already selected in this Hermes session, through ctx.llm.complete (no override; host-owned sign-in). The reply is
checked by the unchanged proposal validation and shown as a diff for review. Nothing is applied, installed or run.
Local CLI or TUI sessions only. Add `--dry-run FILE` to write the exact request instead of sending it.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from .port_core import PortError

USAGE = ("/universal-port propose-fix <work dir> <skill> <evidence.json> <failing e2e result.json> [--dry-run <file>]")


def propose_fix(ctx, parts: list[str]) -> str:
    from . import uvp_repair as UR

    ap = argparse.ArgumentParser(prog="propose-fix", add_help=False, exit_on_error=False)
    ap.add_argument("work")
    ap.add_argument("skill")
    ap.add_argument("evidence")
    ap.add_argument("e2e_result")
    ap.add_argument("--dry-run")
    try:
        a = ap.parse_args(parts)
    except (argparse.ArgumentError, SystemExit):
        raise PortError("usage: " + USAGE) from None
    for p in (a.work, a.evidence, a.e2e_result) + ((a.dry_run,) if a.dry_run else ()):
        if not Path(p).is_absolute():
            raise PortError("propose-fix needs absolute paths")
    ns = argparse.Namespace(work=a.work, skill=a.skill, evidence=a.evidence, e2e_result=a.e2e_result,
                            provider="session", mock_responses=None, session_dry_run=a.dry_run)
    llm = getattr(ctx, "llm", None)
    if llm is None or not callable(getattr(llm, "complete", None)):
        raise PortError("this Hermes does not offer ctx.llm to plugins")
    try:
        r = UR.cmd_triage(ns, session_llm=llm.complete)
    except UR.CliError as exc:
        raise PortError(str(exc)) from None
    rec = r.get("provider_record") or {}
    lines = ["Universal Plugin Port propose-fix: %s" % r["outcome"] + (" %s" % r["gates"] if r.get("gates") else ""),
             "skill: %s   triage record: %s" % (r["skill"], Path(a.work) / ("TRIAGE-%s.json" % r["triage_id"])),
             "model: %s / %s (this session's, via ctx.llm)   sent: %s   usage: %s"
             % (rec.get("provider"), rec.get("model"), rec.get("sent"), rec.get("usage"))]
    lines += ["reason: " + x for x in r.get("reasons") or []]
    val = r.get("validation") or {}
    if val.get("violations"):
        lines += ["out of scope: " + x for x in val["violations"]]
    if r.get("proposal_diff"):
        lines += ["", "Proposed diff (NOT applied; review it before any apply):", ""] + r["proposal_diff"]
    elif rec.get("response_text") and not val.get("valid"):
        lines += ["", "Model reply (not a valid patch):", rec["response_text"][:3000]]
    lines += ["", "Nothing was applied, installed or executed."]
    return "\n".join(lines)
