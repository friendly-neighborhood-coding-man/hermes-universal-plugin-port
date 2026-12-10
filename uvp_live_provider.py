"""Opt-in live proposer for `uvp_repair.py triage --provider live` (0.8.0 live-proposer case 1).

What it is: one Messages API call that asks a Claude model for a uvp.minimal-patch/1 against one measured functional
failure. The response goes through the unchanged uvp_triage.parse_and_validate. Nothing is applied or run here.

What it sends (and nothing else):
- the failing E2E result, with absolute paths replaced by <ABS_PATH>;
- the minimum source context: the SKILL.md section(s) holding the failing line, and the installed file names;
- the documented Hermes capability (id, doc path, doc SHA-256) with short excerpts of the official Hermes v1.0.0 docs;
- the patch format and the limits the existing checks enforce.
Whole files, Doctor free text, paths, credentials and any reference port are never sent. The request is refused before
sending if the serialized context matches uvp_triage.CREDENTIAL or holds an absolute path.

Opt-in: UVP_LIVE_PROPOSER=1 in the environment, an explicit model from PRICES, an explicit spend limit in USD (at most
HARD_CAP_USD), and a failing E2E result file that the evidence record binds by SHA-256. One call per triage, no SDK
retries. The worst-case cost (request bytes counted as tokens, plus max_tokens, at list price) must be within the
limit before sending. A dry run writes the exact request body and sends nothing. Credentials come from the Anthropic
SDK's own resolution (ANTHROPIC_API_KEY or `ant auth login`); UVP never reads, logs or stores them.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import migration_repair as MR

ENV_OPT_IN = "UVP_LIVE_PROPOSER"
HARD_CAP_USD = 5.0
# Anthropic first-party list prices, USD per million tokens (input, output), cached 2026-11-03.
PRICES = {"claude-opus-5-5": (4.00, 20.00), "claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50),
          "claude-fable-5-2": (8.00, 40.00)}
DEFAULT_MAX_TOKENS = 16000
MAX_SECTION_BYTES = 6000
ABS_PATH = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\)[^\s\"'`<>|]*|(?<![\w}$])/(?:Users|home|tmp|mnt|var|opt|root|private)"
                      r"/[^\s\"'`<>|]*")

# Short summaries of the official Hermes v1.0.0 (2e0157dd) docs, with their source lines and SHA-256 (not quotes).
DOC_EXCERPTS = {
    "skill_linked_file": [
        {"doc": "website/docs/user-guide/features/skills.md",
         "doc_sha256": "f7b56c90fd9e2005c7fc23d6ebd350393e75c4ecd0c37183dfd0275f74fc6fde", "lines": "338-366",
         "text": "A skill folder holds SKILL.md (main instructions, required) and optional references/ (additional "
                 "docs), templates/ (output formats), scripts/ (helper scripts callable from the skill), examples/ "
                 "(referenced example outputs) and assets/ (supplementary files). Third-party URL and GitHub installs "
                 "include SKILL.md plus the exact local files it references under references/, templates/, scripts/, "
                 "assets/ and examples/."},
        {"doc": "website/docs/developer-guide/creating-skills.md",
         "doc_sha256": "f82025035f3b06756c05874916bea65c595f60ac9537811132c1b7a6c1c1d5f1", "lines": "284-300",
         "text": "When a skill is loaded, the activation message exposes the absolute skill directory as "
                 "[Skill directory: /abs/path] and Hermes substitutes two template variables anywhere in the SKILL.md "
                 "body: ${HERMES_SKILL_DIR} (absolute path to the skill's directory) and ${HERMES_SESSION_ID}. "
                 "Hermes substitutes no other ${...} variable (agent/skill_preprocessing.py)."},
    ],
}

SYSTEM = """You propose the smallest documentation patch that makes one Hermes Agent v1.0.0 skill pass a failing \
functional test while preserving the skill's function. You only see the failing test result, the minimum source \
context, the documented Hermes capability and the patch rules. Use only the documented capability. Do not invent \
file contents you have not been shown, do not weaken or work around the test, and do not add network access, \
credentials, permissions or new external references.

