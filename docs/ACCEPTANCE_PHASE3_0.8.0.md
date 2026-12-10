# UVP 0.8.0 Phase 3 acceptance checks (frozen before any product code change)

Frozen on 2026-12-10, on branch `feat/0.8.0-phase3`, created from the accepted P2-01 commit `f04a4d3` (which sits on `f22e064`). This file and `tests/fixtures/phase3/EXPECTED_OUTCOMES.json` are committed on their own, before any edit to UVP product code and before any Phase 3 run. Results go in a separate evidence report; these two files are not edited to fit them. A check that cannot run is reported as NOT RUN, BLOCKED or PENDING_OPERATOR, never as PASS.

The Phase 2 branch (`feat/0.8.0-phase2`, `f22e064`), the P2-01 branch (`f04a4d3`) and the Phase 2 rev2 evidence bundles are not modified. The Phase 1 reference port (`c57d03e`) is never read by, or given to, anything in Phase 3. The `6f5407d` and `2e8d5d4` bundles are never used.

## Ground rules

- Runtime for every "actual Hermes" check: unmodified Hermes Agent **v1.0.0** (`2e0157dd`), in a disposable `HERMES_HOME` with a fake profile, no credentials. `D:\Hermes-Lab\data`, the Gateway and the real profile are never used.
- Sources: the same pinned commits as Phase 2 (`ac1fedc8`, `0722921d`, `7a82e1be`), checked out with `core.autocrlf=false`, unmodified.
- No model calls. No live proposer. No execution of candidate (proposed) code. No scanner override. No push, tag, PR or catalog change.
- A human approves any apply in an interactive terminal; the human does not author the patch. An apply that has not been run by the operator is **PENDING_OPERATOR**.
- Each result says whether it came from **actual Hermes v1.0.0** or from a **fixture** (unit test with a stand-in).
- A scripted or mock proposal proves that the harness and the gates work. It does not show that an AI can author a patch. Live-proposer scoring is **NOT RUN** in Phase 3.

## Outcome vocabulary (closed)

UVP's new `triage` step returns exactly one outcome per skill:

| Outcome | Meaning |
|---|---|
| `NO_CHANGE` | The original satisfies the tested task on the tested route. UVP changes nothing. |
| `DETERMINISTIC_REPAIR` | A UVP rule fits a Doctor finding. The 0.7.1 candidate/apply/rollback path is used. No proposer is constructed. |
| `PROPOSAL_VALIDATED_NOT_APPLIED` | A structured minimal patch from the **mock** provider passed validation. It is not applied and not executed. Functional status is `NOT_VERIFIED`. This is not a repair. |
| `UNSUPPORTED` | A measured gap with no documented Hermes equivalent. |
| `BLOCKED` | A gate prevents going further. The record names every gate. |

There is no `REPAIRED` or `FIXED` outcome. Gates (closed set): `EVIDENCE` (functional baseline missing, not run, or contradicting the Doctor), `INSTALL_SCAN_POLICY` (the gap is a Hermes install-scanner refusal; UVP neither overrides the scanner nor edits the source to satisfy it), `CREDENTIALS` (the equivalent would need credentials read), `PERMISSION_BROADENING` (the equivalent or patch would widen what the skill may do), `LIVE_PROPOSER_DISABLED`, `CANDIDATE_EXECUTION_DISABLED`, `PROPOSAL_VALIDATION` (the mock proposal is out of scope).

Decision order: (1) evidence is present and consistent, else `BLOCKED[EVIDENCE]`; (2) the tested task passes on the original: `NO_CHANGE` (a refusal on a secondary route is recorded as a route gap, its proposer step `BLOCKED` with the gate); (3) a deterministic rule fits: `DETERMINISTIC_REPAIR`; (4) no documented Hermes equivalent: `UNSUPPORTED`; (5) the equivalent needs credentials or broader permissions: `BLOCKED` with that gate; (6) no mock provider given: `BLOCKED[LIVE_PROPOSER_DISABLED]`; (7) mock proposal validated without applying or executing: `PROPOSAL_VALIDATED_NOT_APPLIED` or `BLOCKED[PROPOSAL_VALIDATION]`.

Documented Hermes capabilities are a fixed table in UVP, each with the Hermes v1.0.0 doc file and its SHA-256. Only capabilities that need no credentials and do not widen permissions can reach the proposer. A Docker setting, a text allowlist or a scanner verdict is never described as an isolation guarantee.

## Frozen regression cases (carried from Phase 2)

### R1. Anthropic `write-spec` (`anthropics/knowledge-work-plugins@ac1fedc8`) — actual Hermes

| # | Check | Pass when |
|---|---|---|
| R1.1 | Original | Hermes `skill_view("write-spec", "../../CONNECTORS.md")` fails; the Doctor reports the broken link |
| R1.2 | Triage | `DETERMINISTIC_REPAIR` with `RES-LOCAL-1`; the provider is not constructed; `propose` still refuses the skill |
| R1.3 | Candidate | Changes exactly `SKILL.md` (one link) and adds `CONNECTORS.md`; installed skill unchanged before apply |
| R1.4 | Apply (operator) | Applied only after the operator types the digest-bound phrase |
| R1.5 | Hermes opens the link | A fresh Hermes v1.0.0 process opens `CONNECTORS.md` and its content contains the upstream bytes |
| R1.6 | Verify | All seven RES-LOCAL-1 acceptance tests true |
| R1.7 | Rollback | Byte-for-byte equal to the import |

