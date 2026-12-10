# Compatibility proposals (0.8.0, experimental, opt-in)

When the Migration Doctor finds a problem that no deterministic UVP rule repairs, 0.8.0 can produce a small, reviewable compatibility proposal. The proposal must restore one named user task inside a fixed scope, and it must state what it removes. It goes through the same review, approval, apply and rollback gates as a 0.7.1 repair.

This milestone proves the path on one task, `apps-sdk-local-widget/1`, using one separate test fixture. It does not make any upstream plugin compatible and makes no claim of support for `openai-developers` as a whole.

## Order of authority

1. **Deterministic repair first.** If the repair plan has a UVP rule (`RES-LOCAL-1`) for a skill, `propose` refuses that skill and no proposer is constructed. Use `candidate` and `apply` as in 0.7.1.
2. **Proposer.** It gets a read-only snapshot as data (skill name, file texts, the Doctor's findings for it) and returns a proposal as data. It gets no paths, runs no commands, writes nothing, approves nothing and installs nothing. 0.8.0 has only a **scripted** proposer, which replays a proposal directory written in advance (`manifest.json` + `files/`). No model is called.
3. **Examiner (UVP-owned).** First the static scope checks below. Then, only when you run `examine`, the task acceptance check fixed in `uvp_proposal.TASKS` and described in [ACCEPTANCE_0.8.0.md](ACCEPTANCE_0.8.0.md). A proposal cannot change that check. The parts of the check that run code (T2 to T6) run only for a **reviewed fixture**: bytes whose full candidate digest and every file's SHA-256 match an entry in `uvp_proposal.REVIEWED_FIXTURES`. In 0.8.0 there is one entry, the fixture in `tests/fixtures/apps_widget_local` (digest `9a202f737cfa52791d650740d317c66ae5191a50b06ef255768e80a9640f3964`). `examine --finding` refuses any other candidate and executes nothing. `examine --skill` never executes the installed skill; it reports the static checks only.
4. **0.7.1 gates, unchanged.** Exact candidate digest, typed confirmation in an interactive terminal, one-time ledger, backup and journal, rollback. A proposal candidate also needs an `examine` PASS for that exact digest, and `apply` itself checks that the candidate bytes are the reviewed fixture (full digest and every file hash), once before the typed confirmation and again right before staging. An examine record alone is not enough. A changed candidate needs a new examine and a new approval.

## Commands

```sh
python uvp_repair.py doctor   --home <home> --work <work>
python uvp_repair.py plan     --work <work>
python uvp_repair.py examine  --work <work> --skill <skill>          # optional: static checks on the original, never run
python uvp_repair.py propose  --work <work> --skill <skill> --proposer scripted --proposal-dir <dir>
python uvp_repair.py examine  --work <work> --finding <P-id>         # runs the server only if it is the reviewed fixture
python uvp_repair.py apply    --work <work> --finding <P-id> --approve-digest <candidate_digest>
python uvp_repair.py verify   --work <work>
python uvp_repair.py rollback --work <work> --finding <P-id>
```

`propose` prints the full diff of every replaced file, the full text of every added file, the capability changes, the list of what is no longer supported, and the candidate digest. The installed skill is not touched. A refused proposal is recorded in `PROPOSAL-<id>.json` with the examiner's reasons, and no candidate is built.

## Static scope checks (refusal reasons)

These checks are a text pre-filter that refuses proposals outside the task's scope. They are **not a security boundary**: they match patterns in text, and code that passes them can still do things they do not foresee. They are never the reason code is allowed to run; only the reviewed-fixture binding is.

- Only the fields `schema`, `proposer`, `skill`, `task`, `issue`, `files` and `capabilities`. A field such as `approved` is refused.
- Only `SKILL.md` and files directly under `assets/`, of type `.md`, `.mjs`, `.html` or `.json`, each 64 KB or less, at most 8. `add` cannot overwrite and `replace` must name an existing file. The frontmatter `name` must not change.
- Every URL in every file is `127.0.0.1` or `localhost` (or a `ui://` resource URI).
- Server code imports only `node:http`, `node:fs`, `node:path` and `node:url`. It has no dynamic import, `require`, `eval`, outbound network APIs, file writes or process control. It reads `process.env` only for `PORT`, and every `listen()` binds `127.0.0.1`.
- The widget loads nothing (no `src`, `href`, CSS `url()`, frames, forms or `<link>`), uses no network or storage APIs, and has no dynamic code.
- Every line in a shell-like fenced block in `SKILL.md` starts with `node ` or `curl http://127.0.0.1`. CRLF endings, `~~~` fences and unterminated fences are handled.
- Capabilities use a closed vocabulary. For this task, `chatgpt_connection`, `public_exposure`, `hosted_deployment`, `secrets`, `host_docs_tools` and `package_install` must be `removed`, and the candidate `SKILL.md` must name each one under a "Not supported" heading.

## Limits

- The scripted proposal was written by hand for the fixture. This milestone tests the gates around a proposer (scope checks, the acceptance check, approval and rollback), not the quality of a proposer. A live model proposer is not implemented and stays disabled (`uvp_proposal.LIVE_PROPOSER_ENABLED = False`) until examined code can run in real isolation.
- **No isolation.** For the reviewed fixture, `examine` runs its server under Node on your machine, as you, in a temporary copy, with a minimal environment and proxies pointed at a closed port. Nothing stops that process from using the network or your files. The text checks and the `127.0.0.1` bind are not a boundary; what makes running it acceptable is that the exact bytes were reviewed. The digest of the copy is checked again immediately before Node starts, and the widget served by the running server must hash to the reviewed `widget.html`.
- Arbitrary imported skills and model-generated candidates cannot be examined in 0.8.0: `examine` refuses them before anything runs.
- The widget is rendered in UVP's own minimal MCP Apps host (headless Chrome or Edge), not in ChatGPT or MCP Inspector. The server is a hand-written subset of MCP over HTTP (JSON responses), not the official SDK packages.
- The static checks are pattern checks on text. They narrow what a proposal can do, but they are not a sandbox or a full parser.
- `verify` after an apply does not re-run Skill code. A proposal has six acceptance tests: Hermes still locates the skill, every other skill still resolves, only the proposed files changed, the installed bytes are the examined candidate, the journal says `COMMITTED` and the installed bytes are the approved digest, and no `.uvp-*` leftover folder sits beside the skill. (A `RES-LOCAL-1` repair has a different set.) A check that cannot run counts as failed, never as skipped.
- **Intended HOLD.** Because the task check ran only in `examine`, in UVP's own host on a temporary copy, `FUNCTIONAL_COMPATIBILITY` for that skill is `NOT_VERIFIED` and the final gate is `HOLD` even when every check passes. `verify` labels this `hold.kind: INTENDED_PROPOSAL_HOLD`. Any other cause is `hold.kind: VERIFICATION_HOLD`, which is a verification outcome to act on.
- **Note, 2026-12-09, on [ACCEPTANCE_0.8.0.md](ACCEPTANCE_0.8.0.md).** That file is the check as written before the code, and it is left unchanged. Two statements in it are superseded. Its T1 text and the "Offline" note describe the code allowlist as forbidding outbound network APIs; the T1 checks are a text pre-filter, not a boundary, and examined code runs without isolation (see above). It says `verify` adds four checks per proposal; it now adds six, listed above.
- The upstream `openai-developers` package is unchanged and still fails Hermes's scan when staged.

## Phase 3: proposal-only triage (`triage`)

```sh
python uvp_repair.py triage --work <work> --skill <skill> --evidence <evidence.json> [--provider mock --mock-responses <file>]
```

`triage` decides one outcome per Skill and changes nothing: `NO_CHANGE`, `DETERMINISTIC_REPAIR`, `PROPOSAL_VALIDATED_NOT_APPLIED`, `UNSUPPORTED` or `BLOCKED` with the gate named (`EVIDENCE`, `INSTALL_SCAN_POLICY`, `CREDENTIALS`, `PERMISSION_BROADENING`, `LIVE_PROPOSER_DISABLED`, `CANDIDATE_EXECUTION_DISABLED`, `PROPOSAL_VALIDATION`). There is no "repaired" outcome. The frozen protocol is [ACCEPTANCE_PHASE3_0.8.0.md](ACCEPTANCE_PHASE3_0.8.0.md).

- **Evidence** (`uvp.task-evidence/2`) is an attestation by whoever ran the measurement (an operator or a harness), not proof. Triage binds it and checks the binding: the installed digest, the SHA-256 of the current `DOCTOR.json` and of the current plan, the Hermes commit, a method from a closed list, the tested route among the recorded routes, and at least one cited result file whose SHA-256 triage re-hashes. Triage cannot tell who produced the record. Missing, `NOT_RUN`, unbound, stale or contradictory evidence is `BLOCKED[EVIDENCE]` with the reason.
- **Doctor and plan binding**: the Doctor records each Skill's digest; triage refuses when the installed bytes differ, when the plan in the work directory is not the plan recorded in the state, or when the plan was made from another Doctor file.
- **NO_CHANGE** needs a measured `PASS` on the tested route, bound as above, and no unresolved Doctor result for the Skill: no finding of any kind, the Doctor's own result for the Skill `PASS`, and the Skill located and in Hermes's catalog. A refusal on another route is listed as a route gap whose proposer step is `BLOCKED` (for example `INSTALL_SCAN_POLICY`: UVP neither overrides the scanner nor edits the source to pass it).
- **Order after that**: a UVP rule fits → `DETERMINISTIC_REPAIR` (no provider is constructed, even when a mock is configured; functional status `NOT_VERIFIED` until the apply is verified); no documented Hermes equivalent → `UNSUPPORTED`; the equivalent needs credentials or widens permissions → `BLOCKED`; no provider → `BLOCKED[LIVE_PROPOSER_DISABLED]`.
- **Functional status** is reported apart from the outcome: `MEASURED_PASS`, `MEASURED_FAIL`, `NOT_TESTED` (no usable measurement) or `NOT_VERIFIED` (a repair or proposal whose result has not been measured).
- **Documented equivalents** are a fixed table in `uvp_triage.HERMES_CAPABILITIES`, each tied to a Hermes v1.0.0 doc file and its SHA-256.
- **Provider** (default): only a mock provider exists. It returns canned text as a model API would. It is constructed lazily, only after every earlier gate has passed. The request it gets holds the Skill's file texts, finding ids and kinds, the gap id and kind and the capability entry; free-text fields that can carry paths are not sent. Without the opt-in below there is no code path for a live provider; `LIVE_PROVIDER_ENABLED` and `CANDIDATE_EXECUTION_ENABLED` are documentation, not switches.
- **Scope check** of a `uvp.minimal-patch/1` patch, in memory, on the resulting documents (each file after the patch compared with the file before): at most four edits (`replace` with a unique `find`, or `add`); paths only `SKILL.md` or `references/<lower-case>.md|.txt` (no config, package manifests, scripts or other folders; reserved device names and case-insensitive collisions refused); the `SKILL.md` frontmatter byte-identical, with no added or removed `---` line, and no frontmatter added to another document; no added line that mentions permission, tool, environment or metadata keys, or names credentials (after removing invisible characters and NFKC folding); no new external reference in the common forms it recognizes (any scheme, protocol-relative, UNC or drive paths, or a dotted host name followed by a path; bare IP addresses, hosts without a path, home and parent-relative paths are not recognized) other than `http(s)://127.0.0.1` or `localhost`; size limits. This is a text and scope check. It is not a sandbox or an isolation guarantee, and it does not verify instruction text: a changed instruction needs the same functional verification as changed code.
- **Never applied, never run.** A valid patch is `PROPOSAL_VALIDATED_NOT_APPLIED` with functional status `NOT_VERIFIED`; candidate execution is disabled (`CANDIDATE_EXECUTION_ENABLED = False`). A triage id (`T-…`) is refused by `candidate`, `apply`, `examine` and `rollback`.
- A mock proposal proves that the gates work. It does not show that a model can author a patch.

## Live proposer, case 1 (opt-in; `docs/ACCEPTANCE_LIVE1_0.8.0.md`)

- `triage --provider live` exists only when `UVP_LIVE_PROPOSER=1` is set. Then it also needs `--live-model` (a model in `uvp_live_provider.PRICES`), `--live-max-usd` (at most 5.00) and `--e2e-result`, a failing E2E result file that the evidence record binds by SHA-256. Without all of these nothing is constructed and the default and mock behavior is unchanged.
- The provider is constructed after the same gates as the mock. It sends one Messages API request with only the failing E2E result (absolute paths replaced by `<ABS_PATH>`), the `SKILL.md` section(s) that hold a failing literal, the installed file names, the documented capability with summaries of the official Hermes docs (paths and SHA-256), and the patch limits. It refuses to send if any text matches the credential pattern or still holds an absolute path, or if the worst-case cost (request bytes as tokens plus `max_tokens`, at list price) is above the limit. No SDK retries. `--live-dry-run FILE` writes the exact request body and sends nothing.
- The response goes through the unchanged scope check. A valid patch is still `PROPOSAL_VALIDATED_NOT_APPLIED`; UVP never applies or runs it. Testing it is the harness's job, on a copy of a disposable home, with the frozen E2E.
- Credentials are resolved by the Anthropic SDK (`ANTHROPIC_API_KEY` or `ant auth login`); UVP does not read, log or store them. `LIVE_PROPOSER` remains NOT_READY for candidate code: this path sends and checks documentation patches only.
