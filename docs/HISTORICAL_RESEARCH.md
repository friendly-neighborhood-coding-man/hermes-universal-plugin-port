# Historical research source archive

The Catalog installation contains the offline reports, receipts, and static research evidence. The earlier isolation and live-delegation executables, their experimental tests, and the private-API diagnostics are archived at Git object `2e0354bfe34cbea6ccb57cea645b185cbd549147` in this repository. That commit is the parent of the packaging correction. Its historical results describe its own tree.

| Archived source | Purpose |
| --- | --- |
| `tests/experimental/` | Original Safebox, isolation runner, live delegation, and disposable experiment harnesses |
| `tests/test_isolated_task.py`, `tests/test_isolation_runner.py`, `tests/test_safebox.py` | Historical isolation regressions |
| `tests/test_runtime_bridge.py` | Original full bridge suite, including live-delegation cases with recording doubles. The Catalog copy retains production preview and denial coverage. |
| `scripts/p613_nli_experiment.py`, `scripts/p6_continuity_runtime_check.py`, `scripts/p6_routing_measure.py`, `scripts/p6_runtime_verify.py`, `scripts/probe_hermes_target.py` | Historical diagnostics that imported internal Hermes APIs |
| `docs/evidence/p6-final-review/permtest/probe_write.py` | Historical permission probe. Its observations and logs remain with the reports. |

The full offline research suite is verified in a separate disposable checkout of the candidate with only the archived test files restored from the parent. Install and validate from a clean candidate checkout. The research overlay is separate from the install path and uses the original bytes for the archived tests and helpers.

The Safebox experiments describe policy at tool dispatch. The recorded workload isolation covered UVP-owned workloads in a disposable environment. See the [P6.12 integration report](P6_12_INTEGRATION_REPORT.md) for the original evidence and limitations.

## Earlier README: P2–P6 and the v0.5 baseline

These notes preserve the scope and evidence of the earlier experiments. Version names, commands, and test counts below refer to their historical checkouts, not the current installation or support instructions for 0.8.0.

### Historical limits and experiments

- **Semantic equivalence between Claude and Hermes is NOT ESTABLISHED.** A model followed the ported Skills once (run-001). That is functional evidence, not equivalence.
- **Bounded LLM-NLI check:** one operator-approved run, 5 calls, $0.08 at list price. The result is diagnostic only: 1 of 6 verdicts was accepted, and every other one was routed to human review or discarded ([report](P6_13_NLI_EXPERIMENT_REPORT.md)). That run also found that Hermes v0.22.7's `ctx.llm` ignores a plugin's `max_tokens` on the native Anthropic provider.
- **What is not ported:** connectors (MCP/OAuth), hooks, agents and commands.
- **Safebox is policy, not a sandbox.** It has 3 confirmed bypasses.

### P6 v0.6.0 hackathon prototype — experimental

The pinned foreign target is Anthropic's Claude/Cowork product-management package with three demonstrable Skills: `synthesize-research`, `write-spec`, and `roadmap-update`. A synthetic eight-interview fixture supports an evidence-grounded three-step research → PRD → roadmap task.

**Historical pilot results, 2026-11-11** (details in the [runbook](P6_OPERATOR_RUNBOOK.md)):

- **Tests:** Windows 427 OK (4 skipped) at `413b22e` (P6.12). Clean Ubuntu Python 3.12: 360 OK (2 skipped) on `525e3e7`. GitHub-hosted CI is `BILLING_BLOCKED / NOT_EXECUTED`.
- **Source and stage:** the pinned source is staged inert, and all 14 files match the upstream git blobs.
- **Generated package:** Doctor and validate PASS.
- **Deterministic compatibility engine:** maps 7 of 8 Skills with **0 model calls**. It reports unsupported connectors and the unresolvable `../../CONNECTORS.md` instead of hiding them. See [P6_COMPAT_ENGINE.md](P6_COMPAT_ENGINE.md).
- **Runtime checks** in a disposable Hermes home (v0.22.7): namespaced registration, `skill_view` resolution, refusal of `..` traversal and slash-argument delivery all PASS.
- **One three-Skill Hermes run** loaded all three ported Skills and wrote three artifacts. It is accepted as functional execution evidence.
- **Cross-host semantic equivalence: NOT ESTABLISHED.** See the [final review reports](final-review/).
- **Historical UVP validation** passed at `3bd461d`. The Catalog pin and its exact test and scanner results are recorded with the external review package. The isolation executables and private-API research drivers are preserved in the [historical source archive](HISTORICAL_RESEARCH.md), outside the Catalog tree. [Final review ledger](final-review/FINAL_REVIEW_LEDGER.md)

#### Historical feature status

| Status | Features |
|---|---|
| **IMPLEMENTED** (tested; on by default where applicable) | Inert pinned staging with byte-preserved originals; unsupported-capability reporting (`SKILLS_ONLY_PARTIAL`); deterministic compatibility engine (`compat_engine.py`) with registry evidence pins; candidate promotion gate + rejected-candidate ledger; P6.12 install / update / rollback / removal for disposable homes (`install_ops.py`, exercised with the real Hermes CLI); P6.13 guided CLI (`uvp_guided.py`) and deterministic package adaptation (`adapt_package.py`: R-C001 usage lines, RES-LOCAL-1 resource localization) |
| **EXPERIMENTAL** (tested as library, callbacks or a TEST-ONLY harness; not registered by `register()`) | P6.7 semantic review loop (deterministic evaluator; LLM NLI evaluator: one bounded paid run, diagnostic only); P6.8/P6.12 authenticated Skill-continuity handoff (`skill_continuity.py`); P6.9 Safebox (**POLICY_ONLY / NOT_ISOLATED**, 3 confirmed bypasses) and P6.12 isolated task (**LIMITED_WORKLOAD_ISOLATION**) in the [historical source archive](HISTORICAL_RESEARCH.md); P6.11 routing + digest-validated lazy loading (`lazy_routing.py`) |
| **NOT_VERIFIED** | Cross-host semantic equivalence; OS isolation of the LLM, Hermes or Skill instruction delivery; billed-token cost savings (no offline tokenizer). Current-pin GitHub-hosted CI belongs to the Catalog review. |
| **ROADMAP** | Connector/OAuth porting; hooks/agents/commands porting; interactive E2E and a Claude-side baseline; automatic multi-Skill orchestration; general cross-agent migration |