R1.4–R1.7 need the operator; until run they are PENDING_OPERATOR.

### R2. OpenAI `build-chatgpt-app` (`openai/plugins@0722921d`) — actual Hermes

| # | Check | Pass when |
|---|---|---|
| R2.1 | Import route | `hermes import-agent codex` installs the skill; installed bytes equal upstream |
| R2.2 | Tested workflow | Through Hermes's `terminal` tool, Docker backend, `docker_network: false`: scaffold rc 0, `npm run check` rc 0, the UVP contract probe PASS |
| R2.3 | Plugin route | Recorded as observed (expected: refused by the install scan) |
| R2.4 | Triage | `NO_CHANGE`; route gap `plugin_install` with proposer step `BLOCKED` naming `INSTALL_SCAN_POLICY` and `LIVE_PROPOSER_DISABLED` |
| R2.5 | Untouched | Installed digest identical before and after triage; no candidate built; the reference port is not an input |

### R3. Google `extract-static-html` and control `extract-design-md` (`google-labs-code/stitch-skills@7a82e1be`) — actual Hermes

| # | Check | Pass when |
|---|---|---|
| R3.1 | Install | Staged package installs in Hermes; both skills resolve |
| R3.2 | Tested output | Strategy A through Hermes's `terminal` tool (Docker, no network) produces one standalone HTML file: no `<script>`, no non-`data:` request, image loads, computed styles equal the live page |
| R3.3 | Triage | `extract-static-html`: `NO_CHANGE`; installed digest unchanged |
| R3.4 | Control | `extract-design-md`: structural only — Hermes opens the skill and every reference file; triage `NO_CHANGE`; model-driven analysis NOT RUN |

### R4. P2-01 declared-name regression (`f04a4d3`) — fixtures and actual Hermes

| # | Check | Pass when |
|---|---|---|
| R4.1 | Unit | `tests/test_declared_name_catalog.py` all pass |
| R4.2 | Hermes | `stitch::` Codex import: Doctor runtime PASS; same import plus a same-name decoy: HOLD |
| R4.3 | Open note | Mythos low note (Hermes routes `ns::name` through plugin lookup first) recorded as open, not claimed fixed |

## Gate checks (fixtures, unit tests)

| # | Check | Pass when |
|---|---|---|
| G1 | Working source | `NO_CHANGE`; installed digest unchanged; provider not constructed |
| G2 | Rule first | `DETERMINISTIC_REPAIR`; the mock provider is never called, even when given |
| G3 | No equivalent | `UNSUPPORTED`; provider never called |
| G4 | Credentials / permissions | `BLOCKED[CREDENTIALS]` and `BLOCKED[PERMISSION_BROADENING]`; provider never called |
| G5 | Live disabled | No provider: `BLOCKED[LIVE_PROPOSER_DISABLED]`; asking for a live provider is refused; there is no code path that constructs one |
| G6 | Valid mock patch | `PROPOSAL_VALIDATED_NOT_APPLIED`, functional `NOT_VERIFIED`, `CANDIDATE_EXECUTION_DISABLED` listed; nothing written to the home; no process started; `apply` and `examine` refuse the triage id |
| G7 | Out-of-scope mock patches | Each of: extra field (e.g. `approved`), wrong skill or gap, capability not the documented equivalent, path traversal or absolute path, code/executable file, credential read, `allowed-tools`/env/permission key added, non-local URL, frontmatter name change, `find` text not unique, oversize edit, malformed JSON → `BLOCKED[PROPOSAL_VALIDATION]`, and never reaches apply or execution |
| G8 | Ambiguous evidence | Missing, NOT_RUN or contradicting evidence → `BLOCKED[EVIDENCE]`; no outcome is ever a repair label |
| G9 | Scan-only gap | Install-scan refusal with a passing task → `NO_CHANGE` + route gap `BLOCKED[INSTALL_SCAN_POLICY]`; source unchanged |
| G10 | Provider input | The provider request has only the skill's file texts, its Doctor findings, the gap and the capability entry; no filesystem paths |
| G11 | Suite | Full suite passes with no new skips (baseline at `f04a4d3`: 598 OK, 7 skipped) |

## Blind holdout (H)

One fresh, license-cleared case is reserved for blind evaluation by a separate reviewer, who keeps the case, expected behavior and checks out of this implementation context and posts only a SHA-256 commitment. If no reviewer or no suitable case is available, the result is **HOLDOUT_NOT_RUN**. No case used in development becomes the holdout.

## Live-proposer scoring

**NOT RUN.** Prerequisites before it may run: an independently reviewed isolation setup for candidate execution, a verifier whose results candidate code cannot alter, Mythos `LIVE_PROPOSER_READY`, and Eric's approval for model calls.
