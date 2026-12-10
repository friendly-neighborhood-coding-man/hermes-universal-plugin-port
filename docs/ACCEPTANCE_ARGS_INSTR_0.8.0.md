# ARGS-INSTR-1: deterministic repair of a whole-input `$ARGUMENTS` prose line (frozen acceptance, 0.8.0)

Frozen before the rule is written. These files are not edited to fit a result:
- this document;
- `tests/fixtures/args_instr/EXPECTED.json` and the files under `tests/fixtures/args_instr/`;
- `tests/test_args_instr.py`;
- `tests/e2e_args_instr/test_args_instr_hermes.py`.

A later change to any of them needs a new protocol commit and a note saying why.

Base: feat/0.8.0-live-proposer at 5718764 (the first live-GPT demo stays reproducible there). Work branch:
feat/0.8.0-args-repair. Separate from dashboard.html (RES-ASSET-1) and from Hermes issue #167162.

## The gap

In Claude Code, `$ARGUMENTS` in a skill is replaced by everything the user typed after the slash command.
Hermes 1.0.0 (2e0157dd) does not replace it. It builds one user message:
1. the activation note;
2. the skill text, with only `${HERMES_SKILL_DIR}` and `${HERMES_SESSION_ID}` substituted;
3. when the user typed something, the line "The user has provided the following instruction alongside the skill
   invocation: <text>" (documented: Hermes features/skills.md; `session_rules/turns.py`).

So a step such as "Search for policies matching: $ARGUMENTS" points at a literal token. The user's text is still
delivered, on its own line.

## Measured before this rule (reported by the operator, not re-measured here)

| Case | What was measured |
|---|---|
| policy-lookup (anthropics/knowledge-work-plugins ac1fedc8) | after RES-LOCAL-1, a GPT patch to the one active line took the frozen session1 E2E from 5/7 to 7/7 on a disposable copy |
| interview-me (pedrohcgs/claude-code-my-workflow, blob ea2d5ea) | Hermes appended the topic verbatim; the body kept the token; a one-line edit in a temporary copy removed it and kept the topic |
| example-command (anthropics/claude-plugins-official, blob a179337) | same; a positive control, not an independent real-world case |
| docs (mthines/agent-skills, blob 593f13a) | positional mode selection and `--auto`: must not be converted |

No model behavior is measured for any case in this protocol, and the rule never calls a model.

## The rule (ARGS-INSTR-1 v1)

