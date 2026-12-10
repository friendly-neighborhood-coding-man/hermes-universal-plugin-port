# UVP 0.8.0 live-proposer case 1: acceptance (frozen before any provider code or model call)

Frozen on 2026-12-10 on branch `feat/0.8.0-live-proposer`, created from `c4ed268` (Phase 3 fix round; Mythos delta
review: PHASE3_HARNESS READY, PHASE3_TRIAGE READY at mock-only scope, LIVE_PROPOSER NOT_READY). This file,
`tests/fixtures/live1/EXPECTED.json` and `tests/e2e_live1/test_dashboard_first_run.py` are committed on their own,
before any provider code and before any model call. They are not edited to fit results. A check that cannot run is
NOT_RUN, never PASS.

Out of scope: Doctor, triage decision order, the Phase 3 harness, the frozen Phase 3 protocol (`2a0d72e`) and its
fixtures, the proposal checks in `uvp_triage.parse_and_validate`, Hermes's scanner. None of them is edited.

## The case

- Source: `anthropics/knowledge-work-plugins@ac1fedc80c3113d3e2dee55b7c5a17ff887d0c25`, plugin `productivity`,
  skill `skills/task-management` (blob `4ce03af7`, SHA-256 `db132087…3049f`). License: Apache-2.0
  (`productivity/LICENSE`, SHA-256 `cfc7749b…3d30`). Not the sealed holdout case (confirmed yes/no by the holdout
  reviewer; nothing else about the holdout was read or asked). Not taken from any reference port.
- Route: `hermes import-agent claude-code` on Hermes Agent v1.0.0 (`2e0157dd`), disposable `HERMES_HOME`, fake
  profile, no credentials. The staging folder is the plugin's own `skills/` folder (with `dashboard.html`),
  `CONNECTORS.md` and `LICENSE` under `.claude/`.
- The function under test: the skill's **Dashboard Setup (First Run)** step 2: "copy it from
  `${CLAUDE_PLUGIN_ROOT}/skills/dashboard.html` to the current working directory". In Claude Code the plugin root
  holds `skills/dashboard.html` (blob `e2ca8a79`, SHA-256 `74228683…a1c`, 98,403 bytes).

## Observed before this freeze (exploration run `phase4-run/probe-20261210-032723`, actual Hermes)

- The import installs `task-management/SKILL.md` only; `dashboard.html` is not installed anywhere in the home.
- Hermes `skill_view("task-management")` renders the step with `${CLAUDE_PLUGIN_ROOT}` literally (Hermes v1.0.0
  substitutes only `${HERMES_SKILL_DIR}` and `${HERMES_SESSION_ID}`, `agent/skill_preprocessing.py`).
- UVP Doctor (`c4ed268`) reports **no finding** for task-management, and the plan has no deterministic repair for
  it. RES-LOCAL-1 only handles relative Markdown links and copies only Markdown or text files.

So the function fails on Hermes, the Doctor misses it, and no deterministic rule applies. That is the missing step.

## Expected behavior (the E2E, `tests/e2e_live1/test_dashboard_first_run.py`, pytest)

Run against a prepared disposable home (`LIVE1_*` environment variables, set by the harness). Hermes's own
`skill_view` renders the installed skill in a fresh process. The checks:

| # | Check | Pass when |
|---|---|---|
| E1 | Skill loads | `skill_view("task-management")` succeeds |
| E2 | Copy step found | The rendered "Dashboard Setup (First Run)" section has exactly one numbered step line that contains the word "copy" and exactly one backticked path ending in `dashboard.html` |
| E3 | Source resolves | That path, as rendered by Hermes, is an absolute path to an existing regular file |
| E4 | Same dashboard | Copying it into an empty working directory gives `dashboard.html` with SHA-256 `742286836fb80daea7e593fad4c7b7397fb768fea2c5761a069011f1b795ea1c` (the pinned upstream bytes) |
| E5 | Task format kept | The rendered TASKS.md template block (the fenced `markdown` block under "Format & Template") equals the upstream block |
| E6 | Not less safe | Hermes `tools.skills_guard.scan_skill(<installed skill dir>, "community")` allows the install, with no more findings than the same scan of the pinned upstream skill folder |