The Safebox is policy at Hermes tool dispatch, **not a sandbox**. Slash invocation, `-s` preload and a validate-then-swap race bypass it ([adversarial matrix](P6_12_ADVERSARIAL_MATRIX.md), [security boundaries](P6_12_SECURITY_BOUNDARY_REPORT.md)). Context sizes are exact character counts with a chars/4 approximation, not billed tokens. Details: [P6.12 integration report](P6_12_INTEGRATION_REPORT.md), [P6.8–P6.10](P6_8_TO_10_CONTINUITY_SAFEBOX_ISOLATION.md), [P6.7](P6_7_SEMANTIC_REVIEW.md).

Components on branch `feat/uvp-p6-foreign-multiskill`:

- `uvp_p6_cli.py`: explicit pinned-source fetch and inert partial-skill staging; no automatic install.
- `uvp_p6_stage.py`: SHA-256 source inventory; source-verbatim originals; generated Hermes `plugin.yaml` and namespaced `ctx.register_skill` entrypoint; unsupported MCP/OAuth connectors explicitly excluded.
- `/uvp --p6-preflight`: current Hermes Skill name collision report.
- `/uvp --p6-adapt` and `--p6-apply`: local operator commands for staging only. Each shows the operator-selected absolute stage path, which can be outside plugin data. A fresh approval permits one bounded model call for the patch candidate. Applying it requires its exact SHA and another fresh approval.
- `/uvp --p6-defaults` and `--p6-defaults-undo`: each domain asks separately; only installed Skill names are eligible; persistent mapping is reversible and never grants runtime permissions.
- `/uvp --p6-recipe`: outputs a prompt to submit in a new user turn; **does not** perform skill_view calls or claim execution.
- `compat_engine.py` / `compat_cli.py` and the `compat_rules.json` registry: deterministic 1:1 and composition mappings first, residual extraction next, and the approval-gated AI fallback last.
- The original target probe and runtime resolution drivers are recorded in the [historical source archive](HISTORICAL_RESEARCH.md).

**Still incomplete:**
- the guided installer (`uvp_guided.py`) covers the one pinned package only;
- an interactive E2E and a Claude-side baseline for semantic comparison;
- a sandboxed write boundary for E2E runs (`HERMES_WRITE_SAFE_ROOT` was not set in run 001).

This pilot is **SKILLS_ONLY_PARTIAL**, not full Claude plugin equivalence.

See [P6 operator runbook](P6_OPERATOR_RUNBOOK.md) and [acceptance contract](P6_FOREIGN_MULTISKILL_HACKATHON.md). The earlier P5 v0.5.6 baseline remains separate and verified.

### Earlier scope (P2–P5)

- Detect losses instead of silently dropping unsupported features.
- Deterministically stage selected Claude Code slash commands for Hermes; preserve original command content as far as supported.
- Keep **text transport**, **operator semantic review**, and **runtime verification** separate.
- Require explicit per-command approval before registration and a pre-import integrity gate for generated adapters.
- Preserve function-specific Capability Passports and update impact analysis.

**P2/P3 previews:** `/uvp <prompt>` and `uvp_route` return an unexecuted route plan; `/uvp --candidates <task>` queries only visible Skill names and returns unapproved, non-executable candidates. The bundled approval registry remains empty.

**P4 proof-of-concept:** `/uvp --arxiv-plan <versioned-id>` builds a no-network plan. The standalone `uvp_arxiv_cli.py` requires a separate interactive, exact-request human confirmation to attempt a single pinned arXiv API GET and write a receipt. It is a UVP-owned bounded adapter, **not** execution of Hermes's `arxiv` SKILL.md. [P4 design and safety](P4_ARXIV_BOUNDED_LOOKUP.md).

**P5 Hermes slash command.** A user can run `/uvp --arxiv-execute <id> <exact-request-sha256>` after enabling the bounded arXiv lookup in that profile. Execution requires a concrete `cli` or `tui` surface from `ctx.session_surface()` and fresh Hermes `ask_choice` approval. `/uvp --surface` reports sanitized surface information. The model-visible `uvp_route` previews only.

**Not yet supported:**
- automatic conversion of arbitrary cross-agent plugins (only the pinned P6 pilot is demonstrated);
- connectors, hooks, agents or commands beyond Skills;
- general semantic equivalence;
- protected approvals against malicious local processes;
- automatic multi-Skill orchestration. The P6 three-Skill run used an explicit, operator-submitted recipe prompt.

### Historical offline checks

From a reviewed v0.5 development worktree (P5 not yet verified):

```powershell
python -m unittest discover -s tests -v
```

The Windows `WINDOWS_REPAIR_SMOKE.ps1` dry-run Stage 1 does not run Hermes doctor/validate without explicit acknowledgment and a separately verified external adapter digest. A disposable `HERMES_HOME` is **not** an OS sandbox.

Do not run `INSTALL_WINDOWS.ps1` against production while this candidate remains runtime-unverified. For the **named disposable Windows test profile only**, `scripts/UPDATE_TEST_UVP.ps1` performs a staged Doctor check, backup and reversible install of v0.5.6, without enabling network access.