Reply with exactly one JSON object and nothing else:
- a patch: {"schema": "uvp.minimal-patch/1", "skill": ..., "gap": ..., "hermes_capability": ..., \
"edits": [...], "rationale": "..."}; each edit is {"op": "replace", "path", "find", "text"} (find must occur \
exactly once in the current file) or {"op": "add", "path", "text"} (a new file);
- or, if no patch within the rules can preserve the function: {"cannot": "<one paragraph: why>"}."""


class LiveProviderError(MR.RepairError):
    pass


def _redact(obj):
    if isinstance(obj, str):
        return ABS_PATH.sub("<ABS_PATH>", obj)
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items()}
    return obj


def _sections(text: str) -> list[tuple[str, str]]:
    """('## heading', body) pairs, fence-aware."""
    out, fence = [], False
    for ln in text.splitlines(keepends=True):
        if ln.startswith("```"):
            fence = not fence
        if not fence and ln.startswith("## "):
            out.append([ln.rstrip("\r\n"), ""])
        elif out:
            out[-1][1] += ln
    return [(h, b) for h, b in out]


def failing_literals(e2e: dict) -> list[str]:
    """Strings from the failing checks that also appear in the skill text (e.g. the rendered path that did not
    resolve). Only these lines decide which section is shared."""
    lits = []
    for chk in (e2e.get("checks") or {}).values():
        if chk.get("result") != "FAIL" or not isinstance(chk.get("detail"), dict):
            continue
        for v in chk["detail"].values():
            if isinstance(v, str) and v and not ABS_PATH.search(v) and len(v) < 300:
                lits.append(v)
    return lits


def build_context(request: dict, e2e: dict, uvp_checks: dict) -> dict:
    skill_md = request["files"].get("SKILL.md")
    if not isinstance(skill_md, str):
        raise LiveProviderError("the installed skill has no readable SKILL.md")
    lits = failing_literals(e2e)
    picked = [(h, b) for h, b in _sections(skill_md) if any(lit in b for lit in lits)]
    if not picked:
        raise LiveProviderError("no SKILL.md section holds a failing literal from the E2E result; refusing to send "
                                "more than the minimum context")
    text = "".join(h + "\n" + b for h, b in picked)
    if len(text.encode()) > MAX_SECTION_BYTES:
        raise LiveProviderError("the minimum source context is larger than %d bytes" % MAX_SECTION_BYTES)
    cap = request["hermes_capability"]
    ctx = {
        "skill": request["skill"],
        "gap": request["gap"],
        "failing_e2e": _redact({k: e2e[k] for k in ("case", "checks") if k in e2e}),
        "source_context": {"file": "SKILL.md", "sections": text,
                           "note": "excerpt only: the rest of SKILL.md is unchanged and not shown"},
        "installed_files": sorted(request["files"]),
        "hermes_capability": {"id": cap["id"], "what": cap["what"], "doc": cap["doc"],
                              "excerpts": DOC_EXCERPTS.get(cap["id"], [])},
        "patch_rules": uvp_checks,
    }
    import uvp_triage as UT  # local: avoids a cycle at import time
    for text in _strings(ctx):
        hit = UT.CREDENTIAL.search(text)
        if hit:
            raise LiveProviderError("the context matches the credential pattern (%r); nothing is sent" % hit.group(0))
        if ABS_PATH.search(text):
            raise LiveProviderError("the context still holds an absolute path; nothing is sent")
    return ctx


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def check_opt_in(model: str | None, max_usd, e2e_result: str | None):
    if os.environ.get(ENV_OPT_IN) != "1":
        raise LiveProviderError("the live provider is opt-in: set %s=1" % ENV_OPT_IN)
    if model not in PRICES:
        raise LiveProviderError("--live-model must be one of %s" % sorted(PRICES))
    try:
        max_usd = float(max_usd)
    except (TypeError, ValueError):
        raise LiveProviderError("--live-max-usd is required (a spend limit in USD)") from None
    if not 0 < max_usd <= HARD_CAP_USD:
        raise LiveProviderError("--live-max-usd must be above 0 and at most %.2f" % HARD_CAP_USD)
    if not e2e_result or MR.is_redirect(Path(e2e_result)) or not Path(e2e_result).is_file():
        raise LiveProviderError("--e2e-result must name the failing E2E result file")
    return max_usd


class AnthropicLiveProvider:
    kind = "live:anthropic"

    def __init__(self, *, model: str, max_usd: float, e2e_result: Path, max_tokens: int = DEFAULT_MAX_TOKENS,
                 dry_run: Path | None = None, uvp_checks: dict | None = None):
        self.model, self.max_usd, self.max_tokens = model, float(max_usd), int(max_tokens)
        self.e2e = json.loads(Path(e2e_result).read_text(encoding="utf-8"))
        self.dry_run_path = Path(dry_run) if dry_run else None
        self.dry_run = bool(dry_run)
        self.uvp_checks = uvp_checks or {}
        self.calls = 0
        self.record = {"model": model, "max_usd": self.max_usd, "max_tokens": self.max_tokens, "sent": False}

    def body(self, request: dict) -> dict:
        ctx = build_context(request, self.e2e, self.uvp_checks)
        return {"model": self.model, "max_tokens": self.max_tokens, "system": SYSTEM,
                "output_config": {"effort": "high"},
                "messages": [{"role": "user", "content": json.dumps(ctx, indent=1, ensure_ascii=False)}]}

    def worst_case_usd(self, body: dict) -> float:
        pin, pout = PRICES[self.model]
        in_tokens = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))  # tokens <= bytes
        return round(in_tokens * pin / 1e6 + self.max_tokens * pout / 1e6, 4)

    def complete(self, request: dict) -> str:
        body = self.body(request)
        worst = self.worst_case_usd(body)
        self.record.update(worst_case_usd=worst, request_sha256=MR.sha(json.dumps(body, sort_keys=True).encode()))
        if worst > self.max_usd:
            raise LiveProviderError("worst-case cost %.4f USD is above the limit %.2f USD; nothing is sent"
                                    % (worst, self.max_usd))
        if self.dry_run:
            self.dry_run_path.write_text(json.dumps({"sent": False, "worst_case_usd": worst, "body": body},
                                                    indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            self.record["dry_run_file_sha256"] = MR.sha(self.dry_run_path.read_bytes())
            return ""
        if self.calls:
            raise LiveProviderError("one call per triage")
        import anthropic  # optional dependency, only on this path
        self.calls += 1
        self.record["sent"] = True
        try:
            resp = anthropic.Anthropic(max_retries=0).messages.create(**body)
        except anthropic.APIStatusError as exc:
            self.record["error"] = "api status %s" % exc.status_code
            return ""
        except anthropic.APIConnectionError:
            self.record["error"] = "connection error"
            return ""
        except getattr(anthropic, "AnthropicError", ()) as exc:  # e.g. no credential resolved: nothing was sent
            self.record.update(sent=False, error="client error: %s" % type(exc).__name__)
            return ""
        u = resp.usage
        pin, pout = PRICES[self.model]
        self.record.update(response_model=resp.model, stop_reason=resp.stop_reason,
                           input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                           cost_usd=round(u.input_tokens * pin / 1e6 + u.output_tokens * pout / 1e6, 4))
        if resp.stop_reason != "end_turn":
            return ""
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        m = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", text, re.S)  # transport only: one fenced block
        text = m.group(1) if m else text
        self.record["response_sha256"] = MR.sha(text.encode("utf-8"))
        self.record["response_text"] = text
        return text