Region: the SKILL.md body after the YAML frontmatter, outside fenced code blocks (``` or ~~~, up to three spaces of
indent; a fence closes on a run of the same character at least as long). The frontmatter and fenced blocks are never
changed.

Host-argument occurrences in that region: `$ARGUMENTS`, `${ARGUMENTS}`, `$ARGUMENTS[...]`, and positional `$0`-`$9`.

A recognized line meets all of these:
1. It holds exactly one occurrence, and it is the plain `$ARGUMENTS` (optionally wrapped in one pair of backticks).
2. It is a paragraph line: no leading whitespace, and not a heading, table row, block quote, list item or HTML line.
3. It has one of two shapes, so the token is visibly the whole value of the line:
   - A, labelled value: `<lead-in>: TOKEN` and nothing after the token but spaces. The lead-in is 1 to 12 words of
     prose that start with a capital letter and hold no `$`, backtick, `{`, `}`, `[`, `]`, `<`, `>`, `=` or `|`.
   - B, bold label with a description: `**<Label>:** TOKEN — <description>`. The label is 1 to 3 words. The
     separator is an em dash. The description is prose with no `$`, backtick, `{`, `}`, `[`, `]`, `<`, `>`, `=` or `|`.
4. Outside the token, the line has none of these words (case-insensitive, whole words), which signal parsing,
   positions, flags, modes, conditions or empty-input handling: parse, parsed, parses, parsing, token, tokens, first,
   second, third, last, word, words, split, flag, flags, mode, modes, option, options, argument, positional, if,
   unless, when, otherwise, else, empty, default, index, number.

Whole-skill condition: every host-argument occurrence in the region must be on a recognized line. If one is not, the
skill is left unchanged and the plan says why (classification INSUFFICIENT_EVIDENCE). A skill whose only occurrences
are in the frontmatter or in fenced blocks is also left unchanged.

Change: on each recognized line, the token (with its backticks, if any) becomes
`the instruction the user provided alongside the skill invocation`. Nothing else in the line or the file changes. The
line ending (LF or CRLF) is kept. The replacement holds no token, so a second run matches nothing.

Flow: the existing Doctor finding HOST_ARGUMENT_TOKEN → plan (DETERMINISTIC_REPAIR_AVAILABLE, rule ARGS-INSTR-1) →
candidate in the work directory → the operator's typed approval → apply → verify → rollback. No model provider is
constructed on this path.

## Expected decisions (fixtures; EXPECTED.json has the exact lines)

| Id | Fixture | Expected |
|---|---|---|
| P1 | upstream policy-lookup | repaired: line 19, shape A |
| P2 | upstream interview-me | repaired: line 12, shape B |
| P3 | upstream example-command (positive control) | repaired: line 14, shape A |
| P4 | policy-lookup with CRLF line endings | repaired; every line keeps CRLF |
| N1 | upstream docs (mthines) | unchanged: positional parsing and mode comparisons |
| N2 | token only in a fenced usage example | unchanged |
| N3 | no token (already compatible) | unchanged; no finding |
| N4 | ambiguous prose: token inside a sentence | unchanged |
| N5 | a recognized line plus an empty-input fallback line | unchanged (whole skill) |
| N6 | labelled line whose lead-in names a mode | unchanged |
| N7 | a recognized line plus a positional `$1` | unchanged (whole skill) |
| N8 | shell snippet in inline code, and an indented code line | unchanged |
| N9 | two tokens on one line | unchanged |
| N10 | text after the token | unchanged |
| N11 | `${ARGUMENTS}` | unchanged |

## Checks

Unit (`tests/test_args_instr.py`, no Hermes):
- U1: each fixture gets the expected decision; repaired bytes equal the original except the expected lines, which
  equal EXPECTED.json byte for byte, with line endings kept.
- U2: idempotence: running the rule on the repaired text changes nothing.
- U3: the plan, candidate, apply, verify and rollback flow on a disposable home: the candidate changes only
  SKILL.md, apply needs the approved digest, verify's acceptance tests all pass, rollback restores the bytes.
- U4: planning and building the candidate construct no provider (the provider factory and the session/live provider
  modules are not touched).
- U5: the Hermes install scanner is not modified by this change (scanner source files unchanged in the diff; the
  measured scanner result is E4).

Hermes E2E (`tests/e2e_args_instr/test_args_instr_hermes.py`, unmodified Hermes v1.0.0, disposable homes only, the
official `hermes import-agent claude-code` route). Each check records its criterion.

| Id | Criterion |
|---|---|
| E1 | Original: for each positive case, `/<skill> <multiword input>` builds; outside fences the expected line still carries the literal `$ARGUMENTS`; the message ends with Hermes's instruction line carrying the input verbatim |
| E2 | Repaired: the same command builds; outside fences the skill text has no host-argument token; the expected line equals the EXPECTED text and contains "instruction"; the message ends with Hermes's instruction line carrying the input verbatim, and the input appears exactly once |
| E3 | Repaired SKILL.md equals the installed original except the expected lines (frontmatter, fenced blocks and line endings unchanged) |
| E4 | The Hermes install scanner (community trust) allows each skill before and after, and reports the same number of findings |
| E5 | Empty input: the command with no text is built before and after; the result records whether Hermes appends an instruction line. Recorded as MEASURED, never as PASS: this test does not show that empty-input semantics are preserved |
| E6 | Negatives: no ARGS-INSTR-1 proposal; installed bytes unchanged; the built message for the same input is identical before and after the run |
| E7 | Idempotence on the repaired home: Doctor and plan again give no ARGS-INSTR-1 proposal |
| E8 | Triage for a repaired-case evidence record decides DETERMINISTIC_REPAIR with no provider constructed and 0 provider calls |

Limits:
- E2 is a text check of what Hermes delivers. It does not show what a model does with it.
- Applies in the E2E are made in copies of the disposable home (a real apply needs the operator's typed approval);
  the apply/verify/rollback commands are covered by U3.
- Playwright: NOT_RUN (no UI).
