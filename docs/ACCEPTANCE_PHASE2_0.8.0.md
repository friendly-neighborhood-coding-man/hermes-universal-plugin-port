# UVP 0.8.0 Phase 2 acceptance checks (frozen before any code change or test run)

Frozen on 2026-12-09, on branch `feat/0.8.0-phase2` from `51570a9`. This file is committed before any edit to UVP code and before any Phase 2 test runs. Results are recorded in a separate evidence report; this file is not edited to fit them. A check that cannot run is reported as NOT RUN or BLOCKED, never as PASS.

## Ground rules for every case

- Runtime: unmodified Hermes Agent **v1.0.0** (`2e0157dd`), version printed by the CLI and recorded with each run. A disposable `HERMES_HOME` and a fake user profile per run; no credentials, no `auth.json`, no `.env`. `D:\Hermes-Lab\data` and the Gateway are never used.
- Sources: pinned commits only, fetched by SHA. Each source's license and notices are recorded **before** anything is changed.
- Order: (1) original behavior first, (2) UVP's deterministic repair rules, (3) the proposer only for a gap measured in (1) and (2) that no rule fits.
- The proposer gets the original skill files, the Doctor findings and documented Hermes capabilities only. It never gets the Phase 1 reference port (`c57d03e`, `port/chatgpt-apps-hermes-2skill-clean`, `port/openai-developers-hermes`) or any output of it.
- A proposer step runs only with a live proposer that has passed review (Mythos `LIVE_PROPOSER_READY`), real isolation for any execution of generated code (audit 36ae13e, section 7), and Eric's approval for model calls. Otherwise the step is **BLOCKED**. No scripted or hand-written patch stands in for it.
- No code runs on the host unless it is the pinned upstream code that was read first, or UVP/Hermes code. Upstream code that launches a browser or installs packages runs in a disposable container with no network at run time.
- A human approves an apply at an interactive terminal. The human does not author the patch.
- No scanner override, no push, tag, catalog PR or publication.
- A staging result or scanner PASS alone is never counted as functional support.

Each case is reported under five headings: **staging**, **Hermes validation** (import, scanner verdict, skill resolution), **actual function**, **files changed by UVP**, **unsupported behavior**.

## Case 1. Anthropic: `anthropics/knowledge-work-plugins@ac1fedc8` `product-management/skills/write-spec` (regression)

This case is a regression of the existing deterministic rule `RES-LOCAL-1`. It is not an AI repair.

| # | Check | Pass when |
|---|---|---|
| A1 | License | Apache-2.0 text present at the repo root and in `product-management/`; recorded with hashes |
| A2 | Staging | Hermes v1.0.0 `import-agent claude-code` imports `write-spec` into the disposable home |
| A3 | Original behavior | Hermes `skill_view("write-spec", file_path=<link target>)` does not open `CONNECTORS.md` before repair, and the Doctor reports the broken link |
| A4 | Rule first, no AI | The plan classifies the finding `DETERMINISTIC_REPAIR_AVAILABLE` with `RES-LOCAL-1`; `propose` refuses the skill; no proposer is constructed |
| A5 | Candidate scope | The candidate changes exactly `SKILL.md` (the one link) and adds `CONNECTORS.md` (upstream bytes plus the UVP notice); installed skill unchanged before apply |
| A6 | Approved apply | Applied only after the operator types the digest-bound phrase in an interactive terminal |
| A7 | Hermes opens the document | In a fresh Hermes v1.0.0 process, `skill_view("write-spec", file_path="CONNECTORS.md")` succeeds and the content contains the upstream `CONNECTORS.md` bytes |
| A8 | Verify | `verify` reports all RES-LOCAL-1 acceptance tests true (seven) |
| A9 | Rollback | Rollback restores the original files byte for byte |

Unsupported, and not claimed: `/write-spec` slash-command parity, connected MCP servers or `~~` connector placeholders, the plugin's `.mcp.json`.

## Case 2. OpenAI: `openai/plugins@0722921d` `openai-developers/skills/build-chatgpt-app`

Task under test: local scaffolding and the local contract checks the skill describes. Nothing else.

| # | Check | Pass when |
|---|---|---|
| B1 | License | The skill folder's own `LICENSE.txt` is recorded; the plugin manifest's declared license is recorded separately |
| B2 | Staging | UVP stages the skill (and, as before, the whole `openai-developers` package); the Hermes scanner verdict is recorded as observed |
| B3 | Hermes validation, original | Hermes v1.0.0 import of the original skill: installed or refused, with the scanner's reasons |
| B4 | Original function | The skill's own scaffold script (`scripts/scaffold_node_ext_apps.mjs`), read first, is run in a no-network container on a fixed input; the generated project's local contract checks are run there. Result recorded as observed |
| B5 | Rules first | The Doctor and plan run on the imported skill (if it imports). Every finding is listed with the rule that fits, or none |
| B6 | Measured gap | A gap counts only if B3 or B4 shows a failure that B5 does not repair |
| B7 | Proposer | Only for a B6 gap and only under the ground rules above. Otherwise **BLOCKED**, with the reason |
| B8 | Candidate function | Only if B7 ran: the same B4 checks on the candidate, in isolation, then the Hermes scanner on the candidate as a required gate |

Unsupported, and not claimed: credentials or API keys, the remote OpenAI docs MCP, a public tunnel, ChatGPT widget rendering, ChatGPT registration or any external account, submission. `chatgpt-app-submission` is not part of this case.

## Case 3. Google: `google-labs-code/stitch-skills@7a82e1be` `stitch-design/skills/extract-static-html` and control `extract-design-md`

| # | Check | Pass when |
|---|---|---|
| C1 | License | Apache-2.0 at the repo root and in the plugin manifests; recorded with hashes |
| C2 | Staging | UVP stages the two skills; the Hermes scanner verdict is recorded as observed |
| C3 | Hermes validation | Hermes v1.0.0 import or install of each original skill: installed or refused, with reasons; every file the skill references opens through `skill_view` |
| C4 | Fixture | A UVP-owned localhost page whose styling is applied at run time by script (CSSOM rules inserted after load, plus an inline style set by script) and which shows one local image. No external URL |
| C5 | Original function | The original `scripts/snapshot.ts` (Strategy A), read first, runs in a container with no network against the fixture served inside the same container. Output must be one HTML file that, opened with no server and no network: has no `<script>`, makes no request outside `data:`, shows the image (`naturalWidth > 0`), and gives the same computed color, background and font size as the live page for the marked elements |
| C6 | Hermes path | The same command is issued through Hermes's own terminal tool (`handle_function_call`) with a container backend, if Hermes v1.0.0 documents one; otherwise NOT RUN with the reason |
| C7 | Adaptation | Only if C3, C5 or C6 shows a concrete gap that a rule does not fix: proposer under the ground rules, else **BLOCKED** |
| C8 | Control | `extract-design-md` local-source mode: Hermes resolves the skill and every reference file; the Doctor reports no finding for it; UVP makes no change (installed digest unchanged). If the local baseline does not work, the control is dropped and the reason recorded |

Unsupported, and not claimed: public URLs, `--auth-script`, Stitch uploads or `stitch*` MCP tools, live-URL mode of `extract-design-md`, Strategy B browser subagent, the MockPage fallback.

## Model-driven steps

Steps that need a Hermes agent turn with a model (for example the PRD dialogue in write-spec, or design analysis in extract-design-md) are NOT RUN unless Eric approves model calls. Their absence is stated in the report.
