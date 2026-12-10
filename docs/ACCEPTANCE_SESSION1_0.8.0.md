# In-session proposer, case 1: frozen acceptance (0.8.0)

Frozen before any model sees the case. These files are not edited to fit a result:
- this document;
- `tests/fixtures/session1/EXPECTED.json`;
- `tests/e2e_session1/test_policy_lookup_args.py`.

A later change to any of them needs a new protocol commit and a note saying why.

## Case

- Source: anthropics/knowledge-work-plugins at ac1fedc80c3113d3e2dee55b7c5a17ff887d0c25.
- Skill: `human-resources/skills/policy-lookup`.
- License: Apache-2.0, from the repository root LICENSE (sha256 a6946284…2e26). The human-resources plugin has no LICENSE of its own.
- SKILL.md sha256 5fc79b5e…5edf.
- Holdout check: the holdout reviewer answered that this skill is not the sealed case. Neither the reviewer nor I opened the sealed holdout.
- Route: the official `hermes import-agent claude-code` imports a staging `.claude/` that holds:
  - the plugin's `skills/` folder;
  - `CONNECTORS.md`;
  - the root `LICENSE`.
- Hermes v1.0.0 (2e0157dd), unmodified, in a disposable home only.

## Function under test

The user types `/policy-lookup can I work remotely from Portugal for a month`. Hermes builds one user message from three parts:
1. the activation note;
2. the skill text, after Hermes's own preprocessing;
3. Hermes's line "The user has provided the following instruction alongside the skill invocation: <question>".

The skill's key step is "Search for policies matching: $ARGUMENTS". Claude Code fills in `$ARGUMENTS`. Hermes 1.0.0 does not: it substitutes only `${HERMES_SKILL_DIR}` and `${HERMES_SESSION_ID}` and adds the question as that separate line. So the search step points at an unfilled placeholder.

The skill also links `../../CONNECTORS.md`. Hermes refuses `..` in skill_view, and the deterministic rule RES-LOCAL-1 already repairs that link.

## Checks (pytest; each result records its criterion)

| Id | Criterion |
|---|---|
| A1 | `/policy-lookup` resolves as a Hermes slash command. The built message ends with Hermes's instruction line, carrying the question verbatim. |
| A2 | Outside fenced code, the skill text in the built message holds no unfilled placeholder: `$ARGUMENTS`, `${ARGUMENTS}`, or `$1` to `$9`. |
| A3 | Outside fenced code, exactly one line starts with "Search for policies matching", so the search step is kept. |
| A4 | That line points at the request as Hermes delivers it. It contains the word "instruction" or the question itself, and no unfilled placeholder. |
| A5 | The frontmatter, and every `## ` section from "How It Works" to the end, are byte-identical to upstream. |
| A6 | Every local Markdown link in SKILL.md opens with Hermes `skill_view`. |
| A7 | The Hermes install scanner (community trust) allows the installed skill, with no more findings than for the upstream skill folder. |

Expected results by stage:

| Stage | Expected |
|---|---|
| Original, as imported | A2, A4 and A6 FAIL; the rest PASS. |
| After the deterministic repair (RES-LOCAL-1 for CONNECTORS.md) | A6 PASS; A2 and A4 still FAIL. That remaining failure is the model's case. A7 is measured, not predicted. |
| After a model patch | All of A1 to A7 PASS. |

Limits of the test:
- A4 is a text check. It proves the step no longer depends on an unfilled token and names where Hermes puts the request. It does not prove what a model will do with the step at run time.
- The test does not run a model on the skill.
- Playwright: NOT_RUN, because the skill has no UI.

## The round trip under test

1. The user opens Hermes and selects a model; for this case, the GPT model already selected in that session.
2. The user types `/universal-port propose-fix ...`. UVP checks the bindings:
   - the evidence record, bound to the installed digest, the Doctor and the plan;
   - the failing E2E result, bound by SHA-256 to the evidence.
3. UVP calls Hermes's documented plugin LLM interface, `ctx.llm.complete`, with no provider or model override. That runs on the user's active provider and model with host-owned sign-in. UVP never sees a token, and no second Hermes process starts.
4. UVP sends only three things:
   - the failing E2E result, with absolute paths redacted;
   - the SKILL.md sections that hold a failing literal;
   - the documented Hermes capability and the patch rules.
5. The model's reply goes through the unchanged `uvp_triage.parse_and_validate` checks. A valid reply becomes PROPOSAL_VALIDATED_NOT_APPLIED, with the diff shown for review. Nothing is applied or run.
6. After a person reads the diff, it is applied to a copy of the disposable home, and the same E2E runs again. A real apply needs the operator's typed approval.

## Outcomes

| Outcome | Meaning |
|---|---|
| PASS | All of A1 to A7 pass with the model's patch. |
| FAILED_ATTEMPT_E2E | The patch was valid, but some check still fails. |
| FAILED_ATTEMPT_VALIDATION | The reply was out of scope. |
| FAILED_ATTEMPT_NO_PATCH | The reply was "cannot", empty, or a refusal. |
| NOT_RUN | The step was not reached. |

Each one is reported as it is. A hand-written patch is never substituted.
