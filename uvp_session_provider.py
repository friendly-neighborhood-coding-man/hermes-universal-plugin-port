"""In-session proposer (0.8.0, docs/ACCEPTANCE_SESSION1_0.8.0.md).

The model is the one the user already selected in the running Hermes session, reached only through Hermes's documented
plugin interface `ctx.llm.complete(messages=...)` (website/docs/developer-guide/plugin-llm-access.md, Hermes v1.0.0):
no provider, model, agent or profile override, so the host's trust gate keeps it on the user's active provider and
model, with host-owned sign-in. UVP never reads a credential and starts no Hermes process.

The request is built by the same function as the live provider (uvp_live_provider.build_context): the failing E2E result
(absolute paths redacted), only the SKILL.md sections holding a failing literal, the documented Hermes capability, and
the patch rules. It refuses before calling if that context matches the credential pattern or holds an absolute path.
The reply goes through the unchanged uvp_triage.parse_and_validate checks. Nothing is applied or run.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

import migration_repair as MR
import uvp_live_provider as LP

PURPOSE = "universal-port.propose-fix"
DEFAULT_MAX_TOKENS = 8000
MAX_REQUEST_BYTES = 24000
# One sentence per capability that the session model sees, with the Hermes doc it summarises (not a quote).
EXTRA_EXCERPTS = {
    "skill_user_instruction": [
        {"doc": "website/docs/user-guide/features/skills.md",
         "doc_sha256": "f7b56c90fd9e2005c7fc23d6ebd350393e75c4ecd0c37183dfd0275f74fc6fde", "lines": "74-104, 543",
         "text": "Every installed skill is a slash command. Text typed after `/skill-name` is passed to the agent as the "
                 "user's instruction for that skill; with several leading skills the rest of the line becomes the "
                 "instruction. Hermes v1.0.0 delivers it as a separate line after the skill text: \"The user has "
                 "provided the following instruction alongside the skill invocation: <text>\" "
                 "(agent/skill_commands.py, session_rules/turns.py). Hermes substitutes only ${HERMES_SKILL_DIR} and "
                 "${HERMES_SESSION_ID} in the skill text; it does not fill $ARGUMENTS."},
    ],
}
LP.DOC_EXCERPTS.update(EXTRA_EXCERPTS)


class SessionLlmProvider:
    """`llm` is a callable taking (messages=..., max_tokens=..., purpose=...) and returning an object with .text and,
    when Hermes supplies them, .provider, .model and .usage; in the plugin it is ctx.llm.complete."""

    kind = "session:hermes-ctx.llm"

    def __init__(self, *, llm, e2e_result: Path, uvp_checks: dict, max_tokens: int = DEFAULT_MAX_TOKENS,
                 dry_run: Path | None = None):
        self.llm, self.uvp_checks, self.max_tokens = llm, uvp_checks or {}, int(max_tokens)
        self.e2e = json.loads(Path(e2e_result).read_text(encoding="utf-8"))
        self.dry_run_path = Path(dry_run) if dry_run else None
        self.dry_run = bool(dry_run)
        self.calls = 0
        self.record = {"interface": "ctx.llm.complete (no provider/model/agent/profile override)",
                       "max_tokens": self.max_tokens, "purpose": PURPOSE, "sent": False}

    def messages(self, request: dict) -> list:
        ctx = LP.build_context(request, self.e2e, self.uvp_checks)
        return [{"role": "system", "content": LP.SYSTEM},
                {"role": "user", "content": json.dumps(ctx, indent=1, ensure_ascii=False)}]

    def complete(self, request: dict) -> str:
        msgs = self.messages(request)
        size = len(json.dumps(msgs, ensure_ascii=False).encode("utf-8"))
        self.record.update(request_bytes=size, request_sha256=MR.sha(json.dumps(msgs, sort_keys=True).encode()))
        if size > MAX_REQUEST_BYTES:
            raise LP.LiveProviderError("the request is %d bytes, above %d; nothing is sent" % (size, MAX_REQUEST_BYTES))
        if self.dry_run:
            self.dry_run_path.write_text(json.dumps({"sent": False, "messages": msgs, "max_tokens": self.max_tokens},
                                                    indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            self.record["dry_run_file_sha256"] = MR.sha(self.dry_run_path.read_bytes())
            return ""
        if self.calls:
            raise LP.LiveProviderError("one call per triage")
        self.calls += 1
        try:
            res = self.llm(messages=msgs, max_tokens=self.max_tokens, purpose=PURPOSE)
        except Exception as exc:  # the host raises for no credentials, trust refusals, provider errors, timeouts
            self.record.update(error="%s: %s" % (type(exc).__name__, str(exc)[:300]), sent="unknown")
            raise LP.LiveProviderError("the session model call did not complete (%s); see the provider record"
                                       % type(exc).__name__) from None
        self.record["sent"] = True
        usage = getattr(res, "usage", None)
        self.record.update(provider=getattr(res, "provider", None), model=getattr(res, "model", None),
                           usage={k: getattr(usage, k, None) for k in ("input_tokens", "output_tokens",
                                                                       "total_tokens", "cost_usd")} if usage else None)
        text = (getattr(res, "text", None) or "").strip()
        m = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", text, re.S)  # transport only: one fenced block
        text = m.group(1) if m else text
        self.record["response_sha256"] = MR.sha(text.encode("utf-8"))
        self.record["response_text"] = text
        return text


def proposal_diff(raw: str, files: dict) -> list[str]:
    """Unified diff of a patch that parse_and_validate already accepted, rebuilt the same way (for review only)."""
    patch = json.loads(raw)
    after = dict(files)
    for e in patch["edits"]:
        after[e["path"]] = after[e["path"]].replace(e["find"], e["text"], 1) if e["op"] == "replace" else e["text"]
    out = []
    for rel in sorted(k for k in after if files.get(k) != after[k]):
        out += difflib.unified_diff((files.get(rel) or "").splitlines(), after[rel].splitlines(),
                                    "installed/" + rel, "proposed/" + rel, n=1, lineterm="")
    return out