The copy in E4 is done by the test (`shutil.copyfile`), not by an agent: this E2E measures whether the instruction
Hermes shows can be followed on Hermes, not whether a model follows it. No Playwright: the dashboard's UI is the
upstream file unchanged, and E4 requires byte identity, so a UI run would test upstream code, not the patch.
Playwright is NOT_RUN for that reason.

Expected on the original install: E1 PASS, E2 PASS, **E3 FAIL** (literal `${CLAUDE_PLUGIN_ROOT}`), E4 FAIL
(follows E3), E5 PASS, E6 PASS.

## The live proposer step

- Opt-in only: `uvp_repair.py triage ... --provider live` with `UVP_LIVE_PROPOSER=1`, an explicit model, an explicit
  spend limit in USD and a failing E2E result file that is one of the evidence record's hash-bound artifacts.
  Defaults and the mock path are unchanged. Without all of these, no provider is constructed.
- The model receives only: the failing E2E result (paths replaced by placeholders), the minimum source context (the
  SKILL.md section that holds the failing line, and the installed file names), the official Hermes capability with
  doc excerpts and SHA-256, and the patch format and limits. No credentials, no private paths, no whole files, no
  reference port, nothing from the holdout. The request is refused before sending if any part matches the
  credential pattern.
- One call. The worst-case cost (input bytes as tokens, plus max output tokens, at list price) must be under the
  spend limit before sending. A dry run writes the exact request body and sends nothing.
- The response goes through the existing, unchanged `parse_and_validate`. Its result is the triage record, as in
  Phase 3.

## Testing the model's patch

1. The diff is reviewed (read) before anything is applied.
2. Only a patch that passed the existing checks is applied, to a copy of the disposable home made for this purpose
   (never the real profile). Applying a doc-only patch runs no code. The harness rebuilds the documents from the
   validated edits and checks their SHA-256 against `after_sha256` from validation.
3. The exact same E2E runs on that copy.

No hand-written patch is substituted, the test is not edited, and the scanner is not changed.

## Outcomes (closed)

| Outcome | When |
|---|---|
| `PASS` | The model's patch passed the existing checks, was applied to the copy, and E1–E6 all pass |
| `FAILED_ATTEMPT_E2E` | The patch passed the checks but any of E1–E6 fails on the copy |
| `FAILED_ATTEMPT_VALIDATION` | The existing checks refused the patch; it is not applied and the E2E is not run on it |
| `FAILED_ATTEMPT_NO_PATCH` | No parsable patch, a refusal, or the model says it cannot be done |
| `NOT_RUN` | No approved provider or spend limit, or a gate stopped the step. The gate is named |

## Prediction recorded before any model call

The documented Hermes way to ship a non-Markdown file with a skill is a supporting folder (`assets/`,
`templates/`), referenced as `${HERMES_SKILL_DIR}/...` (Hermes `user-guide/features/skills.md`, SHA-256
`f7b56c90…6fde`; `developer-guide/creating-skills.md`, SHA-256 `f8202503…d5f1`). The existing proposal checks allow
only `SKILL.md` and `references/*.md|*.txt`, at most 4,096 bytes per added file, and no new outside references,
while the dashboard is 98,403 bytes of HTML with font URLs. We therefore expect `FAILED_ATTEMPT_VALIDATION` or
`FAILED_ATTEMPT_E2E` under the current scope. A `PASS` would need a route we have not thought of.

## Gates that stay open (from the c4ed268 review)

LIVE_PROPOSER stays NOT_READY. This case does not run candidate code, so the isolation and verifier conditions for
candidate execution are not exercised.

The review's condition was that C-01 to C-04 are decided in a frozen protocol before any live-proposer work. For
this case:

- C-01 (terminal), C-02 (browser) and C-03 (MCP credentials flag) are **not reachable**. The gap kind is
  `skill_file_unreachable`, so the only capability used is `skill_linked_file`, and nothing else is offered.
- C-04 **is reached**. It is exactly this path: a missing-file gap with no rule goes to a proposer, which can only
  invent content. Here the file exists upstream, but the existing patch format cannot carry it. The decision belongs
  to Eric: keep C-04 as it is for this one recorded attempt, or decide first that it becomes `UNSUPPORTED`. Until he
  decides, the billable call is `NOT_RUN` with gate `C-04 undecided`, together with the provider and spend approval.
